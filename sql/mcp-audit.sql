-- mcp-audit-chain 0.2: the Postgres store for a tamper-evident audit log of MCP tool calls.
--
-- One row per tool call, written BEFORE the tool runs (phase 'call') and again
-- when it ends ('result'), or a single 'denied' row when a call is refused.
-- If the 'call' row cannot be written, the tool does not run.
--
-- The library computes each row's hash (sha256 of prev_hash and the RFC 8785
-- canonical JSON of the row), so the same chain can be checked anywhere. This
-- schema enforces the rest:
--
--   * append-only: UPDATE, DELETE and TRUNCATE raise;
--   * linear: an insert must carry a higher id than the head and the head's hash
--     as its prev_hash, checked under the same advisory lock the library takes;
--   * acknowledged forks must link to a real, earlier row with a matching hash.
--
-- Check the chain with:  npx mcp-audit-chain verify --store "$DATABASE_URL"
--
-- Idempotent, and upgrades a 0.1 schema in place: 0.1 rows keep their trigger
-- hashes (v = 0) and stay verifiable; new rows (v = 1) continue the same chain.
-- After this runs, the 0.1 library can no longer write: upgrade both together.
--
--   psql "$DATABASE_URL" -f sql/mcp-audit.sql
--
-- Needs PostgreSQL 13+ and pgcrypto (digest(), used to check 0.1 rows).

CREATE SCHEMA IF NOT EXISTS mcp_audit;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS mcp_audit.log (
  id           bigserial PRIMARY KEY,
  ts           timestamptz NOT NULL DEFAULT now(),
  call_id      uuid NOT NULL,
  phase        text NOT NULL CHECK (phase IN ('call', 'result', 'denied')),
  caller       text NOT NULL,          -- who asked, e.g. "<client> · <user>"
  client_id    text,
  user_id      text,
  token_id     text,
  tool         text NOT NULL,
  scope        text,                   -- the scope the tool required
  outcome      text,                   -- result: ok | error; denied: the reason
  error        text,
  duration_ms  integer,
  result_bytes integer,
  args         jsonb,                  -- a redacted summary, never raw secrets or content
  ip           text,
  user_agent   text,
  prev_hash    text NOT NULL,
  row_hash     text NOT NULL
);

-- The row format. 0 = a 0.1 row, hashed by the old trigger; 1 = hashed by the library.
-- Existing rows get 0; new rows must say which format they are.
ALTER TABLE mcp_audit.log ADD COLUMN IF NOT EXISTS v smallint NOT NULL DEFAULT 0;
ALTER TABLE mcp_audit.log ALTER COLUMN v DROP DEFAULT;

CREATE INDEX IF NOT EXISTS log_ts_idx ON mcp_audit.log (ts DESC);
CREATE INDEX IF NOT EXISTS log_call_idx ON mcp_audit.log (call_id);
CREATE INDEX IF NOT EXISTS log_tool_idx ON mcp_audit.log (tool, ts DESC);

-- What a 0.1 row hashed: every column except the hashes (and v, which 0.1 did not have).
-- jsonb sorts keys, so removing v gives back exactly the 0.1 text. Note that
-- to_jsonb() writes timestamptz in the session's TimeZone, as it did in 0.1.
CREATE OR REPLACE FUNCTION mcp_audit.row_text(r mcp_audit.log) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT (to_jsonb(r) - 'prev_hash' - 'row_hash' - 'v')::text
$$;

-- 0.1 only: whether a 0.1 row still matches the hash its trigger computed.
CREATE OR REPLACE FUNCTION mcp_audit.legacy_ok(r mcp_audit.log) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT r.row_hash = encode(digest(r.prev_hash || mcp_audit.row_text(r), 'sha256'), 'hex')
$$;

-- 0.1 hashed rows in a trigger. 0.2 hashes them in the library; the trigger now checks links.
DROP TRIGGER IF EXISTS chain ON mcp_audit.log;
DROP FUNCTION IF EXISTS mcp_audit.chain();

CREATE OR REPLACE FUNCTION mcp_audit.link() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE h record;
BEGIN
  -- The library already holds this lock (advisory locks are re-entrant). A writer
  -- that does not is serialized here, and refused below if it raced.
  PERFORM pg_advisory_xact_lock(hashtext('mcp_audit.log'));
  IF NEW.v IS DISTINCT FROM 1 THEN
    RAISE EXCEPTION 'mcp_audit.log: rows must be format v = 1 (written by mcp-audit-chain 0.2+)';
  END IF;
  IF NEW.row_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'mcp_audit.log: row_hash must be 64 hex characters';
  END IF;
  SELECT l.id, l.row_hash INTO h FROM mcp_audit.log l ORDER BY l.id DESC LIMIT 1;
  -- The id must be taken under the lock (see README, "Lessons"): an id drawn
  -- before it can be lower than the head by the time the row is inserted.
  IF h.id IS NOT NULL AND NEW.id <= h.id THEN
    RAISE EXCEPTION 'mcp_audit.log: id % does not follow the head %', NEW.id, h.id;
  END IF;
  IF NEW.prev_hash IS DISTINCT FROM coalesce(h.row_hash, repeat('0', 64)) THEN
    RAISE EXCEPTION 'mcp_audit.log: the new row does not extend the chain head';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS link ON mcp_audit.log;
CREATE TRIGGER link BEFORE INSERT ON mcp_audit.log
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.link();

CREATE OR REPLACE FUNCTION mcp_audit.immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;

DROP TRIGGER IF EXISTS no_change ON mcp_audit.log;
CREATE TRIGGER no_change BEFORE UPDATE OR DELETE ON mcp_audit.log
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.immutable();

DROP TRIGGER IF EXISTS no_truncate ON mcp_audit.log;
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON mcp_audit.log
  FOR EACH STATEMENT EXECUTE FUNCTION mcp_audit.immutable();

-- Acknowledged out-of-order links. A row whose prev_hash points at a real row other
-- than its id-predecessor (a fork, for example from a database restored without the
-- id-under-lock fix) can be acknowledged here, once, by hand. This cannot hide
-- tampering: a changed row still fails its own hash, and a removed row leaves a
-- prev_hash that points at no row, so no acknowledgement is accepted for it.
-- Append-only, like the log.
CREATE TABLE IF NOT EXISTS mcp_audit.ack (
  row_id      bigint PRIMARY KEY REFERENCES mcp_audit.log (id),
  links_to_id bigint NOT NULL REFERENCES mcp_audit.log (id),
  reason      text NOT NULL,
  acked_at    timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION mcp_audit.ack_link() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.links_to_id >= NEW.row_id OR NOT EXISTS (
       SELECT 1 FROM mcp_audit.log r JOIN mcp_audit.log t ON t.id = NEW.links_to_id
        WHERE r.id = NEW.row_id AND t.row_hash = r.prev_hash) THEN
    RAISE EXCEPTION 'mcp_audit.ack: the link must be an earlier row whose row_hash is this row''s prev_hash';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS link ON mcp_audit.ack;
CREATE TRIGGER link BEFORE INSERT ON mcp_audit.ack
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.ack_link();

DROP TRIGGER IF EXISTS no_change ON mcp_audit.ack;
CREATE TRIGGER no_change BEFORE UPDATE OR DELETE ON mcp_audit.ack
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.immutable();

DROP TRIGGER IF EXISTS no_truncate ON mcp_audit.ack;
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON mcp_audit.ack
  FOR EACH STATEMENT EXECUTE FUNCTION mcp_audit.immutable();

-- The 0.1 check, kept for 0.1 data. SQL cannot recompute a library hash, so once a
-- 0.2 row exists this raises instead of passing a chain it did not check.
CREATE OR REPLACE FUNCTION mcp_audit.verify()
RETURNS TABLE (id bigint, problem text)
LANGUAGE plpgsql STABLE AS $$
DECLARE r mcp_audit.log; prev text := repeat('0', 64);
BEGIN
  IF EXISTS (SELECT 1 FROM mcp_audit.log l WHERE l.v <> 0) THEN
    RAISE EXCEPTION 'mcp_audit.verify() checks 0.1 rows only. Run: npx mcp-audit-chain verify --store "$DATABASE_URL"';
  END IF;
  FOR r IN SELECT * FROM mcp_audit.log a ORDER BY a.id LOOP
    IF r.prev_hash <> prev AND NOT EXISTS (
         SELECT 1 FROM mcp_audit.ack k JOIN mcp_audit.log t ON t.id = k.links_to_id
          WHERE k.row_id = r.id AND t.row_hash = r.prev_hash) THEN
      id := r.id; problem := 'chain broken: a row before this one was removed or changed'; RETURN NEXT; RETURN;
    END IF;
    IF NOT mcp_audit.legacy_ok(r) THEN
      id := r.id; problem := 'row content does not match its hash'; RETURN NEXT; RETURN;
    END IF;
    prev := r.row_hash;
  END LOOP;
END $$;

-- The end of the chain. Copy it somewhere the database cannot write (a git commit,
-- object storage with retention, a public timestamp) to prove later that no one
-- rewrote the whole chain. `npx mcp-audit-chain anchor` does this.
CREATE OR REPLACE FUNCTION mcp_audit.head()
RETURNS TABLE (id bigint, ts timestamptz, row_hash text, rows bigint)
LANGUAGE sql STABLE AS $$
  SELECT l.id, l.ts, l.row_hash, (SELECT count(*) FROM mcp_audit.log)
    FROM mcp_audit.log l ORDER BY l.id DESC LIMIT 1
$$;

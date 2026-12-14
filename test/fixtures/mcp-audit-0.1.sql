-- mcp-audit-chain: a tamper-evident audit log for MCP tool calls, in Postgres.
--
-- One row per tool call, written BEFORE the tool runs (phase 'call') and again
-- when it ends ('result'), or a single 'denied' row when a call is refused.
-- If the 'call' row cannot be written, the tool does not run.
--
-- Tamper evidence: rows are append-only (UPDATE, DELETE and TRUNCATE raise) and
-- hash-chained (row_hash = sha256(prev_hash || the row's own content)), so
-- changing or removing a row breaks every hash after it. Check with:
--
--   psql "$DATABASE_URL" -c "SELECT * FROM mcp_audit.verify()"
--
-- Zero rows back means the chain is intact. Idempotent: safe to run again.
--
--   psql "$DATABASE_URL" -f sql/mcp-audit.sql
--
-- Needs PostgreSQL 13+ and the pgcrypto extension (for digest()).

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

CREATE INDEX IF NOT EXISTS log_ts_idx ON mcp_audit.log (ts DESC);
CREATE INDEX IF NOT EXISTS log_call_idx ON mcp_audit.log (call_id);
CREATE INDEX IF NOT EXISTS log_tool_idx ON mcp_audit.log (tool, ts DESC);

-- The content that goes into the hash: every column except the two hashes.
CREATE OR REPLACE FUNCTION mcp_audit.row_text(r mcp_audit.log) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT (to_jsonb(r) - 'prev_hash' - 'row_hash')::text
$$;

CREATE OR REPLACE FUNCTION mcp_audit.chain() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prev text;
BEGIN
  -- One writer at a time keeps the chain linear.
  PERFORM pg_advisory_xact_lock(hashtext('mcp_audit.log'));
  -- Take the id UNDER the lock. The column default runs before this trigger, so two
  -- concurrent inserts could hold ids in the opposite order to the order they enter
  -- the chain. "The row with the highest id" would then stop being the end of the
  -- chain, and the next insert would link to the wrong row (a fork). This happened in
  -- production when three tool calls were logged within the same millisecond.
  NEW.id := nextval(pg_get_serial_sequence('mcp_audit.log', 'id'));
  SELECT row_hash INTO prev FROM mcp_audit.log ORDER BY id DESC LIMIT 1;
  NEW.prev_hash := coalesce(prev, repeat('0', 64));
  NEW.row_hash := encode(digest(NEW.prev_hash || mcp_audit.row_text(NEW), 'sha256'), 'hex');
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION mcp_audit.immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;

DROP TRIGGER IF EXISTS chain ON mcp_audit.log;
CREATE TRIGGER chain BEFORE INSERT ON mcp_audit.log
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.chain();

DROP TRIGGER IF EXISTS no_change ON mcp_audit.log;
CREATE TRIGGER no_change BEFORE UPDATE OR DELETE ON mcp_audit.log
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.immutable();

DROP TRIGGER IF EXISTS no_truncate ON mcp_audit.log;
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON mcp_audit.log
  FOR EACH STATEMENT EXECUTE FUNCTION mcp_audit.immutable();

-- Acknowledged out-of-order links. A row whose prev_hash points at a real row other
-- than its id-predecessor (a fork, for example from a database restored without the
-- fixed trigger) can be acknowledged here, once, by hand. This cannot hide tampering:
-- a changed row still fails its own hash, and a removed row leaves a prev_hash that
-- points at no row. No acknowledgement is accepted for that, because links_to_id must
-- exist and its row_hash must equal this row's prev_hash. Append-only, like the log.
CREATE TABLE IF NOT EXISTS mcp_audit.ack (
  row_id      bigint PRIMARY KEY REFERENCES mcp_audit.log (id),
  links_to_id bigint NOT NULL REFERENCES mcp_audit.log (id),
  reason      text NOT NULL,
  acked_at    timestamptz NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS no_change ON mcp_audit.ack;
CREATE TRIGGER no_change BEFORE UPDATE OR DELETE ON mcp_audit.ack
  FOR EACH ROW EXECUTE FUNCTION mcp_audit.immutable();

DROP TRIGGER IF EXISTS no_truncate ON mcp_audit.ack;
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON mcp_audit.ack
  FOR EACH STATEMENT EXECUTE FUNCTION mcp_audit.immutable();

-- Returns zero rows when the chain is intact, else the first break it finds.
CREATE OR REPLACE FUNCTION mcp_audit.verify()
RETURNS TABLE (id bigint, problem text)
LANGUAGE plpgsql STABLE AS $$
DECLARE r mcp_audit.log; prev text := repeat('0', 64); expect text;
BEGIN
  FOR r IN SELECT * FROM mcp_audit.log a ORDER BY a.id LOOP
    IF r.prev_hash <> prev AND NOT EXISTS (
         SELECT 1 FROM mcp_audit.ack k JOIN mcp_audit.log t ON t.id = k.links_to_id
          WHERE k.row_id = r.id AND t.row_hash = r.prev_hash) THEN
      id := r.id; problem := 'chain broken: a row before this one was removed or changed'; RETURN NEXT; RETURN;
    END IF;
    expect := encode(digest(r.prev_hash || mcp_audit.row_text(r), 'sha256'), 'hex');
    IF r.row_hash <> expect THEN
      id := r.id; problem := 'row content does not match its hash'; RETURN NEXT; RETURN;
    END IF;
    prev := r.row_hash;
  END LOOP;
END $$;

-- The end of the chain. Copy it somewhere the database cannot write (a git commit,
-- object storage with retention, a public timestamp) to prove later that no one
-- rewrote the whole chain.
CREATE OR REPLACE FUNCTION mcp_audit.head()
RETURNS TABLE (id bigint, ts timestamptz, row_hash text, rows bigint)
LANGUAGE sql STABLE AS $$
  SELECT l.id, l.ts, l.row_hash, (SELECT count(*) FROM mcp_audit.log)
    FROM mcp_audit.log l ORDER BY l.id DESC LIMIT 1
$$;

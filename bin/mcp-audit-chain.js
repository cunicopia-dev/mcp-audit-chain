#!/usr/bin/env node
// Prints the migration so you can pipe it to psql:
//   npx mcp-audit-chain sql | psql "$DATABASE_URL"
import { readFileSync } from 'node:fs'

const cmd = process.argv[2]
if (cmd === 'sql') {
  process.stdout.write(readFileSync(new URL('../sql/mcp-audit.sql', import.meta.url), 'utf8'))
} else {
  console.log(`usage: mcp-audit-chain sql | psql "$DATABASE_URL"

  sql   print the migration (schema mcp_audit: log, ack, verify(), head())

Check the chain any time:
  psql "$DATABASE_URL" -c "SELECT * FROM mcp_audit.verify()"   # no rows = intact`)
  process.exit(cmd ? 1 : 0)
}

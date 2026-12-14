// Anchoring, the CLI, and auditTools for the MCP SDK.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { mkdtemp, rm, readFile, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { z } from 'zod'
import {
  Auditor, anchor, auditTools, fileAnchor, fileStore, gitAnchor, memoryStore, readAnchors, verify, PROBLEMS,
} from '../dist/index.js'

const run = promisify(execFile)
const BIN = new URL('../bin/mcp-audit-chain.js', import.meta.url).pathname
const cli = async (...args) => {
  try { const { stdout } = await run(process.execPath, [BIN, ...args]); return { code: 0, stdout } }
  catch (e) { return { code: e.code, stdout: e.stdout, stderr: e.stderr } }
}
const row = (i) => ({ call_id: crypto.randomUUID(), phase: 'call', caller: 'x', tool: `t${i}` })

async function withDir(fn) {
  const dir = await mkdtemp(join(tmpdir(), 'mcp-audit-'))
  try { await fn(dir) } finally { await rm(dir, { recursive: true, force: true }) }
}

test('anchor: an empty chain anchors nothing; fileAnchor appends JSON lines', () => withDir(async (dir) => {
  const store = memoryStore()
  const path = join(dir, 'anchors.jsonl')
  assert.equal(await anchor(store, fileAnchor(path)), null)
  await store.append(row(1))
  const a1 = await anchor(store, fileAnchor(path))
  await store.append(row(2))
  const a2 = await anchor(store, fileAnchor(path))
  const saved = await readAnchors(path)
  assert.deepEqual(saved, [a1, a2])
  assert.equal(saved[1].rows, 2)
  assert.deepEqual(await verify(store, { anchors: saved }), [])
}))

test('anchor: gitAnchor commits each head to a local repository', () => withDir(async (dir) => {
  const git = (...a) => run('git', ['-C', dir, ...a])
  await git('init', '--quiet')
  await git('config', 'user.name', 'anchor-test')
  await git('config', 'user.email', 'anchor-test@example.invalid')
  await git('config', 'commit.gpgsign', 'false')
  const store = memoryStore()
  for (let i = 0; i < 3; i++) { await store.append(row(i)); await anchor(store, gitAnchor(dir)) }
  const { stdout } = await git('log', '--format=%s')
  assert.equal(stdout.trim().split('\n').length, 3)
  assert.match(stdout, /^mcp-audit anchor: row 3 [0-9a-f]{12}$/m)
  const anchors = await readAnchors(join(dir, 'mcp-audit-anchors.jsonl'))
  assert.deepEqual(anchors.map(a => a.id), [1, 2, 3])
  // Rewrite history in the store: every anchor catches it.
  store.data.splice(1)
  assert.deepEqual((await verify(store, { anchors })).map(p => p.problem), [PROBLEMS.anchorMissing, PROBLEMS.anchorMissing])
}))

test('cli: verify, head, tail, export, anchor and verify --against', () => withDir(async (dir) => {
  const path = join(dir, 'audit.jsonl')
  const store = fileStore(path)
  for (let i = 0; i < 5; i++) await store.append(row(i))
  const url = `file:${path}`

  assert.deepEqual(await cli('verify', '--store', url), { code: 0, stdout: 'ok: 5 rows, chain intact\n' })
  assert.equal(JSON.parse((await cli('head', '--store', url)).stdout).rows, 5)
  assert.equal((await cli('tail', '-n', '2', '--store', url)).stdout.trim().split('\n').length, 2)
  const exported = (await cli('export', '--store', url)).stdout
  await writeFile(join(dir, 'copy.jsonl'), exported)
  assert.equal((await cli('verify', '--store', `file:${join(dir, 'copy.jsonl')}`)).code, 0)

  const anchors = join(dir, 'anchors.jsonl')
  assert.equal((await cli('anchor', '--store', url, '--to', `file:${anchors}`)).code, 0)
  assert.match((await cli('verify', '--store', url, '--against', anchors)).stdout, /1 anchors present/)

  // Drop the last row: the chain alone passes, the anchor does not.
  const lines = (await readFile(path, 'utf8')).trim().split('\n')
  await writeFile(path, lines.slice(0, -1).join('\n') + '\n')
  assert.equal((await cli('verify', '--store', url)).code, 0)
  const bad = await cli('verify', '--store', url, '--against', anchors)
  assert.equal(bad.code, 1)
  assert.match(bad.stdout, /row 5: anchored row is missing/)

  assert.match((await cli('sql')).stdout, /CREATE SCHEMA IF NOT EXISTS mcp_audit/)
  assert.equal((await cli('verify')).code, 2)
  assert.equal((await cli('verify', '--store', 'nope:x')).code, 2)
}))

async function connect(server) {
  const [a, b] = InMemoryTransport.createLinkedPair()
  const client = new Client({ name: 'test', version: '1' })
  await Promise.all([server.connect(a), client.connect(b)])
  return client
}

test('auditTools records every tool, registered before or after, and refuses when the log is down', async () => {
  const store = memoryStore()
  const server = new McpServer({ name: 't', version: '1' })
  const ran = []
  server.registerTool('echo', { inputSchema: { text: z.string(), api_key: z.string().optional() } }, async ({ text }) => {
    ran.push('echo'); return { content: [{ type: 'text', text }] }
  })
  auditTools(server, new Auditor({ store }), {
    caller: ({ extra }) => `test · ${extra.sessionId ?? 'stdio'}`,
    info: ({ tool }) => ({ scope: tool === 'fail' ? 'write' : 'read' }),
  })
  server.registerTool('fail', { description: 'always fails' }, async () => { ran.push('fail'); throw new Error('nope') })
  const client = await connect(server)

  const out = await client.callTool({ name: 'echo', arguments: { text: 'hi', api_key: 'sk-secret' } })
  assert.equal(out.content[0].text, 'hi')
  const failed = await client.callTool({ name: 'fail', arguments: {} })
  assert.equal(failed.isError, true)

  const rows = store.data
  assert.deepEqual(rows.map(r => [r.tool, r.phase, r.outcome ?? null]),
    [['echo', 'call', null], ['echo', 'result', 'ok'], ['fail', 'call', null], ['fail', 'result', 'error']])
  assert.equal(rows[0].caller, 'test · stdio')
  assert.equal(rows[0].scope, 'read')
  assert.equal(rows[2].scope, 'write')
  assert.deepEqual(rows[0].args, { text: 'hi', api_key: '[redacted]' })
  assert.equal(rows[3].error, 'nope')
  assert.deepEqual(await verify(store), [])

  // No record, no call.
  store.append = async () => { throw new Error('disk full') }
  const refused = await client.callTool({ name: 'echo', arguments: { text: 'again' } })
  assert.equal(refused.isError, true)
  assert.match(refused.content[0].text, /echo refused: audit log unavailable/)
  assert.deepEqual(ran, ['echo', 'fail'])
  await client.close()
})

test('auditTools wraps once and rejects what is not an McpServer', () => {
  const server = new McpServer({ name: 't', version: '1' })
  const auditor = new Auditor({ store: memoryStore() })
  auditTools(server, auditor, { caller: 'x' })
  const wrapped = server.executeToolHandler
  auditTools(server, auditor, { caller: 'x' })
  assert.equal(server.executeToolHandler, wrapped)
  assert.throws(() => auditTools({}, auditor, { caller: 'x' }), /McpServer/)
})

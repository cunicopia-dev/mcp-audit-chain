// An MCP server whose every tool call is audited. Run the migration first:
//   npx mcp-audit-chain sql | psql "$DATABASE_URL"
import { Server } from '@modelcontextprotocol/sdk/server/index.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { CallToolRequestSchema, ListToolsRequestSchema } from '@modelcontextprotocol/sdk/types.js'
import pg from 'pg'
import { Auditor, AuditUnavailableError, pgSink, summarizeArgs } from 'mcp-audit-chain'

const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL })
const auditor = new Auditor({ sink: pgSink((text, params) => pool.query(text, params)) })

const tools: Record<string, (args: any) => Promise<string>> = {
  echo: async ({ text }) => String(text),
}

const server = new Server({ name: 'audited', version: '0.1.0' }, { capabilities: { tools: {} } })

server.setRequestHandler(ListToolsRequestSchema, async () => ({
  tools: [{ name: 'echo', description: 'Echo text back', inputSchema: { type: 'object', properties: { text: { type: 'string' } } } }],
}))

server.setRequestHandler(CallToolRequestSchema, async (req) => {
  const { name, arguments: args = {} } = req.params
  const info = { caller: 'stdio', tool: name, args: summarizeArgs(name, args) }
  const tool = tools[name]
  if (!tool) {
    await auditor.deny(info, 'unknown_tool')
    return { isError: true, content: [{ type: 'text' as const, text: `unknown tool: ${name}` }] }
  }
  try {
    return await auditor.run(info, async () => ({ content: [{ type: 'text' as const, text: await tool(args) }] }))
  } catch (err) {
    // AuditUnavailableError: the call was refused before the tool ran.
    const text = err instanceof AuditUnavailableError ? err.message : `${name} failed: ${(err as Error).message}`
    return { isError: true, content: [{ type: 'text' as const, text }] }
  }
})

await server.connect(new StdioServerTransport())

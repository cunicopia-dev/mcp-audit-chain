// An MCP server whose every tool call is audited before it runs.
//
//   MCP_AUDIT_STORE=sqlite:audit.db node server.js
//   npx mcp-audit-chain verify --store sqlite:audit.db
//
// For Postgres, set MCP_AUDIT_STORE=postgres://... and run the migration first:
//   npx mcp-audit-chain sql | psql "$DATABASE_URL"
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { z } from 'zod'
import { Auditor, auditTools, openStore } from 'mcp-audit-chain'

const store = await openStore(process.env.MCP_AUDIT_STORE ?? 'sqlite:audit.db')
const auditor = new Auditor({ store })

const server = new McpServer({ name: 'audited', version: '0.2.0' })

// Every tool, registered before or after this line, is recorded before its handler runs.
// If the record can't be written, the client gets "echo refused: audit log unavailable".
auditTools(server, auditor, {
  caller: ({ extra }) => extra.authInfo?.clientId ?? 'stdio',
  summarize: { tools: { echo: (a) => ({ chars: String(a.text ?? '').length }) } },
})

server.registerTool('echo', {
  description: 'Echo text back',
  inputSchema: { text: z.string() },
}, async ({ text }) => ({ content: [{ type: 'text' as const, text }] }))

await server.connect(new StdioServerTransport())

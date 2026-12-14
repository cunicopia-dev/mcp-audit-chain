import type { Auditor, CallInfo, SummarizeOptions } from './auditor.js'
import { summarizeArgs } from './auditor.js'

/** What auditTools knows about a call when it builds the row. */
export interface ToolCallContext {
  tool: string
  args: Record<string, unknown>
  /** The SDK's RequestHandlerExtra: authInfo, sessionId, requestInfo... */
  extra: any
}

export interface AuditToolsOptions {
  /** Who asked: a fixed string, or worked out per call (from extra.authInfo, say). */
  caller: string | ((ctx: ToolCallContext) => string)
  /** More columns per call: scope, client_id, user_id, token_id, ip, user_agent. */
  info?: (ctx: ToolCallContext) => Partial<Omit<CallInfo, 'tool' | 'caller' | 'args'>>
  /** How to summarize arguments. See summarizeArgs. */
  summarize?: SummarizeOptions
}

const WRAPPED = Symbol.for('mcp-audit-chain.auditTools')

/**
 * Audits every tool of an McpServer from @modelcontextprotocol/sdk (1.x), the
 * ones registered already and the ones registered later. Each call is recorded
 * before its handler runs; if that record can't be written the handler never
 * runs and the client gets an error result.
 *
 * Calls the SDK refuses before a handler runs (unknown tool, invalid arguments)
 * are not recorded: log those with auditor.deny() if you need them.
 */
export function auditTools(server: any, auditor: Auditor, opts: AuditToolsOptions): void {
  if (server[WRAPPED]) return
  const original = server.executeToolHandler
  if (typeof original !== 'function' || typeof server._registeredTools !== 'object') {
    throw new TypeError('auditTools: expected an McpServer from @modelcontextprotocol/sdk 1.x')
  }
  server.executeToolHandler = function (tool: unknown, args: Record<string, unknown> | undefined, extra: any) {
    const name = Object.entries(server._registeredTools as Record<string, unknown>).find(([, t]) => t === tool)?.[0] ?? 'unknown'
    const ctx: ToolCallContext = { tool: name, args: args ?? {}, extra }
    const info: CallInfo = {
      ...opts.info?.(ctx),
      tool: name,
      caller: typeof opts.caller === 'function' ? opts.caller(ctx) : opts.caller,
      args: summarizeArgs(name, args ?? {}, opts.summarize),
    }
    return auditor.run(info, () => original.call(server, tool, args, extra))
  }
  server[WRAPPED] = true
}

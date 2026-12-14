import { execFile } from 'node:child_process'
import { open, readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'
import type { Anchor } from './chain.js'
import type { ChainStore } from './store.js'

const run = promisify(execFile)

/** Somewhere a head is kept, out of reach of whoever can write the store. */
export type AnchorSink = (anchor: Anchor) => Promise<void>

/**
 * Copies the store's head to `sink`. Returns the anchor, or null for an empty chain.
 * Later, `verify(store, { anchors })` checks that every anchored head is still there.
 */
export async function anchor(store: ChainStore, sink: AnchorSink): Promise<Anchor | null> {
  const h = await store.head()
  if (!h) return null
  const a: Anchor = { ...h, anchored_at: new Date().toISOString() }
  await sink(a)
  return a
}

async function appendLine(path: string, line: string) {
  const fh = await open(path, 'a')
  try { await fh.write(line); await fh.sync() } finally { await fh.close() }
}

/** Appends each anchor as a JSON line to a file. Put the file where the store's host can't write. */
export function fileAnchor(path: string): AnchorSink {
  return (a) => appendLine(path, JSON.stringify(a) + '\n')
}

export interface GitAnchorOptions {
  /** The anchors file, relative to the repository. Default 'mcp-audit-anchors.jsonl'. */
  file?: string
  /** Push after each commit (`git push`, with the repository's own remote and credentials). Default false. */
  push?: boolean
}

/**
 * Appends each anchor to a file in a local git repository and commits it. The
 * history is the protection: an edited anchors file shows up in `git log -p`,
 * and a pushed commit lives on a host the database can't reach.
 */
export function gitAnchor(repo: string, opts: GitAnchorOptions = {}): AnchorSink {
  const file = opts.file ?? 'mcp-audit-anchors.jsonl'
  return async (a) => {
    await appendLine(join(repo, file), JSON.stringify(a) + '\n')
    await run('git', ['-C', repo, 'add', '--', file])
    await run('git', ['-C', repo, 'commit', '--quiet', '-m', `mcp-audit anchor: row ${a.id} ${a.row_hash.slice(0, 12)}`, '--', file])
    if (opts.push) await run('git', ['-C', repo, 'push', '--quiet'])
  }
}

/** Reads anchors written by fileAnchor or gitAnchor (JSON lines). */
export async function readAnchors(path: string): Promise<Anchor[]> {
  const text = await readFile(path, 'utf8')
  const out: Anchor[] = []
  text.split('\n').forEach((l, i) => {
    if (!l.trim()) return
    try { out.push(JSON.parse(l)) } catch { throw new Error(`${path}:${i + 1} is not valid JSON`) }
  })
  return out
}

#!/usr/bin/env node
// node:sqlite still prints an ExperimentalWarning on Node 22; it is noise for a CLI.
const emit = process.emitWarning
process.emitWarning = (w, ...rest) => {
  const text = typeof w === 'string' ? w : w?.message
  if (/SQLite is an experimental feature/.test(text ?? '')) return
  return emit.call(process, w, ...rest)
}
const { main } = await import('../dist/cli.js')
main(process.argv.slice(2)).then(code => { process.exitCode = code }, err => {
  console.error(err instanceof Error ? err.message : err)
  process.exitCode = 2
})

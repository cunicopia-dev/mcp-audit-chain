// A child process for the multi-process race: append N rows to the store at URL.
import { openStore } from '../../dist/index.js'

const [url, n, tag] = process.argv.slice(2)
const store = await openStore(url)
try {
  for (let i = 0; i < Number(n); i++) {
    await store.append({ call_id: crypto.randomUUID(), phase: 'call', caller: tag, tool: `t${i}` })
  }
} finally { await store.close() }

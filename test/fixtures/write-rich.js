// Cross-language fixture: write N audited calls with varied content (unicode,
// floats, nested args, errors, denials) to the store at URL. Its twin is
// python/tests/fixtures/write_rich.py: both write the same kinds of rows.
import { Auditor, openStore, summarizeArgs } from '../../dist/index.js'

const [url, n, tag] = process.argv.slice(2)
const store = await openStore(url)
const auditor = new Auditor({ store, onWriteError: (err) => { throw err } })
try {
  for (let i = 0; i < Number(n); i++) {
    const args = {
      i, text: `Ünïcödé ✓ \u{1F600} ${tag} ${i}`, f: i / 7, big: 1e21 * (i + 1), small: (i + 1) * 1e-7,
      list: [true, null, i, 2.5], nested: { z: i, a: 'é', '\u{1F600}': 1, B: [] }, long: 'x'.repeat(250), api_key: 'sk-secret',
    }
    const info = { caller: `node · ${tag}`, tool: `tool_${i % 3}`, scope: i % 2 ? 'write' : 'read', args: summarizeArgs('t', args),
      client_id: 'client', user_agent: 'ua/1.0 ' + 'é'.repeat(320) }
    if (i % 7 === 6) await auditor.deny(info, 'insufficient_scope')
    else if (i % 5 === 4) await auditor.run(info, () => { throw new Error(`boom "${i}"\n` + 'é'.repeat(600)) }).catch(() => {})
    else await auditor.run(info, () => ({ content: [{ type: 'text', text: `ok ${i}` }] }))
  }
} finally { await store.close() }

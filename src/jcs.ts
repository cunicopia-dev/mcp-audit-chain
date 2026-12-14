/**
 * RFC 8785 JSON Canonicalization Scheme (JCS): one byte-exact serialization of a
 * JSON value, so any language can recompute a hash over it.
 *
 * Keys are sorted by UTF-16 code units, there is no whitespace, numbers use the
 * ECMAScript shortest round-trip form (which JSON.stringify already produces), and
 * strings use JSON.stringify's escaping, which matches the RFC.
 */
export function canonicalize(value: unknown): string {
  if (value === null) return 'null'
  switch (typeof value) {
    case 'boolean': return value ? 'true' : 'false'
    case 'string': return JSON.stringify(value)
    case 'number':
      if (!Number.isFinite(value)) throw new TypeError(`JCS: ${value} is not a JSON number`)
      return JSON.stringify(value)
    case 'object': {
      if (Array.isArray(value)) return `[${value.map(v => canonicalize(v === undefined ? null : v)).join(',')}]`
      const obj = value as Record<string, unknown>
      const keys = Object.keys(obj).filter(k => obj[k] !== undefined).sort()
      return `{${keys.map(k => `${JSON.stringify(k)}:${canonicalize(obj[k])}`).join(',')}}`
    }
    default:
      throw new TypeError(`JCS: a ${typeof value} is not a JSON value`)
  }
}

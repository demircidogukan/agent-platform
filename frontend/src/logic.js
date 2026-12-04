// Turns the simple "condition rows" and "state update rows" people build in the UI
// into the Jinja the backend runs. Same rules as backend/scripts/make_collection_template.py.

export const COND_OPS = [
  { op: 'is', label: 'is', needsValue: true },
  { op: 'is_not', label: 'is not', needsValue: true },
  { op: 'matches', label: 'matches (any case)', needsValue: true },
  { op: 'contains', label: 'contains', needsValue: true },
  { op: 'gt', label: 'is greater than', needsValue: true, number: true },
  { op: 'gte', label: 'is at least', needsValue: true, number: true },
  { op: 'lt', label: 'is less than', needsValue: true, number: true },
  { op: 'lte', label: 'is at most', needsValue: true, number: true },
  { op: 'empty', label: 'is empty' },
  { op: 'not_empty', label: 'is not empty' },
  { op: 'not_date', label: 'is not a valid date' },
  { op: 'before_today', label: 'is a date before today' },
  { op: 'after_days', label: 'is more than N days after today', needsValue: true, number: true },
]
export const OP = Object.fromEntries(COND_OPS.map((o) => [o.op, o]))

export const SET_ACTIONS = [
  { action: 'set', label: 'set to' },
  { action: 'add', label: 'increase by' },
  { action: 'copy', label: 'copy from input' },
  { action: 'formula', label: 'formula (Jinja)' },
]

const isNum = (k) => k === 'number' || k === 'integer'

export function lit(value, kind = 'string') {
  if (isNum(kind)) return String(value === '' || value == null ? 0 : Number(value))
  if (kind === 'boolean') return ['true', '1', 'yes'].includes(String(value).toLowerCase()) ? 'true' : 'false'
  return `'${String(value ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'")}'`
}

// fields: { 'state.kyc': 'string', 'args.birth_year': 'string', ... }
export function compileCond(c, fields) {
  const L = c.left
  const kind = fields[L] || 'string'
  const v = c.value ?? ''
  switch (c.op) {
    case 'is': return `${L} == ${lit(v, kind)}`
    case 'is_not': return `${L} != ${lit(v, kind)}`
    case 'matches': return `${L}|normalize == ${lit(v)}|normalize`
    case 'contains': return `${lit(v)}|normalize in ${L}|normalize`
    case 'gt': return `${L} > ${lit(v, 'number')}`
    case 'gte': return `${L} >= ${lit(v, 'number')}`
    case 'lt': return `${L} < ${lit(v, 'number')}`
    case 'lte': return `${L} <= ${lit(v, 'number')}`
    case 'empty': return `not ${L}`
    case 'not_empty': return `${L}`
    case 'not_date': return `not (${L}|to_date)`
    case 'before_today': return `(${L}|string)[:10] < today`
    case 'after_days': return `(${L}|string)[:10] > today|add_days(${lit(v, 'number')})`
    default: return 'false'
  }
}

export function compileConds(conds, match, fields) {
  const parts = (conds || []).filter((c) => c.left).map((c) => compileCond(c, fields))
  if (parts.length < 2) return parts[0] || ''
  return parts.map((p) => `(${p})`).join(match === 'any' ? ' or ' : ' and ')
}

export function compileSet(u, varKind) {
  const kind = varKind || 'string'
  switch (u.action) {
    case 'set': return lit(u.input, kind)
    case 'add': return `state.${u.variable} + ${lit(u.input, 'number')}`
    case 'copy': return `args.${u.input} or ${isNum(kind) ? '0' : "''"}`
    default: return u.input ?? u.value ?? ''
  }
}

// ── plain-English descriptions for node cards ────────────────────────────────

const short = (left) => left.replace(/^state\./, '').replace(/^args\./, 'input ')
export function describeCond(c) {
  const o = OP[c.op]
  if (!o) return c.left
  return o.needsValue ? `${short(c.left)} ${o.label.replace(' (any case)', '')} ${c.value}` : `${short(c.left)} ${o.label}`
}
export function describeConds(conds, match) {
  const list = (conds || []).filter((c) => c.left)
  if (!list.length) return 'always'
  return list.map(describeCond).join(match === 'any' ? ' or ' : ' and ')
}
export function describeSet(u) {
  if (u.action === 'set') return `${u.variable} = ${u.input}`
  if (u.action === 'add') return `${u.variable} + ${u.input}`
  if (u.action === 'copy') return `${u.variable} ← input ${u.input}`
  return `${u.variable} = ƒ`
}

// Field catalog for condition rows: state variables (+ tool inputs inside a tool).
export function fieldCatalog(variables, params) {
  const f = {}
  for (const v of variables || []) if (v.name) f[`state.${v.name}`] = v.type === 'json' ? 'string' : v.type
  for (const p of params || []) if (p.name) f[`args.${p.name}`] = p.type
  return f
}

import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { NODE_DEFS, termsOf } from './nodeTypes.jsx'
import { COND_OPS, OP, SET_ACTIONS, compileConds, compileSet, describeConds, describeSet, fieldCatalog } from './logic.js'

const FILTER_OPS = [['eq', 'is'], ['neq', 'is not'], ['in', 'is one of (comma separated)'], ['not_in', 'is not one of'],
  ['gt', 'greater than'], ['gte', 'at least'], ['lt', 'less than'], ['lte', 'at most']]

const SOURCES = [
  ['customer', 'Ask the customer', 'The customer must say it. The agent asks if it is missing and never guesses.'],
  ['any', 'Customer or agent', 'The agent may take it from what was said or work it out (e.g. turn "next Friday" into a date).'],
  ['context', 'From context only', 'Filled from earlier tool results or data; the agent never asks the customer for it.'],
]

const TYPES = [['string', 'Text'], ['number', 'Decimal number'], ['integer', 'Whole number'], ['boolean', 'Yes / No']]

function Field({ label, help, children }) {
  return <label className="field"><span>{label}</span>{children}{help && <small>{help}</small>}</label>
}

// Pixel position of the caret inside a textarea/input (mirror-div technique), in viewport coordinates.
const MIRROR_PROPS = ['boxSizing', 'width', 'height', 'overflowX', 'overflowY', 'borderTopWidth', 'borderRightWidth', 'borderBottomWidth',
  'borderLeftWidth', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'fontStyle', 'fontVariant', 'fontWeight', 'fontStretch',
  'fontSize', 'lineHeight', 'fontFamily', 'textAlign', 'textTransform', 'textIndent', 'letterSpacing', 'wordSpacing', 'tabSize']
function caretCoords(el, pos) {
  const cs = getComputedStyle(el)
  const div = document.createElement('div')
  const isInput = el.tagName === 'INPUT'
  for (const p of MIRROR_PROPS) div.style[p] = cs[p]
  Object.assign(div.style, { position: 'absolute', visibility: 'hidden', top: '0', left: '-9999px',
    whiteSpace: isInput ? 'pre' : 'pre-wrap', wordWrap: isInput ? 'normal' : 'break-word' })
  div.textContent = el.value.slice(0, pos)
  const mark = document.createElement('span')
  mark.textContent = el.value.slice(pos) || '.'
  div.appendChild(mark)
  document.body.appendChild(div)
  const r = el.getBoundingClientRect()
  const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4
  const out = { left: r.left + mark.offsetLeft - el.scrollLeft, top: r.top + mark.offsetTop - el.scrollTop + lh }
  document.body.removeChild(div)
  out.left = Math.min(Math.max(out.left, r.left), r.right - 40)
  out.top = Math.min(Math.max(out.top, r.top + lh), r.bottom + 2)
  return out
}

// `{{` typed right before the caret, optionally followed by a partial name: "{{ sta", "{{state.na"
const TRIGGER = /\{\{\s*([\w.]*)$/

// A text box where typing {{ opens a variable picker at the cursor.
function JinjaText({ value, onChange, rows = 4, variables = [], args = [], mono, placeholder, hint = true }) {
  const ref = useRef(null)
  const [menu, setMenu] = useState(null) // { start, query, left, top }
  const [hi, setHi] = useState(0)
  const lastQuery = useRef(null)
  const hasVars = variables.length > 0 || args.length > 0
  const Tag = rows > 1 ? 'textarea' : 'input'

  const items = [
    ...variables.map((v) => ({ token: `state.${v.name}`, label: v.name, kind: 'state', hint: v.description || v.type || 'state variable' })),
    ...args.map((a) => ({ token: `args.${a}`, label: a, kind: 'arg', hint: 'tool input' })),
    { token: 'today', label: 'today', kind: 'sys', hint: "today's date (YYYY-MM-DD)" },
  ]
  const q = (menu?.query || '').toLowerCase().replace(/^(state|args)\.?/, '')
  const shown = menu ? items.filter((it) => !q || it.label.toLowerCase().includes(q) || it.token.toLowerCase().includes(q))
    .sort((a, b) => (b.label.toLowerCase().startsWith(q) ? 1 : 0) - (a.label.toLowerCase().startsWith(q) ? 1 : 0)) : []

  const check = () => {
    const el = ref.current
    if (!el || !hasVars || el.selectionStart !== el.selectionEnd) return setMenu(null)
    const at = el.selectionStart
    const m = TRIGGER.exec(el.value.slice(0, at))
    if (!m) { lastQuery.current = null; return setMenu(null) }
    if (lastQuery.current !== m[1]) { lastQuery.current = m[1]; setHi(0) }
    setMenu({ start: at - m[0].length, end: at, query: m[1], ...caretCoords(el, at) })
  }

  const pick = (it) => {
    const el = ref.current
    const v = value || ''
    let end = menu.end
    const tail = /^[\w.]*\s*\}\}/.exec(v.slice(end)) // replacing inside an existing {{ … }}
    if (tail) end += tail[0].length
    const token = `{{ ${it.token} }}`
    onChange(v.slice(0, menu.start) + token + v.slice(end))
    setMenu(null)
    const caret = menu.start + token.length
    requestAnimationFrame(() => { if (el) { el.focus(); el.selectionStart = el.selectionEnd = caret } })
  }

  // The "{ }" button: put "{{ " at the cursor and open the picker there.
  const openAtCursor = () => {
    const el = ref.current
    const v = value || ''
    const at = el ? el.selectionStart ?? v.length : v.length
    onChange(v.slice(0, at) + '{{ ' + v.slice(el?.selectionEnd ?? at))
    requestAnimationFrame(() => { if (el) { el.focus(); el.selectionStart = el.selectionEnd = at + 3; check() } })
  }

  const onKeyDown = (e) => {
    if (!menu || !shown.length) return
    if (e.key === 'ArrowDown') { e.preventDefault(); setHi((hi + 1) % shown.length) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi((hi - 1 + shown.length) % shown.length) }
    else if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); pick(shown[Math.min(hi, shown.length - 1)]) }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setMenu(null) }
  }

  return <div className="jtext">
    <Tag ref={ref} rows={rows > 1 ? rows : undefined} className={mono ? 'mono' : ''} value={value || ''} placeholder={placeholder}
      onChange={(e) => { onChange(e.target.value); requestAnimationFrame(check) }}
      onKeyDown={onKeyDown} onKeyUp={(e) => { if (!['ArrowDown', 'ArrowUp', 'Enter', 'Tab', 'Escape'].includes(e.key) || !menu) check() }}
      onClick={check} onBlur={() => setTimeout(() => setMenu(null), 120)} onScroll={() => menu && check()} />
    {hasVars && hint && <div className="jtext-hint">
      Type <code>{'{{'}</code> to insert a variable
      <button type="button" title="Insert a variable at the cursor" onMouseDown={(e) => e.preventDefault()} onClick={openAtCursor}>{'{ }'}</button>
    </div>}
    {menu && shown.length > 0 && createPortal(
      <div className="var-menu" style={{ left: menu.left, top: menu.top }} onMouseDown={(e) => e.preventDefault()}>
        {shown.map((it, i) => <div key={it.token} className={`vm-item ${i === hi ? 'on' : ''}`}
          onMouseEnter={() => setHi(i)} onClick={() => pick(it)}>
          <span className={`vm-k ${it.kind}`}>{it.kind === 'state' ? 'state' : it.kind === 'arg' ? 'input' : 'sys'}</span>
          <b>{it.label}</b><span className="vm-h">{it.hint}</span>
        </div>)}
        <div className="vm-foot">↑↓ choose · Enter insert · Esc close</div>
      </div>, document.body)}
  </div>
}

// ── condition builder ────────────────────────────────────────────────────────

function ConditionBuilder({ conds, match, onChange, fields, emptyText = 'Always (no conditions)' }) {
  const list = conds || []
  const keys = Object.keys(fields)
  const setRow = (i, patch) => onChange({ conditions: list.map((c, j) => (j === i ? { ...c, ...patch } : c)) })
  return <div className="conds">
    {list.length === 0 && <div className="muted small">{emptyText}</div>}
    {list.length > 1 && <div className="row small">Match
      <select className="inline" value={match || 'all'} onChange={(e) => onChange({ match: e.target.value })}>
        <option value="all">all of these</option><option value="any">any of these</option>
      </select></div>}
    {list.map((c, i) => <div key={i} className="cond">
      <select value={c.left} onChange={(e) => setRow(i, { left: e.target.value })}>
        <optgroup label="State">{keys.filter((k) => k.startsWith('state.')).map((k) => <option key={k} value={k}>{k.slice(6)}</option>)}</optgroup>
        {keys.some((k) => k.startsWith('args.')) && <optgroup label="Tool input">{keys.filter((k) => k.startsWith('args.')).map((k) => <option key={k} value={k}>input: {k.slice(5)}</option>)}</optgroup>}
      </select>
      <select value={c.op} onChange={(e) => setRow(i, { op: e.target.value })}>
        {COND_OPS.map((o) => <option key={o.op} value={o.op}>{o.label}</option>)}
      </select>
      {OP[c.op]?.needsValue
        ? <input value={c.value ?? ''} type={OP[c.op].number ? 'number' : 'text'} placeholder="value" onChange={(e) => setRow(i, { value: e.target.value })} />
        : <span />}
      <button className="x" title="Remove" onClick={() => onChange({ conditions: list.filter((_, j) => j !== i) })}>×</button>
    </div>)}
    <button className="link" disabled={!keys.length} onClick={() => onChange({ conditions: [...list, { left: keys[0], op: 'is', value: '' }] })}>+ Add condition</button>
    {!keys.length && <div className="muted small">Add state variables on the left first.</div>}
  </div>
}

function ShowJinja({ code }) {
  if (!code) return null
  return <details className="jinja"><summary>Show as Jinja</summary><code>{code}</code></details>
}

// ── tool ─────────────────────────────────────────────────────────────────────

function ParamCard({ p, onChange, onRemove }) {
  const src = SOURCES.find((s) => s[0] === (p.source || 'customer'))
  return <div className="card">
    <div className="row">
      <input className="mono" value={p.name} title="Name used in conditions and outputs" onChange={(e) => onChange({ name: e.target.value.replace(/[^A-Za-z0-9_]/g, '_') })} />
      <select value={p.type} onChange={(e) => onChange({ type: e.target.value })}>{TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
      <button className="x" title="Remove" onClick={onRemove}>×</button>
    </div>
    <input placeholder="Friendly name (e.g. birth year)" value={p.display_name || ''} onChange={(e) => onChange({ display_name: e.target.value })} />
    <input placeholder="What is it? (helps the agent fill it correctly)" value={p.description || ''} onChange={(e) => onChange({ description: e.target.value })} />
    <div className="row">
      <span className="small muted">Who provides it?</span>
      <select value={p.source || 'customer'} onChange={(e) => onChange({ source: e.target.value })}>
        {SOURCES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      <label className="check"><input type="checkbox" checked={p.required !== false} onChange={(e) => onChange({ required: e.target.checked })} /> required</label>
    </div>
    <small className="muted">{src[2]}</small>
  </div>
}

// Rows of "variable / action / value" state updates. Used by tool responses and by rules.
function StateUpdates({ sets, onChange, variables, params = [] }) {
  const varKind = Object.fromEntries(variables.map((v) => [v.name, v.type]))
  const setRow = (k, patch) => onChange(sets.map((x, j) => (j === k ? { ...x, ...patch } : x)))
  const actions = SET_ACTIONS.filter((a) => a.action !== 'copy' || params.length)
  return <>
    {sets.map((u, k) => {
      const action = u.action || 'formula'
      return <div key={k} className="cond">
        <select value={u.variable} onChange={(e) => setRow(k, { variable: e.target.value })}>
          <option value="">variable…</option>
          {variables.map((v) => <option key={v.name} value={v.name}>{v.name}</option>)}
        </select>
        <select value={action} onChange={(e) => setRow(k, { action: e.target.value, input: e.target.value === 'add' ? '1' : action === 'formula' ? '' : u.input })}>
          {actions.map((a) => <option key={a.action} value={a.action}>{a.label}</option>)}
        </select>
        {action === 'copy'
          ? <select value={u.input || ''} onChange={(e) => setRow(k, { input: e.target.value })}>
              <option value="">input…</option>{params.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
            </select>
          : <input className={action === 'formula' ? 'mono' : ''} type={action === 'add' ? 'number' : 'text'}
              value={u.input ?? u.value ?? ''} placeholder={action === 'formula' ? 'state.count * 2' : 'value'}
              onChange={(e) => setRow(k, { input: e.target.value })} />}
        <button className="x" title="Remove" onClick={() => onChange(sets.filter((_, j) => j !== k))}>×</button>
      </div>
    })}
    <button className="link" disabled={!variables.length} onClick={() => onChange([...sets, { variable: variables[0]?.name || '', action: 'set', input: '' }])}>+ Update a variable</button>
    {!variables.length && <div className="muted small">Add state variables on the left first.</div>}
    {sets.length > 0 && <ShowJinja code={sets.map((u) => `${u.variable} = ${compileSet(u, varKind[u.variable])}`).join('\n')} />}
  </>
}

function CaseCard({ c, i, count, open, onToggle, onChange, onMove, onRemove, variables, params, fields }) {
  const sets = c.set_state || []
  const advanced = c.mode === 'advanced' || (!c.mode && c.when)
  const whenText = advanced ? (c.when ? c.when : 'always') : describeConds(c.conditions, c.match)
  return <div className={`case ${open ? 'open' : ''}`}>
    <div className="case-h" onClick={onToggle}>
      <span className="num">{i + 1}</span>
      <div className="grow">
        <b>{c.label || `Response ${i + 1}`}</b>
        <div className="small muted">When: {whenText}{sets.length ? ` · sets ${sets.map((u) => u.variable).join(', ')}` : ''}</div>
      </div>
      <button disabled={i === 0} title="Move up" onClick={(e) => { e.stopPropagation(); onMove(-1) }}>↑</button>
      <button disabled={i === count - 1} title="Move down" onClick={(e) => { e.stopPropagation(); onMove(1) }}>↓</button>
      <button className="x" title="Delete response" onClick={(e) => { e.stopPropagation(); onRemove() }}>×</button>
    </div>
    {open && <div className="case-b">
      <Field label="Name"><input value={c.label || ''} onChange={(e) => onChange({ label: e.target.value })} /></Field>

      <div className="step"><span>1</span> When does this response apply?</div>
      {advanced
        ? <>
            <JinjaText rows={1} mono value={c.when} onChange={(v) => onChange({ when: v })} placeholder="e.g. args.birth_year == '1985' (empty = always)" />
            <button className="link" onClick={() => onChange({ mode: 'simple', conditions: c.conditions || [] })}>← Back to simple conditions</button>
          </>
        : <>
            <ConditionBuilder conds={c.conditions} match={c.match} fields={fields} onChange={onChange} emptyText="Always (use the last response as the fallback)" />
            <ShowJinja code={compileConds(c.conditions, c.match, fields)} />
            <button className="link subtle" onClick={() => onChange({ mode: 'advanced', when: compileConds(c.conditions, c.match, fields) })}>Write as Jinja instead</button>
          </>}

      <div className="step"><span>2</span> Update state (optional, runs top to bottom)</div>
      <StateUpdates sets={sets} onChange={(next) => onChange({ set_state: next })} variables={variables} params={params} />

      <div className="step"><span>3</span> What the tool returns to the agent</div>
      <JinjaText rows={6} mono value={c.output} onChange={(v) => onChange({ output: v })}
        variables={variables} args={params.map((p) => p.name)} />
      <small className="muted">JSON or plain text. Variables (type <code>{'{{'}</code>) are filled in <b>after</b> the state update above.</small>
    </div>}
  </div>
}

function ToolEditor({ d, set, variables }) {
  const params = d.parameters || []
  const cases = d.cases || []
  const [open, setOpen] = useState(0)
  const fields = fieldCatalog(variables, params)
  const setCase = (i, patch) => set({ cases: cases.map((c, j) => (j === i ? { ...c, ...patch } : c)) })
  const move = (i, dir) => {
    const next = [...cases]; const [c] = next.splice(i, 1); next.splice(i + dir, 0, c); set({ cases: next }); setOpen(i + dir)
  }
  return <>
    <Field label="Tool name" help="Lowercase letters, digits and _ (e.g. verify_birth_year). The agent sees this name.">
      <input className="mono" value={d.name} onChange={(e) => set({ name: e.target.value.replace(/[^A-Za-z0-9_]/g, '_') })} />
    </Field>
    <Field label="What does it do?" help="The agent decides when to call the tool from this description.">
      <textarea rows={2} value={d.description} onChange={(e) => set({ description: e.target.value })} />
    </Field>
    <Field label="Message while it runs (optional)" help="Sent word for word the moment the tool starts, before its result (e.g. Bilgilerinizi kontrol ediyorum.). If any tool has one, the agent stops writing its own “let me check” lines.">
      <JinjaText rows={1} value={d.wait_message} onChange={(v) => set({ wait_message: v })}
        variables={variables} args={params.map((p) => p.name)} placeholder="e.g. Bilgilerinizi kontrol ediyorum." />
    </Field>

    <div className="section">
      <div className="section-h">Inputs <button onClick={() => set({ parameters: [...params, { name: `input${params.length + 1}`, type: 'string', required: true, source: 'customer', description: '' }] })}>+ Add input</button></div>
      {params.length === 0 && <div className="muted small">No inputs. The agent calls it without asking anything.</div>}
      {params.map((p, i) => <ParamCard key={i} p={p}
        onChange={(patch) => set({ parameters: params.map((x, j) => (j === i ? { ...x, ...patch } : x)) })}
        onRemove={() => set({ parameters: params.filter((_, j) => j !== i) })} />)}
    </div>

    <div className="section">
      <div className="section-h">Mock responses
        <button onClick={() => { set({ cases: [...cases, { label: `Response ${cases.length + 1}`, mode: 'simple', match: 'all', conditions: [], set_state: [], output: '{"ok": true}' }] }); setOpen(cases.length) }}>+ Add response</button></div>
      <div className="hint-box">Checked from top to bottom; the <b>first</b> response whose conditions match is returned. Keep a response without conditions last as the fallback.</div>
      {cases.map((c, i) => <CaseCard key={i} c={c} i={i} count={cases.length} open={open === i}
        onToggle={() => setOpen(open === i ? -1 : i)} onChange={(patch) => setCase(i, patch)} onMove={(dir) => move(i, dir)}
        onRemove={() => set({ cases: cases.filter((_, j) => j !== i) })} variables={variables} params={params} fields={fields} />)}
    </div>
  </>
}

// ── knowledge ────────────────────────────────────────────────────────────────

function KnowledgeEditor({ d, set, kbs, variables, onOpenKbs }) {
  const kb = kbs.find((k) => k.id === d.kb_id)
  const fields = kb ? Object.entries(kb.fields || {}) : []
  const filters = d.filters || []
  const setF = (i, patch) => set({ filters: filters.map((f, j) => (j === i ? { ...f, ...patch } : f)) })
  return <>
    <Field label="Knowledge base" help={<a href="#" onClick={(e) => { e.preventDefault(); onOpenKbs() }}>Manage knowledge bases / import a file →</a>}>
      <select value={d.kb_id || ''} onChange={(e) => set({ kb_id: e.target.value, filters: [] })}>
        <option value="">choose…</option>
        {kbs.map((k) => <option key={k.id} value={k.id}>{k.name} ({k.count} records)</option>)}
      </select>
    </Field>
    <div className="row">
      <Field label="Results" help="How many matches to give the agent"><input type="number" min="1" max="20" value={d.top_k ?? 3} onChange={(e) => set({ top_k: Number(e.target.value) })} /></Field>
      <Field label="Min. similarity" help="0 – 1; higher = stricter"><input type="number" step="0.05" min="0" max="1" value={d.threshold ?? 0.3} onChange={(e) => set({ threshold: Number(e.target.value) })} /></Field>
    </div>
    <Field label="Search for (optional)" help="Empty = the customer's last message.">
      <JinjaText rows={1} value={d.query} onChange={(v) => set({ query: v })} variables={variables} />
    </Field>
    <div className="section">
      <div className="section-h">Filters
        <button disabled={!fields.length} onClick={() => set({ filters: [...filters, { field: fields[0][0], op: 'eq', value: '' }] })}>+ Add filter</button></div>
      {!kb && <div className="muted small">Pick a knowledge base first.</div>}
      {kb && !fields.length && <div className="muted small">This knowledge base has no filterable fields.</div>}
      {filters.map((f, i) => {
        const meta = kb?.fields?.[f.field]
        return <div key={i} className="card">
          <div className="row">
            <span className="small muted">Only records where</span>
            <select value={f.field} onChange={(e) => setF(i, { field: e.target.value })}>
              {fields.map(([name]) => <option key={name} value={name}>{name}</option>)}
            </select>
            <select value={f.op} onChange={(e) => setF(i, { op: e.target.value })}>
              {FILTER_OPS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <button className="x" title="Remove" onClick={() => set({ filters: filters.filter((_, j) => j !== i) })}>×</button>
          </div>
          <JinjaText rows={1} value={f.value} placeholder="value, or type {{ for a state variable" onChange={(v) => setF(i, { value: v })} variables={variables} />
          {meta?.values?.length > 0 && <div className="chips vals"><span className="chips-l">Values in file:</span>{meta.values.map((v) =>
            <button key={v} type="button" onClick={() => setF(i, { value: f.op === 'in' || f.op === 'not_in' ? (f.value ? `${f.value},${v}` : v) : v })}>{v}</button>)}</div>}
        </div>
      })}
      <small className="muted">If a value turns out empty (e.g. the state variable isn't filled yet), that filter is skipped.</small>
    </div>
  </>
}

function TermEditor({ d, set }) {
  const terms = termsOf(d)
  // Writing `terms` also drops the old flat fields of a single-term box.
  const save = (next) => set({ terms: next, name: undefined, description: undefined, synonyms: undefined })
  const setT = (i, patch) => save(terms.map((t, j) => (j === i ? { ...t, ...patch } : t)))
  return <>
    <div className="section">
      <div className="section-h row between"><span>Terms ({terms.length})</span>
        <button onClick={() => save([...terms, { name: '', description: '', synonyms: '' }])}>+ Add term</button></div>
      {terms.map((t, i) => <div key={i} className="card">
        <div className="row">
          <input className="grow" value={t.name} placeholder="Term, e.g. KYC" onChange={(e) => setT(i, { name: e.target.value })} />
          <button className="x" title="Remove term" onClick={() => save(terms.filter((_, j) => j !== i))}>×</button>
        </div>
        <textarea rows={2} value={t.description} placeholder="Meaning" onChange={(e) => setT(i, { description: e.target.value })} />
        <input value={t.synonyms} placeholder="Other ways people say it (comma separated)" onChange={(e) => setT(i, { synonyms: e.target.value })} />
      </div>)}
      {terms.length === 0 && <div className="muted small">No terms yet.</div>}
    </div>
  </>
}

// ── node editor panel ────────────────────────────────────────────────────────

export default function NodeEditor({ node, onChange, onClose, variables, kbs, onOpenKbs }) {
  const d = node.data
  const set = (patch) => onChange(node.id, patch)
  const def = NODE_DEFS[node.type]
  const fields = fieldCatalog(variables, [])
  return <div className="editor">
    <div className="editor-h" style={{ borderColor: def.color }}>
      <span>{def.icon} {def.label}</span>
      <button className="x big" title="Close" onClick={onClose}>×</button>
    </div>
    <div className="editor-b">
      <div className="hint-box">{def.help}</div>
      {d._error && <div className="error-box">⚠ {d._error}</div>}
      <Field label="Node title" help="Shown on the box, for people only.">
        <input value={d.title || ''} placeholder={node.type === 'tool' ? d.name || def.label : def.label} onChange={(e) => set({ title: e.target.value })} />
      </Field>
      {node.type === 'policy' && <>
            <Field label="What should the agent do?" help="Plain language. Use a numbered list for steps. Put tool names in `backticks`. Inserted variables show their live value during the chat.">
          <JinjaText rows={12} value={d.content} onChange={(v) => set({ content: v })} variables={variables} />
        </Field>
        <Field label="Priority" help="When two rules conflict, the higher priority wins.">
          <select value={d.weight || ''} onChange={(e) => set({ weight: e.target.value })}>
            <option value="">Normal</option><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
          </select>
        </Field>
      </>}
      {node.type === 'observation' && <>
            <Field label="How is it decided?">
          <select value={d.mode} onChange={(e) => set({ mode: e.target.value })}>
            <option value="expression">Check state values (exact)</option>
            <option value="llm">Let the AI judge the conversation</option>
          </select>
        </Field>
        {d.mode === 'expression' && <div className="section">
          <div className="section-h">True when</div>
          {d.conditions?.length || !d.expression
            ? <><ConditionBuilder conds={d.conditions} match={d.match} fields={fields} onChange={set} emptyText="Add at least one condition." />
                <ShowJinja code={compileConds(d.conditions, d.match, fields)} /></>
            : <JinjaText rows={1} mono value={d.expression} onChange={(v) => set({ expression: v })} />}
          <small className="muted">Re-checked right after a tool changes the state, in the same turn.</small>
        </div>}
        <Field label={d.mode === 'expression' ? 'Description (optional)' : 'Describe the situation'}
          help={d.mode === 'expression' ? 'Helps people and the agent understand what this means.' : 'e.g. The customer says they cannot pay this month'}>
          <textarea rows={3} value={d.condition} onChange={(e) => set({ condition: e.target.value })} />
        </Field>
      </>}
      {node.type === 'tool' && <ToolEditor d={d} set={set} variables={variables} />}
      {node.type === 'knowledge' && <KnowledgeEditor d={d} set={set} kbs={kbs} variables={variables} onOpenKbs={onOpenKbs} />}
      {node.type === 'canned' && <>
        <Field label="Example reply" help="The agent copies this wording and tone but adapts it to the conversation. Use {{ amount }} style placeholders for parts that change.">
          <textarea rows={6} value={d.template} onChange={(e) => set({ template: e.target.value })} />
        </Field>
        <Field label="When / how to use it (optional)" help="e.g. Use right before looking something up, not as a final answer.">
          <textarea rows={2} value={d.note} onChange={(e) => set({ note: e.target.value })} />
        </Field>
      </>}
      {node.type === 'reply' && <>
        <div className="hint-box">Sent exactly as written: no AI writes it, so the customer gets it instantly. It is the whole answer for that turn (tools of the rule don't run).</div>
        <Field label="Text">
          <JinjaText rows={6} value={d.text} onChange={(v) => set({ text: v })} variables={variables} />
        </Field>
      </>}
      {(node.type === 'policy' || node.type === 'observation') && <div className="section">
        <div className="section-h">When it applies, update state</div>
        <div className="hint-box">Runs once in every turn this {node.type === 'policy' ? 'rule' : 'condition'} applies. E.g. count guardrail hits with <code>guardrail_hits</code> increase by 1, then add a Condition <code>guardrail_hits ≥ 3</code> with a Fixed reply.{node.type === 'policy' && ' A lower-priority rule is then always checked by the matching AI instead of a cheap similarity search (a little more cost); High priority rules are checked that way anyway.'}</div>
        <StateUpdates sets={d.set_state || []} onChange={(next) => set({ set_state: next })} variables={variables} />
      </div>}
      {node.type === 'term' && <TermEditor d={d} set={set} />}
    </div>
  </div>
}

export function AgentEditor({ agent, onChange, onClose, variables }) {
  return <div className="editor">
    <div className="editor-h" style={{ borderColor: 'var(--brand)' }}>
      <span>🤖 Agent settings</span><button className="x big" title="Close" onClick={onClose}>×</button>
    </div>
    <div className="editor-b">
      <div className="hint-box">Who the agent is and how it talks. This applies to the whole conversation, so it isn't a box on the canvas: every rule belongs to this agent.</div>
      <Field label="Agent name"><input value={agent.name || ''} onChange={(e) => onChange({ name: e.target.value })} /></Field>
      <Field label="Personality and general instructions" help="Tone, language, goal. Inserted variables show their live value during the chat.">
        <JinjaText rows={10} value={agent.instructions} onChange={(v) => onChange({ instructions: v })} variables={variables} />
      </Field>
    </div>
  </div>
}

export { describeSet }

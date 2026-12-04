import { useState } from 'react'

const show = (v) => (v === '' || v == null ? '—' : typeof v === 'string' ? v : JSON.stringify(v))

// Define the conversation's state variables (name, type, starting value).
function VariablesEditor({ variables, setVariables }) {
  const [open, setOpen] = useState(null)
  const set = (i, patch) => setVariables(variables.map((v, j) => (j === i ? { ...v, ...patch } : v)))
  return <div className="vars">
    {variables.map((v, i) => <div key={i} className={`var ${open === i ? 'open' : ''}`}>
      <div className="var-h" onClick={() => setOpen(open === i ? null : i)}>
        <span className="mono">{v.name}</span><span className="muted small">= {v.default === '' || v.default == null ? '—' : String(v.default)}</span>
      </div>
      {open === i && <div className="var-b">
        <input className="mono" value={v.name} placeholder="name" onChange={(e) => set(i, { name: e.target.value.replace(/[^A-Za-z0-9_]/g, '_') })} />
        <select value={v.type} onChange={(e) => set(i, { type: e.target.value })}>
          <option value="string">Text</option><option value="integer">Whole number</option><option value="number">Decimal</option>
          <option value="boolean">Yes / No</option><option value="json">JSON</option>
        </select>
        <input value={v.default ?? ''} placeholder="starting value" onChange={(e) => set(i, { default: e.target.value })} />
        <input value={v.description || ''} placeholder="what it means (optional)" onChange={(e) => set(i, { description: e.target.value })} />
        <button className="link danger" onClick={() => { setVariables(variables.filter((_, j) => j !== i)); setOpen(null) }}>Delete variable</button>
      </div>}
    </div>)}
    <button className="link" onClick={() => { setVariables([...variables, { name: `variable${variables.length + 1}`, type: 'string', default: '', description: '' }]); setOpen(variables.length) }}>+ Add variable</button>
  </div>
}

// Live view of the conversation's state, beside the chat. Changed values glow for a few seconds.
export default function StatePanel({ values, recent, live, variables, setVariables, onCollapse }) {
  const [editing, setEditing] = useState(false)
  const descr = Object.fromEntries((variables || []).map((v) => [v.name, v.description]))
  const now = Date.now()
  return <div className="state-side">
    <div className="ss-h">
      <div><b>State</b><small>{editing ? 'variables & starting values' : live ? 'live · this conversation' : 'starting values'}</small></div>
      <div className="row">
        <button className={`x ${editing ? 'on' : ''}`} title={editing ? 'Back to live values' : 'Add or change variables'} onClick={() => setEditing(!editing)}>{editing ? '✓' : '✎'}</button>
        <button className="x" title="Hide state" onClick={onCollapse}>⟨</button>
      </div>
    </div>
    {editing ? <VariablesEditor variables={variables} setVariables={setVariables} /> : <div className="ss-list">
      {Object.entries(values).map(([k, v]) => {
        const hot = recent[k] && now - recent[k] < 6000
        return <div key={k} className={`ss-row ${hot ? 'hot' : ''}`} title={descr[k] || ''}>
          <span className="ss-k">{k}</span>
          <span className="ss-v">{show(v)}</span>
        </div>
      })}
      {!Object.keys(values).length && <div className="muted small">No state variables yet. Press ✎ to add one.</div>}
    </div>}
  </div>
}

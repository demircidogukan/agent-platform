import { useEffect, useState } from 'react'
import { api } from './api.js'

const keyText = (status, compat) => status === 'own' ? 'Key saved for this role'
  : compat ? 'No key (fine for a local server without auth)' : 'No key yet: required for OpenRouter'

const REASONING_TEXT = { minimal: 'Off (fastest)', low: 'Low', medium: 'Medium', high: 'High (slowest)' }

// true / false for a model OpenRouter lists, null while unknown (':nitro' etc. are routing variants).
function reasoningSupport(catalog, model) {
  if (!catalog || !model) return null
  const base = model.split(':')[0]
  if (!catalog.known.has(base)) return null
  return catalog.reasoning.has(base)
}

// Which model does what. Keys are write-only: the backend only says whether one is set.
export default function ModelsModal({ projectId, onClose, onSaved }) {
  const [info, setInfo] = useState(null)
  const [cfg, setCfg] = useState({})
  const [keys, setKeys] = useState({})       // role -> newly typed key ('' = unchanged)
  const [errors, setErrors] = useState([])
  const [busy, setBusy] = useState(false)
  const [catalog, setCatalog] = useState(null)

  useEffect(() => { api.models(projectId).then((r) => { setInfo(r); setCfg(r.config) }) }, [projectId])
  useEffect(() => {
    api.openrouterModels().then((r) => setCatalog({ known: new Set(r.known), reasoning: new Set(r.reasoning) })).catch(() => {})
  }, [])
  if (!info) return null

  const set = (role, patch) => setCfg((c) => ({ ...c, [role]: { ...c[role], ...patch } }))

  async function save() {
    setBusy(true)
    try {
      // A model without reasoning gets none (no level to choose).
      const config = Object.fromEntries(Object.entries(cfg).map(([role, m]) =>
        [role, m.provider === 'openrouter' && reasoningSupport(catalog, m.model) === false ? { ...m, reasoning: '' } : m]))
      const r = await api.saveModels(projectId, { config, keys })
      setInfo(r); setCfg(r.config); setKeys({}); setErrors(r.errors)
      if (!r.errors.length) { onSaved?.(); onClose() }
    } finally { setBusy(false) }
  }

  return <div className="modal-bg" onClick={onClose}>
    <div className="modal models" onClick={(e) => e.stopPropagation()}>
      <div className="modal-h"><b>⚙ Models</b><button className="x big" onClick={onClose}>×</button></div>
      <div className="modal-b models-b">
        <p className="muted small">Pick a provider and model for each job. <b>OpenAI-compatible</b> covers vLLM, Ollama, LM Studio, OpenAI and
          anything else that speaks the OpenAI API: enter its address (for vLLM usually <code>http://localhost:8000/v1</code>).
          There are no defaults: every box must be filled, or the test chat can't start. Changes apply to the next conversation you start.</p>
        {Object.entries(info.roles).map(([role, spec]) => {
          const m = cfg[role] || {}
          const compat = m.provider === 'openai_compatible'
          return <div key={role} className="role-card">
            <div className="role-h"><b>{spec.label}</b><span className="muted small">{spec.help}</span></div>
            <div className="role-grid">
              <label className="field"><span>Provider</span>
                <select value={m.provider} onChange={(e) => set(role, { provider: e.target.value })}>
                  {Object.entries(info.providers).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select></label>
              {compat && <label className="field"><span>Server address</span>
                <input className="mono" value={m.base_url} placeholder="http://localhost:8000/v1" onChange={(e) => set(role, { base_url: e.target.value })} /></label>}
              <label className="field"><span>Model</span>
                <input className={'mono' + (m.model ? '' : ' missing')} value={m.model} placeholder={compat ? 'name the server serves, e.g. Qwen/Qwen3-8B' : `required, e.g. ${spec.example}`}
                  onChange={(e) => set(role, { model: e.target.value })} /></label>
              {role === 'matching' && !compat && <label className="field"><span>Ranking model (decision)</span>
                <input className={'mono' + (m.decision_model ? '' : ' missing')} value={m.decision_model} placeholder={`required, e.g. ${spec.decision_example}`}
                  onChange={(e) => set(role, { decision_model: e.target.value })} />
                <small>Scores all rules in one request on OpenRouter's Decisions endpoint. Decision models have no reasoning setting.</small></label>}
              {role === 'matching' && compat && <small className="muted">No ranking model on vLLM: rules are scored with the model above.</small>}
              {spec.kind === 'llm' && (() => {
                const support = compat ? null : reasoningSupport(catalog, m.model)
                if (support === false) return <div className="field"><span>Reasoning</span>
                  <small className="muted">{m.model} has no reasoning setting.</small></div>
                return <label className="field"><span>Reasoning</span>
                  <select className={m.reasoning || (compat && !m.reasoning) ? '' : 'missing'} value={m.reasoning || ''} onChange={(e) => set(role, { reasoning: e.target.value })}>
                    <option value="" disabled={!compat}>{compat ? 'Model has no reasoning' : 'Choose…'}</option>
                    {info.reasoning.map((r) => <option key={r} value={r}>{REASONING_TEXT[r]}</option>)}
                  </select>
                  {compat ? <small>Only pick a level if the model on your server supports reasoning.</small>
                    : support === null && m.model ? <small>Not in OpenRouter's model list: check the name.</small>
                    : role === 'reply' && <small>Less reasoning = the first word appears sooner.</small>}</label>
              })()}
              {spec.kind === 'embedding' && <label className="field"><span>Vector size</span>
                <input value={m.dimensions} placeholder={compat ? 'auto-detect' : 'model default'} onChange={(e) => set(role, { dimensions: e.target.value })} />
                <small>Changing the embedding model means re-importing knowledge bases.</small></label>}
              <label className="field"><span>API key</span>
                <input type="password" autoComplete="new-password" value={keys[role] || ''} placeholder={info.keys[role] === 'own' ? '•••••••• (saved — type to replace)' : 'paste a key'}
                  onChange={(e) => setKeys((k) => ({ ...k, [role]: e.target.value }))} />
                <small>{keyText(info.keys[role], compat)}{info.keys[role] === 'own' && <> · <button className="link danger" onClick={() => setKeys((k) => ({ ...k, [role]: '__clear__' }))}>remove</button></>}
                  {keys[role] === '__clear__' && ' (will be removed)'}</small></label>
            </div>
          </div>
        })}
        {errors.map((e, i) => <div key={i} className="error-box">{e}</div>)}
        <p className="muted small">Keys are stored on the server in <code>data/secrets/</code>, never in the project file, and are never shown again.</p>
      </div>
      <div className="modal-f">
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save models'}</button>
      </div>
    </div>
  </div>
}

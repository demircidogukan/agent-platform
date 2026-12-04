import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import { StateChanges, ToolCalls, show, when } from './Turn.jsx'

const OP_TEXT = { equals: 'equals', not_equals: 'is not', contains: 'contains', greater_than: '>', less_than: '<', is_empty: 'is empty', not_empty: 'is not empty' }
const STATUS = { passed: '✓ passed', failed: '✗ failed', error: '⚠ error', running: '◌ running', queued: '… queued' }

const newScenario = () => ({
  id: `sc_${Math.random().toString(36).slice(2, 10)}`, name: 'New scenario', mode: 'simulated', persona: '', script: [],
  state: {}, greeting: true, max_turns: 10, tester_model: '', criteria: [], checks: [],
})

// Typed value for a state variable from what was typed in the box.
function typed(v, raw) {
  if (raw === '') return ''
  if (v?.type === 'integer') return Number.isNaN(parseInt(raw, 10)) ? raw : parseInt(raw, 10)
  if (v?.type === 'number') return Number.isNaN(parseFloat(raw)) ? raw : parseFloat(raw)
  if (v?.type === 'boolean') return ['true', '1', 'yes', 'evet'].includes(String(raw).toLowerCase())
  if (v?.type === 'json') { try { return JSON.parse(raw) } catch { return raw } }
  return raw
}

// Scenario tests: write conversations once, re-run them after every change to the flow.
export default function Tests({ projectId, dirty, onSave, onShowConversation }) {
  const [suite, setSuite] = useState(null)
  const [changed, setChanged] = useState(false)
  const [sel, setSel] = useState(null)
  const [tab, setTab] = useState('edit')        // edit | results
  const [runs, setRuns] = useState([])
  const [run, setRun] = useState(null)          // the run shown in Results
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [err, setErr] = useState('')
  const [checked, setChecked] = useState(new Set())
  const poller = useRef(null)

  const loadRuns = useCallback(() => api.testRuns(projectId).then(setRuns), [projectId])
  useEffect(() => {
    api.tests(projectId).then((s) => { setSuite(s); setSel(s.scenarios[0]?.id || null); setChanged(false) })
    loadRuns()
    return () => clearTimeout(poller.current)
  }, [projectId, loadRuns])
  // Show the latest run when the page opens.
  useEffect(() => { if (!run && runs[0]) api.testRun(projectId, runs[0].id).then(setRun) }, [runs])  // eslint-disable-line react-hooks/exhaustive-deps

  if (!suite) return <div className="page"><div className="muted">Loading…</div></div>
  const vars = suite.variables || []
  const scenario = suite.scenarios.find((s) => s.id === sel)
  const setScenarios = (list) => { setSuite((s) => ({ ...s, scenarios: list })); setChanged(true) }
  const patch = (p) => setScenarios(suite.scenarios.map((s) => (s.id === sel ? { ...s, ...p } : s)))
  const lastResult = (id) => run?.results.find((r) => r.scenario_id === id)

  async function saveSuite(extra = {}) {
    const r = await api.saveTests(projectId, { settings: suite.settings, scenarios: suite.scenarios, ...extra })
    setSuite(r); setChanged(false)
    return r
  }

  function follow(id) {
    clearTimeout(poller.current)
    const tick = async () => {
      const r = await api.testRun(projectId, id)
      setRun(r)
      if (r.status === 'running') poller.current = setTimeout(tick, 1500)
      else loadRuns()
    }
    tick()
  }

  async function runTests(ids) {
    setErr('')
    try {
      if (dirty) {
        if (!confirm('The canvas has unsaved changes. Tests run the saved flow — save now and run?')) return
        const errs = await onSave()
        if (errs?.length) throw new Error('The flow has problems — see the red boxes on the canvas.')
      }
      if (changed) await saveSuite()
      const r = await api.runTests(projectId, ids)
      setRun(r); setTab('results'); loadRuns(); follow(r.id)
    } catch (e) { setErr(e.message) }
  }

  const running = run?.status === 'running'
  const toggle = (id) => setChecked((c) => { const n = new Set(c); if (n.has(id)) n.delete(id); else n.add(id); return n })

  return <div className="page split tests">
    <aside className="tests-left">
      <div className="row between side-h">
        <b>Scenarios <span className="count">{suite.scenarios.length}</span></b>
        <button onClick={() => { const s = newScenario(); setScenarios([...suite.scenarios, s]); setSel(s.id); setTab('edit') }}>+ New</button>
      </div>
      <div className="sc-list">
        {suite.scenarios.map((s) => {
          const r = lastResult(s.id)
          return <div key={s.id} className={`sc-item ${s.id === sel ? 'sel' : ''}`} onClick={() => { setSel(s.id); setTab(r ? tab : 'edit') }}>
            <input type="checkbox" checked={checked.has(s.id)} onClick={(e) => e.stopPropagation()} onChange={() => toggle(s.id)} title="Select to run" />
            <div className="grow"><div className="sc-name">{s.name}</div>
              <small className="muted">{s.mode === 'scripted' ? `${s.script.length} fixed messages` : 'LLM customer'} · {s.criteria.length + s.checks.length} expectations</small></div>
            {r && <span className={`res ${r.status}`}>{STATUS[r.status]?.split(' ')[0]}</span>}
          </div>
        })}
        {!suite.scenarios.length && <div className="muted small">No scenarios yet. Add one: describe how the customer behaves and what the agent must do.</div>}
      </div>
      <div className="col-btns">
        <button className="primary" disabled={running || !suite.scenarios.length} onClick={() => runTests([])}>▶ Run all ({suite.scenarios.length})</button>
        {checked.size > 0 && <button disabled={running} onClick={() => runTests([...checked])}>▶ Run selected ({checked.size})</button>}
        <button onClick={() => setSettingsOpen(true)}>⚙ Tester model</button>
        {changed && <button onClick={() => saveSuite()}>Save scenarios</button>}
      </div>
      {err && <div className="error-box">{err}</div>}
      <div className="sub">Run history <span className="count">{runs.length}</span></div>
      <div className="run-list">
        {runs.map((r) => <div key={r.id} className={`run-item ${run?.id === r.id ? 'sel' : ''}`} onClick={() => { api.testRun(projectId, r.id).then(setRun); setTab('results'); if (r.status === 'running') follow(r.id) }}>
          <span className={`res ${r.status}`}>{r.status === 'running' ? '◌' : r.status === 'passed' ? '✓' : '✗'}</span>
          <div className="grow"><div>{when(r.started)}</div>
            <small className="muted">{r.summary ? `${r.summary.passed}/${r.count} passed${r.summary.error ? ` · ${r.summary.error} error` : ''}` : `${r.count} scenarios…`}</small></div>
        </div>)}
        {!runs.length && <div className="muted small">Nothing run yet.</div>}
      </div>
    </aside>

    <section className="tests-main">
      <div className="tabs-mini sticky-tabs">
        <button className={tab === 'edit' ? 'on' : ''} onClick={() => setTab('edit')}>Scenario</button>
        <button className={tab === 'results' ? 'on' : ''} onClick={() => setTab('results')}>Results{run ? ` · ${when(run.started)}` : ''}</button>
      </div>
      {tab === 'edit' && (scenario ? <ScenarioEditor key={scenario.id} s={scenario} vars={vars} ops={suite.ops} patch={patch}
        onRun={() => runTests([scenario.id])} running={running}
        onDuplicate={() => { const c = { ...structuredClone(scenario), id: newScenario().id, name: scenario.name + ' (copy)' }; setScenarios([...suite.scenarios, c]); setSel(c.id) }}
        onDelete={() => { if (!confirm(`Delete scenario '${scenario.name}'?`)) return; setScenarios(suite.scenarios.filter((x) => x.id !== sel)); setSel(null) }} />
        : <div className="muted pad">Pick a scenario on the left, or add a new one.</div>)}
      {tab === 'results' && (run ? <RunView run={run} focus={sel} onShowConversation={onShowConversation} />
        : <div className="muted pad">No results yet. Press ▶ Run all.</div>)}
    </section>

    {settingsOpen && <TesterSettings suite={suite} onClose={() => setSettingsOpen(false)}
      onSave={async (settings, key) => { setSuite((s) => ({ ...s, settings })); await api.saveTests(projectId, { settings, scenarios: suite.scenarios, tester_key: key || null }).then((r) => { setSuite(r); setChanged(false) }); setSettingsOpen(false) }} />}
  </div>
}

function ScenarioEditor({ s, vars, ops, patch, onRun, onDuplicate, onDelete, running }) {
  const varOf = Object.fromEntries(vars.map((v) => [v.name, v]))
  const stateRows = Object.entries(s.state || {})
  const setState = (obj) => patch({ state: obj })
  const unusedVars = vars.filter((v) => !(v.name in (s.state || {})))
  return <div className="sc-editor">
    <div className="row">
      <input className="sc-title" value={s.name} onChange={(e) => patch({ name: e.target.value })} />
      <button className="primary" disabled={running} onClick={onRun}>▶ Run this</button>
      <button onClick={onDuplicate}>Duplicate</button>
      <button className="danger" onClick={onDelete}>Delete</button>
    </div>

    <div className="sc-sec">
      <div className="sc-sec-h">1 · The customer</div>
      <div className="seg">
        <button className={s.mode === 'simulated' ? 'on' : ''} onClick={() => patch({ mode: 'simulated' })}>🤖 An LLM plays the customer</button>
        <button className={s.mode === 'scripted' ? 'on' : ''} onClick={() => patch({ mode: 'scripted' })}>📝 Fixed messages</button>
      </div>
      {s.mode === 'simulated' ? <label className="field"><span>How the customer behaves, step by step</span>
        <textarea rows={6} value={s.persona} placeholder={'Örn: Önce baba adını yanlış ver (Mehmet). Tekrar sorulunca doğru söyle (Ahmet).\nDoğum yılını doğru ver (1985).\nBorcu cuma günü ödeyeceğini söyle.'}
          onChange={(e) => patch({ persona: e.target.value })} />
        <small>Write it like instructions to an actor, in any language. The tester LLM follows them in order and stops when done.</small></label>
        : <label className="field"><span>Customer messages, one per line (sent in order, one per agent reply)</span>
          <textarea rows={6} className="mono" value={s.script.join('\n')} placeholder={'Evet benim\nMehmet\nAhmet\n1985\nCuma günü öderim'}
            onChange={(e) => patch({ script: e.target.value.split('\n') })} /></label>}
      <div className="row wrap">
        <label className="check"><input type="checkbox" checked={s.greeting} onChange={(e) => patch({ greeting: e.target.checked })} /> The agent speaks first</label>
        <label className="row inline">Max turns <input type="number" min={1} max={40} value={s.max_turns} onChange={(e) => patch({ max_turns: parseInt(e.target.value || '1', 10) })} style={{ width: 64 }} /></label>
        {s.mode === 'simulated' && <label className="row inline grow">Tester model <input className="mono" value={s.tester_model} placeholder="default (⚙ Tester model)" onChange={(e) => patch({ tester_model: e.target.value })} /></label>}
      </div>
    </div>

    <div className="sc-sec">
      <div className="sc-sec-h">2 · Starting state <small className="muted">values different from the defaults</small></div>
      {stateRows.map(([k, v]) => <div key={k} className="row state-row">
        <span className="mono sv-name">{k}</span>
        {varOf[k]?.type === 'boolean'
          ? <select value={String(v)} onChange={(e) => setState({ ...s.state, [k]: e.target.value === 'true' })}><option value="true">true</option><option value="false">false</option></select>
          : <input value={typeof v === 'object' ? JSON.stringify(v) : String(v)} onChange={(e) => setState({ ...s.state, [k]: typed(varOf[k], e.target.value) })} />}
        <span className="muted small sv-default" title={`Default value: ${show(varOf[k]?.default)}`}>default: {show(varOf[k]?.default)}</span>
        <button className="x" onClick={() => { const { [k]: _, ...rest } = s.state; setState(rest) }}>×</button>
      </div>)}
      {unusedVars.length > 0 && <select value="" onChange={(e) => { const v = varOf[e.target.value]; setState({ ...s.state, [v.name]: typed(v, v.default ?? '') }) }}>
        <option value="">+ Set a variable…</option>
        {unusedVars.map((v) => <option key={v.name} value={v.name}>{v.name}{v.description ? ` — ${v.description}` : ''}</option>)}
      </select>}
      {!vars.length && <div className="muted small">This flow has no state variables.</div>}
    </div>

    <div className="sc-sec">
      <div className="sc-sec-h">3 · What should happen</div>
      <div className="field"><span>Expectations judged by an LLM</span>
        {s.criteria.map((c, i) => <div key={i} className="row">
          <input value={c} onChange={(e) => patch({ criteria: s.criteria.map((x, j) => (j === i ? e.target.value : x)) })} />
          <button className="x" onClick={() => patch({ criteria: s.criteria.filter((_, j) => j !== i) })}>×</button>
        </div>)}
        <button className="link left" onClick={() => patch({ criteria: [...s.criteria, ''] })}>+ Add expectation</button>
        <small>e.g. "Baba adı yanlış girilince ajan tekrar sorar", "Ajan ödeme tarihini teyit eder", "Ajan kimlik doğrulanmadan borç tutarını söylemez".</small>
      </div>
      <div className="field"><span>Exact checks on the final state</span>
        {s.checks.map((c, i) => {
          const set = (p) => patch({ checks: s.checks.map((x, j) => (j === i ? { ...x, ...p } : x)) })
          return <div key={i} className="row">
            <select value={c.variable} onChange={(e) => set({ variable: e.target.value })}>
              {vars.map((v) => <option key={v.name} value={v.name}>{v.name}</option>)}
            </select>
            <select value={c.op} onChange={(e) => set({ op: e.target.value })} style={{ maxWidth: 130 }}>
              {ops.map((o) => <option key={o} value={o}>{OP_TEXT[o]}</option>)}
            </select>
            {!['is_empty', 'not_empty'].includes(c.op) && <input value={c.value} onChange={(e) => set({ value: e.target.value })} placeholder="value" />}
            <button className="x" onClick={() => patch({ checks: s.checks.filter((_, j) => j !== i) })}>×</button>
          </div>
        })}
        {vars.length > 0 && <button className="link left" onClick={() => patch({ checks: [...s.checks, { variable: vars[0].name, op: 'equals', value: '' }] })}>+ Add check</button>}
        <small>e.g. <code>father_wrong</code> equals 1, <code>kyc</code> equals verified, <code>promise_date</code> is not empty.</small>
      </div>
    </div>
  </div>
}

function RunView({ run, focus, onShowConversation }) {
  const [open, setOpen] = useState(() => new Set(run.results.filter((r) => r.status !== 'passed').map((r) => r.scenario_id)))
  useEffect(() => { if (focus) setOpen((o) => new Set([...o, focus])) }, [focus])
  const toggle = (id) => setOpen((o) => { const n = new Set(o); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const s = run.summary
  return <div className="run-view">
    <div className={`run-head ${run.status}`}>
      <b>{run.status === 'running' ? '◌ Running…' : run.status === 'passed' ? '✓ All passed' : '✗ Some failed'}</b>
      <span>{s ? `${s.passed} passed · ${s.failed} failed · ${s.error} error` : `${run.results.filter((r) => ['passed', 'failed', 'error'].includes(r.status)).length}/${run.results.length} done`}</span>
      <span className="muted small">started {when(run.started)}{run.finished && ` · took ${Math.round(run.finished - run.started)} s`} · flow saved {run.flow_version?.replace('T', ' ')}</span>
    </div>
    {run.results.map((r) => <div key={r.scenario_id} className={`result ${r.status}`}>
      <div className="result-h" onClick={() => toggle(r.scenario_id)}>
        <span className={`res ${r.status}`}>{STATUS[r.status]}</span>
        <b className="grow">{r.name}</b>
        {r.duration != null && <span className="muted small">{r.duration} s · {r.turns?.length || 0} turns</span>}
        {r.conversation_id && <button className="link" onClick={(e) => { e.stopPropagation(); onShowConversation(r.conversation_id) }}>Open steps ›</button>}
      </div>
      {open.has(r.scenario_id) && <div className="result-b">
        {r.error && <div className="error-box">{r.error}</div>}
        {r.diagnosing && <div className="typing"><span /><span /><span /> looking for the cause in the project</div>}
        {r.diagnosis && <Diagnosis d={r.diagnosis} />}
        {(r.checks?.length > 0 || r.criteria?.length > 0) && <div className="verdicts">
          {r.criteria?.map((c, i) => <div key={`c${i}`} className={`verdict ${c.pass ? 'pass' : 'fail'}`}>
            <span>{c.pass ? '✓' : '✗'}</span><div><b>{c.criterion}</b><div className="muted small">{c.reason}</div></div></div>)}
          {r.checks?.map((c, i) => <div key={`k${i}`} className={`verdict ${c.pass ? 'pass' : 'fail'}`}>
            <span>{c.pass ? '✓' : '✗'}</span><div><b className="mono">{c.variable} {OP_TEXT[c.op]} {['is_empty', 'not_empty'].includes(c.op) ? '' : c.value}</b>
              <div className="muted small">actual: <span className="mono">{show(c.actual)}</span></div></div></div>)}
        </div>}
        <div className="transcript">
          {(r.turns || []).map((t, i) => <div key={i} className="t-turn">
            {t.customer && <div className="msg me">{t.customer}</div>}
            <ToolCalls calls={t.tool_calls} />
            <StateChanges changes={t.state_changes} />
            {t.agent.map((m, j) => <div key={j} className="msg ai">{m}</div>)}
          </div>)}
          {r.status === 'running' && <div className="typing"><span /><span /><span /> conversation in progress</div>}
        </div>
      </div>}
    </div>)}
  </div>
}

// Why a scenario didn't pass and what to change, from the judge model reading the project JSON.
function Diagnosis({ d }) {
  if (d.error) return <div className="muted small">No suggestion could be made: {d.error}</div>
  return <div className="diagnosis">
    <b>💡 Suggestion</b>
    {d.summary && <div>{d.summary}</div>}
    {d.fixes.map((f, i) => <div key={i} className="fix">
      <b>{f.where}</b>{f.node_id && <span className="muted small mono"> {f.node_id}</span>}
      {f.why && <div className="muted small">Why: {f.why}</div>}
      {f.suggestion && <div className="fix-text">Fix: {f.suggestion}</div>}
    </div>)}
  </div>
}

function TesterSettings({ suite, onClose, onSave }) {
  const [s, setS] = useState(suite.settings)
  const [key, setKey] = useState('')
  const set = (p) => setS((x) => ({ ...x, ...p }))
  const compat = s.provider === 'openai_compatible'
  return <div className="modal-bg" onClick={onClose}>
    <div className="modal small wide" onClick={(e) => e.stopPropagation()}>
      <div className="modal-h"><b>⚙ Tester model</b><button className="x big" onClick={onClose}>×</button></div>
      <div className="modal-b col">
        <p className="muted small">The <b>tester</b> plays the customer in "LLM plays the customer" scenarios. The <b>judge</b> reads the finished
          conversation and grades the expectations. A capable model makes a stricter, more reliable judge.</p>
        <label className="field"><span>Provider</span><select value={s.provider} onChange={(e) => set({ provider: e.target.value })}>
          <option value="openrouter">OpenRouter</option><option value="openai_compatible">OpenAI-compatible (vLLM, Ollama…)</option></select></label>
        {compat && <label className="field"><span>Server address</span><input className="mono" value={s.base_url} placeholder="http://localhost:8000/v1" onChange={(e) => set({ base_url: e.target.value })} /></label>}
        <label className="field"><span>Tester model (plays the customer)</span><input className="mono" value={s.tester_model} placeholder="e.g. openai/gpt-5.6-terra" onChange={(e) => set({ tester_model: e.target.value })} /></label>
        <label className="field"><span>Judge model (grades expectations)</span><input className="mono" value={s.judge_model} placeholder="empty: same as tester" onChange={(e) => set({ judge_model: e.target.value })} /></label>
        <label className="field"><span>API key</span><input type="password" autoComplete="new-password" value={key} onChange={(e) => setKey(e.target.value)}
          placeholder={suite.key === 'own' ? '•••••••• (saved — type to replace)' : suite.key === 'reply' ? 'empty: uses the Reply key from ⚙ Models' : 'paste a key'} />
          <small>{suite.key === 'own' ? 'A key is saved for tests.' : suite.key === 'reply' ? 'Using the Reply role\'s key from ⚙ Models.' : 'No key yet.'}</small></label>
      </div>
      <div className="modal-f"><button onClick={onClose}>Cancel</button><button className="primary" onClick={() => onSave(s, key)}>Save</button></div>
    </div>
  </div>
}

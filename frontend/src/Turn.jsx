import { Steps } from './Chat.jsx'

export const show = (v) => (v === '' || v == null ? '—' : typeof v === 'string' ? v : JSON.stringify(v))
export const when = (ts) => new Date(ts * 1000).toLocaleString()
export const ms = (n) => (n == null ? '' : n < 1000 ? `${n} ms` : `${(n / 1000).toFixed(1)} s`)

export function ToolCalls({ calls }) {
  return (calls || []).map((tc, i) => <details key={i} className="toolcall">
    <summary>
      <span className="tc-name">🛠️ {tc.tool}</span>
      {Object.entries(tc.arguments || {}).map(([k, v]) => <span key={k} className="tc-arg">{k}: {show(v)}</span>)}
    </summary>
    <pre>{JSON.stringify(tc.result, null, 2)}</pre>
  </details>)
}

export function StateChanges({ changes }) {
  if (!changes?.length) return null
  return <div className="statechange">
    <span className="sc-l">State updated</span>
    {changes.map((x) => <span key={x.key} className="sc"><b>{x.key}</b> {show(x.from)} → <b>{show(x.to)}</b></span>)}
  </div>
}

// One request of a conversation, step by step: what the customer said, which rules the engine
// picked and why, tool calls, state changes, the agent's reply and the timing of every step.
export function TurnCard({ turn, index, highlight }) {
  const d = turn.detail || {}
  return <div className={`turn ${highlight ? 'hl' : ''} ${turn.status === 'error' ? 'bad' : ''}`} id={`turn-${turn.id}`}>
    <div className="turn-h">
      <b>#{index + 1}</b>
      <span className="muted">{when(turn.ts)}</span>
      <span className="tag mono" title="trace id">{turn.trace_id}</span>
      <span className="grow" />
      <span className="muted">{ms(turn.duration_ms)}</span>
      <span className={`res ${turn.status === 'ok' ? 'pass' : 'error'}`}>{turn.status === 'ok' ? '200' : turn.http_status}</span>
    </div>
    <div className="turn-b">
      {turn.message ? <div className="msg me">{turn.message}</div> : <div className="muted small">(conversation start: the agent greets first)</div>}
      {d.rules?.length > 0 && <div className="rules-used">
        <span className="sc-l">Rules used</span>
        {d.rules.map((r) => <span key={r.node_id} className="rule-chip" title={r.why}>📘 {r.title}</span>)}
      </div>}
      <ToolCalls calls={d.tool_calls} />
      <StateChanges changes={d.state_changes} />
      {(d.messages || []).map((m, i) => <div key={i} className="msg ai">{m}</div>)}
      {turn.error && <div className="error-box">{turn.error}</div>}
      {d.steps?.length > 0 && <Steps timing={{ total: d.total, first_token: d.first_token, steps: d.steps }} />}
      {d.rules?.some((r) => r.why) && <details className="steps"><summary>Why these rules</summary>
        <div className="steps-list">{d.rules.map((r) => <div key={r.node_id}><b>{r.title}</b>: {r.why || '—'}</div>)}</div>
      </details>}
      <details className="steps"><summary>Raw request / response</summary>
        <pre className="raw">{JSON.stringify({ request: d.request, messages: d.messages, tool_calls: d.tool_calls, state_before: d.state_before, state: d.state, events: d.events }, null, 2)}</pre>
      </details>
    </div>
  </div>
}

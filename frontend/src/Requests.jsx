import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import { TurnCard, ms, show, when } from './Turn.jsx'

const EMPTY = { trace_id: '', conversation_id: '', q: '', source: '', status: '', date_from: '', date_to: '' }
const PAGE = 100

// Every request the agent received (public API and scenario tests), filterable; a click opens
// the whole conversation, turn by turn.
export default function Requests({ projectId, openConversation, onOpened }) {
  const [filters, setFilters] = useState(EMPTY)
  const [applied, setApplied] = useState(EMPTY)
  const [data, setData] = useState({ total: 0, items: [] })
  const [page, setPage] = useState(0)
  const [err, setErr] = useState('')
  const [auto, setAuto] = useState(false)
  const [open, setOpen] = useState(null)     // {cid, rid}

  const load = useCallback(async () => {
    try {
      const params = Object.fromEntries(Object.entries(applied).filter(([, v]) => v))
      setData(await api.requests(projectId, { ...params, limit: PAGE, offset: page * PAGE })); setErr('')
    } catch (e) { setErr(e.message) }
  }, [projectId, applied, page])
  useEffect(() => { load() }, [load])
  useEffect(() => { if (!auto) return; const t = setInterval(load, 3000); return () => clearInterval(t) }, [auto, load])
  // Opened from elsewhere (a test result): show that conversation.
  useEffect(() => { if (openConversation) { setOpen(openConversation); onOpened?.() } }, [openConversation, onOpened])

  const set = (k) => (e) => setFilters((f) => ({ ...f, [k]: e.target.value }))
  const apply = (e) => { e?.preventDefault(); setPage(0); setApplied(filters) }
  const clear = () => { setFilters(EMPTY); setApplied(EMPTY); setPage(0) }

  return <div className="page split">
    <div className="page-main">
      <form className="filters" onSubmit={apply}>
        <label className="field"><span>Trace id</span><input className="mono" value={filters.trace_id} onChange={set('trace_id')} placeholder="contains…" /></label>
        <label className="field"><span>Conversation id</span><input className="mono" value={filters.conversation_id} onChange={set('conversation_id')} placeholder="conv_…" /></label>
        <label className="field"><span>Text</span><input value={filters.q} onChange={set('q')} placeholder="in message, reply or error" /></label>
        <label className="field"><span>From</span><input type="datetime-local" value={filters.date_from} onChange={set('date_from')} /></label>
        <label className="field"><span>To</span><input type="datetime-local" value={filters.date_to} onChange={set('date_to')} /></label>
        <label className="field narrow"><span>Source</span><select value={filters.source} onChange={set('source')}>
          <option value="">All</option><option value="api">API</option><option value="test">Tests</option></select></label>
        <label className="field narrow"><span>Result</span><select value={filters.status} onChange={set('status')}>
          <option value="">All</option><option value="ok">OK</option><option value="error">Error</option></select></label>
        <div className="row filter-btns">
          <button className="primary">Filter</button>
          <button type="button" onClick={clear}>Clear</button>
          <button type="button" onClick={load} title="Reload">↻</button>
          <label className="check" title="Reload every 3 seconds"><input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} /> live</label>
        </div>
      </form>
      {err && <div className="error-box">{err}</div>}
      <div className="muted small list-meta">{data.total} request{data.total === 1 ? '' : 's'}{data.total > PAGE && <> · page {page + 1} of {Math.ceil(data.total / PAGE)}
        <button className="link" disabled={!page} onClick={() => setPage(page - 1)}>‹ newer</button>
        <button className="link" disabled={(page + 1) * PAGE >= data.total} onClick={() => setPage(page + 1)}>older ›</button></>}</div>
      <div className="table-wrap">
        <table className="reqs">
          <thead><tr><th>Time</th><th>Source</th><th>Trace id</th><th>Conversation</th><th>Customer → Agent</th><th>Time</th><th /></tr></thead>
          <tbody>
            {data.items.map((r) => <tr key={r.id} className={open?.rid === r.id ? 'sel' : ''} onClick={() => setOpen({ cid: r.conversation_id, rid: r.id })}>
              <td className="nowrap">{when(r.ts)}</td>
              <td><span className={`tag src-${r.source}`}>{r.source}</span></td>
              <td className="mono cut" title={r.trace_id}>{r.trace_id}</td>
              <td className="mono cut" title={r.conversation_id}>{r.conversation_id || '—'}</td>
              <td className="cut wide"><span className="me-t">{r.message || '(start)'}</span> → <span className="muted">{r.error || show(r.reply)}</span></td>
              <td className="nowrap">{ms(r.duration_ms)}</td>
              <td><span className={`res ${r.status === 'ok' ? 'pass' : 'error'}`}>{r.status === 'ok' ? 'OK' : r.http_status}</span></td>
            </tr>)}
            {!data.items.length && <tr><td colSpan={7} className="muted empty-row">No requests yet. Call the API (see the API tab) or run a test.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
    {open && <ConversationPanel projectId={projectId} cid={open.cid} rid={open.rid} onClose={() => setOpen(null)}
      onFilter={(cid) => { const f = { ...EMPTY, conversation_id: cid }; setFilters(f); setApplied(f); setPage(0) }} />}
  </div>
}

function ConversationPanel({ projectId, cid, rid, onClose, onFilter }) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    setData(null); setErr('')
    if (!cid) { setErr('This request failed before a conversation was created.'); return }
    api.conversation(projectId, cid).then(setData).catch((e) => setErr(e.message))
  }, [projectId, cid, rid])
  useEffect(() => {
    if (data && rid) setTimeout(() => document.getElementById(`turn-${rid}`)?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 50)
  }, [data, rid])
  const c = data?.conversation
  return <div className="conv-panel">
    <div className="conv-h">
      <div><b>Conversation</b> <span className="mono">{cid}</span>
        {c && <div className="muted small">{c.label || c.source} · started {when(c.created)} · {data.turns.length} request{data.turns.length === 1 ? '' : 's'}</div>}</div>
      <div className="row">
        {cid && <button onClick={() => onFilter(cid)} title="Show only this conversation's requests in the list">Filter list</button>}
        <button className="x big" onClick={onClose}>×</button>
      </div>
    </div>
    <div className="conv-b">
      {err && <div className="error-box">{err}</div>}
      {c && Object.keys(c.initial_state || {}).length > 0 && <div className="init-state">
        <span className="sc-l">Starting state set by the caller</span>
        {Object.entries(c.initial_state).map(([k, v]) => <span key={k} className="sc"><b>{k}</b> = {show(v)}</span>)}
      </div>}
      {data?.turns.map((t, i) => <TurnCard key={t.id} turn={t} index={i} highlight={t.id === rid} />)}
      {data && data.turns.length > 0 && <details className="steps"><summary>Final state</summary>
        <pre className="raw">{JSON.stringify(data.turns[data.turns.length - 1].detail?.state, null, 2)}</pre></details>}
    </div>
  </div>
}

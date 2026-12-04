import { useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import StatePanel from './StatePanel.jsx'

const show = (v) => (v === '' || v == null ? '—' : typeof v === 'string' ? v : JSON.stringify(v))

function diff(a, b) {
  return Object.keys({ ...a, ...b })
    .filter((k) => JSON.stringify(a[k]) !== JSON.stringify(b[k]))
    .map((k) => ({ key: k, from: a[k], to: b[k] }))
}

// One-line summary of a tool result, e.g. `result: correct`.
function gist(data) {
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    const [k, v] = Object.entries(data)[0] || []
    return k ? `${k}: ${typeof v === 'object' ? '…' : v}` : ''
  }
  return String(data ?? '').slice(0, 50)
}

const KIND = {
  llm: { icon: '🧠', color: '#6366f1' }, tool: { icon: '🛠️', color: '#10b981' }, embed: { icon: '🔢', color: '#f59e0b' },
  kb: { icon: '📚', color: '#8b5cf6' }, reply: { icon: '⚡', color: '#e11d48' }, search: { icon: '🔎', color: '#0ea5e9' },
}
const secs = (s) => (s < 1 ? `${Math.round(s * 1000)} ms` : `${s.toFixed(1)} s`)
const RSN = { minimal: 'off', low: 'low', medium: 'medium', high: 'high' }

// Every step the engine ran for one reply, in start order, with a small waterfall bar.
// `reasoning` maps model id -> reasoning level chosen in Models (only for models that have one).
export function Steps({ timing, reasoning = {} }) {
  const total = timing.total || Math.max(...timing.steps.map((s) => s.start + s.duration), 0.001)
  const llm = timing.steps.filter((s) => s.kind === 'llm')
  const levels = [...new Set(llm.map((s) => reasoning[s.model]).filter(Boolean))]
  return <details className="steps">
    <summary>⏱ {secs(total)}{timing.first_token != null && <> · first word at <b>{secs(timing.first_token)}</b></>} · {timing.steps.length} steps · {llm.length} LLM calls{levels.length > 0 && <> · reasoning <b>{levels.join(', ')}</b></>}</summary>
    <div className="steps-list">
      <div className="tstep tstep-h"><span>Step</span><span>Reasoning</span><span>Timeline</span><span>Time</span></div>
      {timing.steps.map((s, i) => <div key={i} className="tstep" title={s.model ? `model: ${s.model}` : ''}>
        <span className="st-n">{KIND[s.kind]?.icon} {s.name}{s.ttft != null && <small className="ttft"> · 1st token {secs(s.ttft)}</small>}</span>
        <span className="st-r">{s.kind === 'llm' ? (reasoning[s.model] || 'N/A') : ''}</span>
        <span className="st-bar"><i style={{ left: `${(s.start / total) * 100}%`, width: `${Math.max((s.duration / total) * 100, 1.5)}%`, background: KIND[s.kind]?.color }} /></span>
        <span className="st-d">{secs(s.duration)}</span>
      </div>)}
    </div>
  </details>
}

// One round of a reply: the rules that came on, the tools they called, and whether the answer went out.
function StageText({ s, titleOf }) {
  const rules = Object.keys(s.rules)
  return <>
    {rules.length > 0 && <span className="st-rules">{rules.map(titleOf).join(', ')}</span>}
    {s.tools.map((t) => <span key={t} className="st-tool">→ 🛠 {t}</span>)}
    {s.reply && <span className="st-reply">{rules.length || s.tools.length ? '→ ' : ''}💬 reply</span>}
  </>
}

// Above the canvas while one round of a reply is shown alone.
export function StageBar({ stage, titleOf, onAll }) {
  return <div className="stagebar">
    <span className="stage-what"><StageText s={stage} titleOf={titleOf} /></span>
    <button title="Show everything this reply used" onClick={onAll}>Whole reply</button>
  </div>
}

export default function Chat({ projectId, version, beforeStart, onAgentStatus, defaults, variables, setVariables, onCollapse, onTurn,
  stageSel, onStage, titleOf = (id) => id }) {
  const [sid, setSid] = useState(null)
  const [events, setEvents] = useState([])
  const [state, setState] = useState(null)
  const [changes, setChanges] = useState([])       // [{after: offset, items: [...]}]
  const [recent, setRecent] = useState({})          // key -> timestamp (highlight)
  const [text, setText] = useState('')
  const [err, setErr] = useState('')
  const [timings, setTimings] = useState({})
  const [reasoning, setReasoning] = useState({})    // model id -> reasoning level (from Models)
  const [stateOpen, setStateOpen] = useState(true)
  const [preparing, setPreparing] = useState(null)  // seconds since the agent build started, while waiting
  const [picked, setPicked] = useState(null)       // trace of the reply shown on the canvas (null: the latest)  const [, tick] = useState(0)
  const live = useRef(null)
  const prev = useRef(null)
  const bottom = useRef(null)

  const reset = () => { setSid(null); setEvents([]); setState(null); setChanges([]); setRecent({}); setTimings({}); setPicked(null); live.current = null; prev.current = null }
  useEffect(reset, [projectId, version])
  useEffect(() => {
    api.models(projectId).then((r) => {
      const m = {}
      for (const [role, c] of Object.entries(r.config || {})) {
        if (c.model && c.reasoning && r.roles?.[role]?.kind === 'llm') m[c.model] = RSN[c.reasoning] || c.reasoning
      }
      setReasoning(m)
    }).catch(() => {})
  }, [projectId, version])
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [events, changes])

  function track(nextState, evs) {
    const full = { ...(defaults || {}), ...(nextState || {}) }
    if (prev.current) {
      const items = diff(prev.current, full)
      if (items.length) {
        const after = evs.reduce((m, e) => (e.kind === 'tool' ? Math.max(m, e.offset) : m), -1)
        setChanges((cs) => [...cs, { after, items }])
        const now = Date.now()
        setRecent((r) => ({ ...r, ...Object.fromEntries(items.map((i) => [i.key, now])) }))
        setTimeout(() => tick((x) => x + 1), 6100)
      }
    }
    prev.current = full
  }

  async function poll(session) {
    let after = 0
    let wait = 15
    let retries = 0
    let gaveUp = null
    while (live.current === session) {
      try {
        const r = await api.events(projectId, session, after, wait)
        if (live.current !== session) return
        setEvents(r.events)
        setState(r.state)
        setTimings(r.timings || {})
        track(r.state, r.events)
        const max = r.events.reduce((m, e) => Math.max(m, e.offset), -1)
        const st = [...r.events].reverse().find((e) => e.kind === 'status')?.status
        // While the agent is working, re-read quickly so streamed text shows up.
        after = st && st !== 'ready' ? max : max + 1
        // The turn's timings are written just after the reply: re-check soon until they arrive.
        const lastTrace = [...r.events].reverse().find((e) => e.trace && e.kind === 'message' && e.source === 'ai_agent')?.trace
        let pending = lastTrace && lastTrace !== gaveUp && !r.timings?.[lastTrace]?.total
        if (pending && ++retries > 8) { gaveUp = lastTrace; pending = false }
        if (!pending) retries = 0
        wait = pending ? 1 : 15
        // While the agent works, re-read often so streamed words appear as they arrive.
        if (st && st !== 'ready') await new Promise((res) => setTimeout(res, 120))
      } catch (e) {
        setErr(e.message)
        await new Promise((res) => setTimeout(res, 2000))
      }
    }
  }

  async function start() {
    setErr('')
    if (preparing !== null) return
    // The agent is built from the saved flow on the first conversation (and again after
    // a change); later conversations on the same flow reuse it and start at once.
    const t0 = Date.now()
    setPreparing(0)
    const ticker = setInterval(() => setPreparing(Math.floor((Date.now() - t0) / 1000)), 500)
    try {
      await beforeStart?.()
      onAgentStatus?.()
      const { session_id } = await api.newSession(projectId)
      reset()
      live.current = session_id
      prev.current = { ...(defaults || {}) }
      setSid(session_id)
      poll(session_id)
    } catch (e) { setErr(e.message) } finally { clearInterval(ticker); setPreparing(null); onAgentStatus?.() }
  }

  async function send(e) {
    e.preventDefault()
    if (!text.trim() || !sid) return
    const t = text; setText('')
    try { await api.send(projectId, sid, t) } catch (e2) { setErr(e2.message) }
  }

  // The turn shown on the canvas: the reply the user clicked, else the latest one Parlant reported.
  const turnTraces = Object.keys(timings).filter((t) => timings[t]?.rules)
  const lastTurn = [...events].reverse().find((e) => e.trace && turnTraces.includes(e.trace))?.trace
  const shown = picked && timings[picked] ? picked : lastTurn
  // The turn before it, to tell rules that just switched on from ones still on.
  const order = [...new Set(events.filter((e) => e.trace && turnTraces.includes(e.trace)).map((e) => e.trace))]
  const before = shown ? order[order.indexOf(shown) - 1] : undefined
  const shownKey = shown ? `${shown}:${before}:${JSON.stringify(timings[shown].rules)}:${JSON.stringify(timings[shown].stages)}:${events.length}` : ''
  useEffect(() => {
    if (!shown) { onTurn?.(null); return }
    const tools = events.filter((e) => e.kind === 'tool' && e.trace === shown).flatMap((e) => e.tool_calls.map((tc) => tc.tool))
    onTurn?.({ trace: shown, rules: timings[shown].rules, tools, stages: timings[shown].stages || [],
      before: Object.keys(timings[before]?.rules || {}) })
  }, [shownKey])  // eslint-disable-line react-hooks/exhaustive-deps

  const status = [...events].reverse().find((e) => e.kind === 'status')?.status
  const busy = sid && status && status !== 'ready'
  const shownState = { ...(defaults || {}), ...(state || {}) }
  // Attach each turn's timings to its last event (normally the agent's reply).
  const lastOfTrace = {}
  events.forEach((e) => { if (e.trace && e.kind !== 'status') lastOfTrace[e.trace] = e.offset })
  const maxOffset = events.reduce((m, e) => Math.max(m, e.offset), -1)
  // Each tool call of a reply worked on in several rounds -> the round it belongs to (a tool
  // called twice in one reply maps to its first, then its second round, ...).
  const toolStage = {}
  const seenTool = {}
  events.forEach((e) => {
    const stages = timings[e.trace]?.stages
    if (e.kind !== 'tool' || !(stages?.length > 1)) return
    e.tool_calls.forEach((tc, i) => {
      const k = `${e.trace}:${tc.tool}`
      const n = seenTool[k] = (seenTool[k] ?? -1) + 1
      const hits = stages.flatMap((s, j) => (s.tools.includes(tc.tool) ? [j] : []))
      if (hits.length) toolStage[`${e.id}-${i}`] = hits[Math.min(n, hits.length - 1)]
    })
  })
  const changeBlock = (c, i) => <div key={`c${i}`} className="statechange">
    <span className="sc-l">State updated</span>
    {c.items.map((x) => <span key={x.key} className="sc"><b>{x.key}</b> {show(x.from)} → <b>{show(x.to)}</b></span>)}
  </div>

  return <div className="chat-wrap">
    {stateOpen ? <StatePanel values={shownState} recent={recent} live={!!sid} variables={variables} setVariables={setVariables} onCollapse={() => setStateOpen(false)} />
      : <button className="state-strip" title="Show state" onClick={() => setStateOpen(true)}>State ›</button>}
    <div className="chat">
    <div className="chat-h">
      <div className="chat-title"><b>Test chat</b><small>{sid ? 'conversation in progress' : 'try the saved flow'}</small></div>
      <div className="row">
        {sid && <button disabled={preparing !== null} onClick={start} title="Start a new conversation">↺ Restart</button>}
        <button className="x big" title="Hide chat" onClick={onCollapse}>⟩</button>
      </div>
    </div>

    {preparing !== null && <div className="chat-empty"><div className="big-ico spin">⚙️</div><b>Preparing the agent… {preparing}s</b>
      <div className="muted small">Only the first conversation after a change waits for this.</div></div>}
    {preparing === null && !sid && <div className="chat-empty"><div className="big-ico">💬</div><b>Try the saved flow here</b>
      <button className="primary" onClick={start}>Start a conversation</button>
      <div className="muted small">The agent sends the first message. You play the customer.</div></div>}

    {sid && <div className="msgs">
      {events.map((e) => {
        const after = changes.map((c, i) => (c.after === e.offset ? changeBlock(c, i) : null))
        const t = e.trace && lastOfTrace[e.trace] === e.offset && timings[e.trace]
        if (t?.steps?.length) after.push(<Steps key={`t${e.id}`} timing={t} reasoning={reasoning} />)
        if (e.kind === 'message') {
          const mine = e.source === 'customer'
          const canPick = !mine && e.trace && turnTraces.includes(e.trace)
          const isShown = canPick && e.trace === shown && stageSel?.trace !== e.trace
          return [<div key={e.id} className={`msg ${mine ? 'me' : 'ai'} ${e.streaming ? 'streaming' : ''} ${canPick ? 'pickable' : ''} ${isShown ? 'shown' : ''}`}
            title={canPick ? 'Show on the canvas what this reply used' : undefined}
            onClick={canPick ? () => { setPicked(e.trace); onStage?.(null) } : undefined}>{e.text}</div>, ...after]
        }
        if (e.kind === 'tool') {
          return [...e.tool_calls.map((tc, i) => {
            const si = toolStage[`${e.id}-${i}`]
            const on = si != null && stageSel?.trace === e.trace && stageSel.i === si
            return <details key={`${e.id}-${i}`} className={`toolcall ${si != null ? 'pickable' : ''} ${on ? 'shown' : ''}`}>
            <summary title={si != null ? 'Show on the canvas what led to this call' : undefined}
              onClick={si != null ? () => { setPicked(e.trace); onStage?.(on ? null : { trace: e.trace, i: si }) } : undefined}>
              <span className="tc-name">🛠️ {tc.tool}</span>
              {Object.entries(tc.arguments || {}).map(([k, v]) => <span key={k} className="tc-arg">{k}: {show(v)}</span>)}
              <span className="tc-res">→ {gist(tc.result)}</span>
            </summary>
            <pre>{JSON.stringify(tc.result, null, 2)}</pre>
          </details>
          }), ...after]
        }
        return after
      })}
      {changes.filter((c) => c.after < 0 || c.after > maxOffset).map(changeBlock)}
      {busy && <div className="typing"><span /><span /><span /> agent is typing</div>}
      <div ref={bottom} />
    </div>}

    {err && <div className="error-box" onClick={() => setErr('')}>{err}</div>}
    {sid && <form className="composer" onSubmit={send}>
      <input value={text} placeholder="Write as the customer…" onChange={(e) => setText(e.target.value)} />
      <button className="primary" disabled={!text.trim()}>Send</button>
    </form>}
    </div>
  </div>
}

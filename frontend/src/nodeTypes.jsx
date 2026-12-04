import { BaseEdge, EdgeLabelRenderer, Handle, Position, getBezierPath, useReactFlow } from '@xyflow/react'
import { describeConds, describeSet } from './logic.js'

// Palette definitions: what a fresh node of each type looks like and what it is for.
export const NODE_DEFS = {
  policy: {
    label: 'Rule', icon: '📋', color: '#0ea5e9',
    hint: 'What the agent should do in a situation',
    help: 'Instructions in plain language, step by step if needed. Connect tools it may call, a Condition to switch it on only in certain situations, and knowledge it can look up.',
    data: () => ({ title: 'New rule', content: '', weight: '' }),
  },
  observation: {
    label: 'Condition', icon: '🔀', color: '#f59e0b',
    hint: 'Switches connected rules on only when true',
    help: 'Rules connected below a condition are active only while it is true. Check state values exactly, or describe the situation and let the AI decide.',
    data: () => ({ title: 'New condition', mode: 'expression', match: 'all', conditions: [], expression: '', condition: '' }),
  },
  tool: {
    label: 'Tool', icon: '🛠️', color: '#10b981',
    hint: 'An action with mock responses',
    help: 'Something the agent can do (check, fetch, save). You define its inputs and the mock responses it returns, and which state values each response updates. Connect it to the rule that uses it.',
    data: () => ({ title: '', name: 'new_tool', description: '', parameters: [], cases: [{ label: 'Default', mode: 'simple', match: 'all', conditions: [], when: '', set_state: [], output: '{"ok": true}' }] }),
  },
  knowledge: {
    label: 'Knowledge', icon: '📚', color: '#8b5cf6',
    hint: 'Look up answers in a knowledge base',
    help: 'Searches an imported Q&A file. Connected to a rule, it is searched only when that rule applies; unconnected, on every message. Filters narrow the results.',
    data: () => ({ title: 'Knowledge', kb_id: '', top_k: 3, threshold: 0.3, query: '', filters: [] }),
  },
  canned: {
    label: 'Example reply', icon: '💬', color: '#ec4899',
    hint: 'A sample message to copy the style from',
    help: 'An approved sample message. The agent imitates its wording, tone and length (it does not paste it verbatim). Connected to a rule, it is preferred when that rule applies.',
    data: () => ({ title: '', template: '', note: '' }),
  },
  reply: {
    label: 'Fixed reply', icon: '⚡', color: '#e11d48',
    hint: 'Sent word for word, no AI',
    help: 'This exact text is the whole answer: no model writes it, so it goes out instantly. Send it when the conversation starts, or connect it to a rule. With a state-check condition nothing calls the AI at all; with a rule the AI judges, matching still runs but writing the answer is skipped. Tools of that rule do not run on that turn.',
    data: () => ({ title: '', text: '', on_start: false, once: false }),
  },
  term: {
    label: 'Glossary term', icon: '🏷️', color: '#64748b',
    hint: 'Words the agent must understand',
    help: 'Company-specific words and abbreviations (e.g. "KYC", product names) so the agent understands customers and uses them correctly. Add as many terms as you like to one box. Always applies; no connections needed.',
    data: () => ({ title: 'Glossary', terms: [{ name: '', description: '', synonyms: '' }] }),
  },
}

const clip = (s, n = 110) => ((s || '').length > n ? s.slice(0, n).trimEnd() + '…' : (s || ''))

// Shows {{ state.x }} as a readable chip instead of raw Jinja.
export function Pretty({ text, n = 110 }) {
  const parts = clip(text, n).split(/(\{\{[^}]*\}\}|`[^`]+`)/g)
  return <>{parts.map((p, i) => {
    if (p.startsWith('{{')) return <span key={i} className="pill">{p.slice(2, -2).trim().replace(/^state\./, '')}</span>
    if (p.startsWith('`')) return <code key={i}>{p.slice(1, -1)}</code>
    return p
  })}</>
}

// Which connection dots a box shows. Tools, knowledge and example replies only hang
// below a rule, and glossary terms connect to nothing, so they get no "out" dot.
// (Hidden dots stay in place: the automatic dashed lines still attach to them.)
const DOTS = {
  policy: { in: true, out: true }, observation: { in: true, out: true },
  tool: { in: true, out: false }, knowledge: { in: true, out: false },
  canned: { in: true, out: false }, reply: { in: true, out: false }, term: { in: false, out: false },
}

function Shell({ id, type, title, selected, error, scope, turn, children }) {
  const def = NODE_DEFS[type]
  const dots = DOTS[type] || { in: true, out: true }
  const { deleteElements } = useReactFlow()
  return (
    <div className={`fnode ${selected ? 'sel' : ''} ${error ? 'err' : ''} ${turn?.fresh ? 'turn-on' : ''}`} style={{ '--c': def.color }}>
      <Handle type="target" position={Position.Top} isConnectable={dots.in} className={dots.in ? '' : 'dot-off'} />
      <button className="node-x" title="Delete" onClick={(e) => { e.stopPropagation(); deleteElements({ nodes: [{ id }] }) }}>×</button>
      <div className="fnode-head"><span className="fnode-icon">{def.icon}</span><span className="fnode-kind">{def.label}</span>
        {turn?.used && <span className={`turn-badge ${turn.fresh ? '' : 'still'}`}
          title={turn.why || 'Used in the selected turn of the test chat'}>
          {turn.focus ? (turn.fresh ? '● This step' : '✓ Earlier') : turn.fresh ? '✓ New this turn' : 'Still on'}</span>}</div>
      {title && <div className="fnode-title">{title}</div>}
      <div className="fnode-body">{children}</div>
      {scope && <div className={`fnode-scope ${scope.warn ? 'warn' : ''}`}>{scope.text}</div>}
      {error && <div className="fnode-err">⚠ {error}</div>}
      <Handle type="source" position={Position.Bottom} isConnectable={dots.out} className={dots.out ? '' : 'dot-off'} />
    </div>
  )
}

const Line = ({ k, children }) => <div className="kv"><span>{k}</span><div>{children}</div></div>

// "When it applies, update state" of a rule or condition.
function RuleUpdates({ data }) {
  const vars = [...new Set((data.set_state || []).map((u) => u.variable).filter(Boolean))]
  return vars.length > 0 && <Line k="Updates">{vars.map((v) => <span key={v} className="pill">{v}</span>)}</Line>
}

function PolicyNode({ id, data, selected }) {
  return <Shell id={id} type="policy" title={data.title} selected={selected} error={data._error} scope={data._scope} turn={data._turn}>
    <div className="desc"><Pretty text={data.content} /></div>
    {data.weight === 'high' && <span className="tag hi">high priority</span>}
    <RuleUpdates data={data} />
  </Shell>
}

function ObservationNode({ id, data, selected }) {
  const simple = data.mode === 'expression' && data.conditions?.length
  return <Shell id={id} type="observation" title={data.title} selected={selected} error={data._error} scope={data._scope} turn={data._turn}>
    {data.mode === 'expression'
      ? <Line k="True when">{simple ? <b>{describeConds(data.conditions, data.match)}</b> : <code>{clip(data.expression, 60)}</code>}</Line>
      : <Line k="AI decides">“{clip(data.condition, 90)}”</Line>}
    {data._setBy?.length > 0 && <Line k="Changed by">{data._setBy.map((t) => <span key={t} className="pill">{t}</span>)}</Line>}
    <RuleUpdates data={data} />
  </Shell>
}

function ToolNode({ id, data, selected }) {
  const params = data.parameters || []
  const cases = data.cases || []
  const updates = [...new Set(cases.flatMap((c) => (c.set_state || []).map((s) => s.variable)))]
  return <Shell id={id} type="tool" title={data.title || data.name} selected={selected} error={data._error} scope={data._scope} turn={data._turn}>
    {data.title && <Line k="Tool name"><code>{data.name}</code></Line>}
    <div className="desc">{clip(data.description, 80)}</div>
    {params.length > 0 && <Line k="Inputs">{params.map((p) => p.display_name || p.name).join(', ')}</Line>}
    <Line k="Responses">
      <ol className="cases">{cases.slice(0, 4).map((c, i) => <li key={i}>{c.label || `Response ${i + 1}`}</li>)}
        {cases.length > 4 && <li className="more">+{cases.length - 4} more</li>}</ol>
    </Line>
    {updates.length > 0 && <Line k="Updates">{updates.map((v) => <span key={v} className="pill">{v}</span>)}</Line>}
  </Shell>
}

const OPS = { eq: '=', neq: '≠', in: 'is one of', not_in: 'is not one of', gt: '>', gte: '≥', lt: '<', lte: '≤' }
function KnowledgeNode({ id, data, selected }) {
  const kb = data._kb
  return <Shell id={id} type="knowledge" title={data.title} selected={selected} error={data._error} scope={data._scope} turn={data._turn}>
    {kb ? <Line k="Source">📦 {kb.name} <span className="muted">· {kb.count} records</span></Line> : <div className="warn">No knowledge base picked</div>}
    {(data.filters || []).map((f, i) => <Line key={i} k={i ? 'and' : 'Only'}>{f.field} {OPS[f.op] || f.op} <Pretty text={String(f.value)} n={40} /></Line>)}
    <Line k="Returns">top {data.top_k || 3} matches</Line>
    {kb && Object.keys(kb.fields || {}).length > 0 && <div className="tiny">Filterable by: {Object.keys(kb.fields).join(', ')}</div>}
  </Shell>
}

function CannedNode({ id, data, selected }) {
  return <Shell id={id} type="canned" title={data.title} selected={selected} error={data._error} scope={data._scope} turn={data._turn}>
    <div className="quote">“<Pretty text={data.template} />”</div>
  </Shell>
}

function ReplyNode({ id, data, selected }) {
  return <Shell id={id} type="reply" title={data.title} selected={selected} error={data._error} scope={data._scope} turn={data._turn}>
    <div className="quote">“<Pretty text={data.text} />”</div>
    {data.once && <span className="tag">once per conversation</span>}  </Shell>
}

// Entries of a glossary box. Older projects stored one term flat in data.
export const termsOf = (d) => Array.isArray(d.terms) ? d.terms
  : (d.name || d.description ? [{ name: d.name || '', description: d.description || '', synonyms: d.synonyms || '' }] : [])

function TermNode({ id, data, selected }) {
  const terms = termsOf(data)
  return <Shell id={id} type="term" title={data.title || 'Glossary'} selected={selected} error={data._error} scope={{ text: '🌐 Always known by the agent' }}>
    {terms.length === 0 && <div className="warn">No terms yet</div>}
    {terms.slice(0, 6).map((t, i) => <Line key={i} k={t.name || '…'}>{clip(t.description, 70)}
      {t.synonyms && <span className="muted"> · also: {t.synonyms}</span>}</Line>)}
    {terms.length > 6 && <div className="tiny">+{terms.length - 6} more</div>}
  </Shell>
}

// The agent itself, drawn as the root of the flow. Not a building block: it can't be
// deleted or connected by hand. Lines from it are drawn automatically (see autoEdges).
function AgentHub({ data, selected }) {
  return <div className={`hub ${selected ? 'sel' : ''}`}>
    <span className="hub-ico">🤖</span>
    <div><b>{data.name || 'Agent'}</b><small>Click to edit personality & instructions</small></div>
    <Handle type="source" position={Position.Bottom} isConnectable={false} />
  </div>
}

export const nodeTypes = {
  __agent: AgentHub,
  policy: PolicyNode, observation: ObservationNode, tool: ToolNode,
  knowledge: KnowledgeNode, canned: CannedNode, reply: ReplyNode, term: TermNode,
}

// ── edges ────────────────────────────────────────────────────────────────────

export const EDGE_KINDS = {
  uses: { label: 'uses', color: '#10b981', help: 'The rule may call this tool' },
  when: { label: 'only when', color: '#f59e0b', help: 'The rule is active only while the condition is true' },
  after: { label: 'after', color: '#0ea5e9', help: 'The lower rule applies only after the upper one' },
  looks_up: { label: 'looks up', color: '#8b5cf6', help: 'Knowledge is searched when the rule applies' },
  example: { label: 'example', color: '#ec4899', help: 'Preferred reply style for the rule' },
  replies: { label: 'replies', color: '#e11d48', help: 'When the rule applies, this exact text is the answer (no AI writes it)' },
}

const RULES = ['policy', 'observation']
export function edgeMeaning(a, b) {
  const pair = new Set([a, b])
  if (RULES.includes(a) && RULES.includes(b)) {
    if (pair.has('observation') && pair.has('policy')) return 'when'
    return 'after'
  }
  const rule = RULES.includes(a) || RULES.includes(b)
  if (rule && pair.has('tool')) return 'uses'
  if (rule && pair.has('canned')) return 'example'
  if (rule && pair.has('reply')) return 'replies'
  if (rule && pair.has('knowledge')) return 'looks_up'
  return null
}

function LabeledEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data, selected }) {
  const [path, x, y] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition })
  const { deleteElements } = useReactFlow()
  const kind = EDGE_KINDS[data?.kind] || { label: '?', color: '#94a3b8' }
  const active = selected || data?.hover
  const turn = data?.turn  // 'new' | 'on' | 'off' while a test-chat turn is shown
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} interactionWidth={24} className={turn ? `turn-${turn}` : ''}
      style={{ stroke: kind.color, strokeWidth: active || turn === 'new' ? 3 : 2 }} />
    <EdgeLabelRenderer>
      <div className={`edge-label nodrag nopan ${active ? 'active' : ''} ${turn ? `turn-${turn}` : ''}`} title={kind.help}
        style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)`, '--c': kind.color }}
        onMouseEnter={data?.onHover} onMouseLeave={data?.onLeave}>
        {kind.label}
        <button title="Remove connection" onClick={() => deleteElements({ edges: [{ id }] })}>×</button>
      </div>
    </EdgeLabelRenderer>
  </>
}

// Drawn by the studio, not by the user: shows a link that exists anyway.
function AutoEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data }) {
  const [path, x, y] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition })
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} className={data.turn ? `turn-${data.turn}` : ''}
      style={{ stroke: data.color, strokeWidth: data.turn === 'new' ? 2.5 : 1.5, strokeDasharray: '5 5', opacity: 0.75 }} />
    <EdgeLabelRenderer>
      <div className={`edge-label auto nodrag nopan ${data.turn ? `turn-${data.turn}` : ''}`} title={data.help}
        style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)`, '--c': data.color }}>{data.label}</div>
    </EdgeLabelRenderer>
  </>
}

export const edgeTypes = { labeled: LabeledEdge, auto: AutoEdge }

export const HUB = '__agent'

// Vars a condition reads, and vars a tool writes (from its cases' state updates).
const reads = (n) => {
  const out = new Set((n.data.conditions || []).map((c) => c.left).filter((l) => l?.startsWith('state.')).map((l) => l.slice(6)))
  for (const m of (n.data.mode === 'expression' ? n.data.expression || '' : '').matchAll(/state\.(\w+)/g)) out.add(m[1])
  return out
}
const writes = (n) => new Set([...(n.data.cases || []).flatMap((c) => c.set_state || []), ...(n.data.set_state || [])]
  .map((u) => u.variable).filter(Boolean))

// Links that exist without a drawn connection:
//  - the agent → every rule (and knowledge / example) that applies to every message,
//    and every condition it checks on every message (one no other rule gates)
//  - a tool → a condition, when the tool changes a value the condition checks
// Tool → condition links (onDemand) are shown only while one of their ends is selected; the boxes say it in text.
export function autoEdges(nodes, edges) {
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]))
  const out = []
  const gated = (id) => edges.some((e) => (e.target === id && ['policy', 'observation'].includes(byId[e.source]?.type))
    || (e.source === id && byId[e.target]?.type === 'observation'))
  const touched = (id) => edges.some((e) => e.source === id || e.target === id)
  const hub = (n, label, help, color = '#94a3b8', onDemand = false) => out.push({
    id: `auto-hub-${n.id}`, source: HUB, target: n.id, type: 'auto', deletable: false, selectable: false, focusable: false,
    markerEnd: { type: 'arrowclosed', color }, data: { label, help, color, onDemand },
  })
  for (const n of nodes) {
    if (n.type === 'policy' && !gated(n.id)) hub(n, 'always on', 'No condition: the agent considers this rule on every message')
    // A condition no other rule gates is checked by the agent itself on every message.
    if (n.type === 'observation' && !edges.some((e) => e.target === n.id && RULES.includes(byId[e.source]?.type)))
      hub(n, n.data.mode === 'expression' ? 'checks each message (code)' : 'checks each message',
        n.data.mode === 'expression' ? 'The agent checks this condition on every message, in code (no AI cost)'
          : 'The agent asks the AI whether this condition holds on every message')
    if (n.type === 'knowledge' && !touched(n.id)) hub(n, 'every message', 'Not tied to a rule: searched on every message', '#8b5cf6')
    if (n.type === 'canned' && !touched(n.id)) hub(n, 'all replies', 'Not tied to a rule: a style example for every reply', '#ec4899')
    if (n.type === 'reply' && n.data.on_start) hub(n, 'conversation start', 'Sent as the first message of every conversation, no AI', '#e11d48')
    if (n.type === 'term') hub(n, 'glossary', 'Terms always apply', '#64748b')
  }
  // Tools, and rules that update state when they apply.
  const tools = nodes.filter((n) => n.type === 'tool' || (RULES.includes(n.type) && n.data.set_state?.length))
  for (const c of nodes.filter((n) => n.type === 'observation' && n.data.mode === 'expression')) {
    const r = reads(c)
    for (const t of tools) {
      if (t.id === c.id) continue
      const vars = [...writes(t)].filter((v) => r.has(v))
      if (vars.length) out.push({
        id: `auto-set-${t.id}-${c.id}`, source: t.id, target: c.id, type: 'auto', deletable: false, selectable: false, focusable: false,
        markerEnd: { type: 'arrowclosed', color: '#f59e0b' },
        data: { onDemand: true, label: `sets ${vars.join(', ')}`, color: '#f59e0b', help: `${t.data.name || t.data.title} changes ${vars.join(', ')}, which this condition checks` },
      })
    }
  }
  return out
}

// ── "where does this apply" line shown at the bottom of each node ─────────────

export function scopeOf(node, nodes, edges) {
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]))
  const linked = edges.filter((e) => e.source === node.id || e.target === node.id)
    .map((e) => byId[e.source === node.id ? e.target : e.source]).filter(Boolean)
  const name = (n) => n.data.title || n.data.name || NODE_DEFS[n.type].label
  const rules = linked.filter((n) => RULES.includes(n.type))
  const list = (ns) => ns.map(name).join(', ')
  switch (node.type) {
    case 'policy': {
      const conds = linked.filter((n) => n.type === 'observation')
      const before = edges.filter((e) => e.target === node.id && byId[e.source]?.type === 'policy').map((e) => byId[e.source])
      if (conds.length && conds.every((c) => c.data.mode === 'expression'))
        return { text: `⚡ On exactly while: ${list(conds)} (checked in code, no AI)` }
      if (conds.length) return { text: `⚡ Active only when: ${list(conds)}` }
      if (before.length) return { text: `⏭ Applies after: ${list(before)}` }
      return { text: '🌐 Always considered' }
    }
    case 'observation': {
      // It switches on rules (and conditions below it), but can also act on its own:
      // send a fixed reply, use attached tools / knowledge / examples, or update state.
      const on = [...linked.filter((n) => n.type === 'policy'),
        ...edges.filter((e) => e.source === node.id && byId[e.target]?.type === 'observation').map((e) => byId[e.target])]
      const parts = []
      const add = (label, type) => {
        const ns = linked.filter((n) => n.type === type)
        if (ns.length) parts.push(`${label}: ${list(ns)}`)
      }
      if (on.length) parts.push(`Switches on: ${list(on)}`)
      add('Sends', 'reply')
      add('Uses', 'tool')
      add('Looks up', 'knowledge')
      add('Example', 'canned')
      if (parts.length) return { text: parts.join(' · ') }
      if (node.data.set_state?.some((u) => u.variable)) return { text: 'Only updates state' }
      return { text: '⚠ Not connected to anything yet', warn: true }
    }
    case 'tool':
      return rules.length ? { text: `Used by: ${list(rules)}` } : { text: '⚠ Not connected — the agent can’t use it yet', warn: true }
    case 'knowledge':
      return rules.length ? { text: `Searched when: ${list(rules)}` } : { text: '🌐 Searched on every message' }
    case 'reply': {
      const parts = []
      if (node.data.on_start) parts.push('conversation start')
      if (rules.length) parts.push(list(rules))
      return parts.length ? { text: `⚡ Sent instantly on: ${parts.join(', ')}` }
        : { text: '⚠ Connect a rule or tick “send when the conversation starts”', warn: true }
    }
    case 'canned':
      return rules.length ? { text: `Preferred for: ${list(rules)}` } : { text: '🌐 Style example for every reply' }
    default:
      return null
  }
}

export { describeSet }

// ── what one turn of the test chat used ──────────────────────────────────────

// turn: {rules: {nodeId: reason}, tools: [tool names], before: [rule ids of the turn before]}.
// Returns {used, fresh}: the boxes that took part (rules and conditions Parlant chose, the
// tools it called, the knowledge / example replies of chosen rules), and those of them that
// are new this turn (rules not chosen the turn before, every tool call, and their attachments).
export function turnBoxes(nodes, edges, turn) {
  const prev = new Set(turn.before || [])
  const used = new Set(Object.keys(turn.rules || {}))
  const fresh = new Set([...used].filter((id) => !prev.has(id)))
  const called = new Set(turn.tools || [])
  for (const n of nodes) if (n.type === 'tool' && called.has(n.data.name)) { used.add(n.id); fresh.add(n.id) }
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]))
  for (const e of edges) {
    for (const [r, x] of [[e.source, e.target], [e.target, e.source]]) {
      if (used.has(r) && RULES.includes(byId[r]?.type) && ['knowledge', 'canned', 'reply'].includes(byId[x]?.type)) {
        used.add(x)
        if (fresh.has(r)) fresh.add(x)
      }
    }
  }
  return { used, fresh }
}

// A turn split into the rounds the engine went through (see timing._stages).
// focus: the step shown, or null for the whole turn. Returns {used, fresh, step}: with a focus,
// the boxes of every step up to it are used and the focused step's are fresh; `step` maps each
// box to the step it first took part in.
export function stageBoxes(nodes, edges, turn, focus) {
  const per = turn.stages.map((s) => turnBoxes(nodes, edges, { rules: s.rules, tools: s.tools }).used)
  const step = new Map()
  per.forEach((ids, i) => { for (const id of ids) if (!step.has(id)) step.set(id, i) })
  if (focus == null) return { ...turnBoxes(nodes, edges, turn), step }
  const fresh = per[focus]
  for (const id of fresh) step.set(id, focus)  // a tool called again shows this step's number
  return { used: new Set(per.slice(0, focus + 1).flatMap((ids) => [...ids])), fresh, step }
}

// Tools whose responses change a value this condition checks.
export function setters(node, nodes) {
  if (node.type !== 'observation' || node.data.mode !== 'expression') return []
  const r = reads(node)
  return nodes.filter((t) => t.id !== node.id && (t.type === 'tool' || RULES.includes(t.type)) && [...writes(t)].some((v) => r.has(v)))
    .map((t) => t.data.name || t.data.title || t.id)
}

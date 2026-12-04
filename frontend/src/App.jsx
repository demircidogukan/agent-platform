import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Background, ControlButton, Controls, MarkerType, MiniMap, ReactFlow, ReactFlowProvider,
  addEdge, useEdgesState, useNodesState, useReactFlow,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import './App.css'
import { api } from './api.js'
import { EDGE_KINDS, HUB, NODE_DEFS, autoEdges, edgeMeaning, edgeTypes, nodeTypes, scopeOf, setters, stageBoxes, turnBoxes } from './nodeTypes.jsx'
import NodeEditor, { AgentEditor } from './Editors.jsx'
import Chat, { StageBar } from './Chat.jsx'
import KnowledgeModal from './KnowledgeModal.jsx'
import ModelsModal from './ModelsModal.jsx'
import Tests from './Tests.jsx'
import ApiDocs from './ApiDocs.jsx'
import Requests from './Requests.jsx'
import { layoutFlow } from './layout.js'
import { compileConds, compileSet, fieldCatalog } from './logic.js'

// Strip view-only fields and turn the simple condition/state rows into the Jinja the backend runs.
function toSaved(nodes, variables) {
  const varKind = Object.fromEntries(variables.map((v) => [v.name, v.type]))
  return nodes.map(({ id, type, position, data }) => {
    const { _error, _kb, _scope, _turn, _setBy, ...d } = data
    if (type === 'tool') {
      const fields = fieldCatalog(variables, d.parameters)
      d.cases = (d.cases || []).map((c) => {
        const simple = c.mode === 'simple' || (!c.mode && !c.when)
        return {
          ...c,
          when: simple ? compileConds(c.conditions, c.match, fields) : c.when,
          set_state: (c.set_state || []).map((u) => ({ ...u, value: compileSet(u, varKind[u.variable]) })),
        }
      })
    }
    if ((type === 'policy' || type === 'observation') && d.set_state?.length) {
      d.set_state = d.set_state.map((u) => ({ ...u, value: compileSet(u, varKind[u.variable]) }))
    }
    if (type === 'observation' && d.mode === 'expression' && d.conditions?.length) {
      d.expression = compileConds(d.conditions, d.match, fieldCatalog(variables, []))
    }
    return { id, type, position, data: d }
  })
}

function NewProjectModal({ templates, teams, onCreate, onClose }) {
  const [name, setName] = useState('')
  const [team, setTeam] = useState(teams[0] || 'General')
  const [template, setTemplate] = useState('')
  const [busy, setBusy] = useState(false)
  return <div className="modal-bg" onClick={onClose}>
    <div className="modal small" onClick={(e) => e.stopPropagation()}>
      <div className="modal-h"><b>New project</b><button className="x big" onClick={onClose}>×</button></div>
      <div className="modal-b col">
        <label className="field"><span>Project name</span><input autoFocus value={name} onChange={(e) => setName(e.target.value)} /></label>
        <label className="field"><span>Team</span><input list="teams" value={team} onChange={(e) => setTeam(e.target.value)} />
          <datalist id="teams">{teams.map((t) => <option key={t} value={t} />)}</datalist></label>
        <label className="field"><span>Start from</span>
          <select value={template} onChange={(e) => setTemplate(e.target.value)}>
            <option value="">Empty canvas</option>
            {templates.map((t) => <option key={t.id} value={t.id}>Template: {t.name}</option>)}
          </select>
          {template && <small>{templates.find((t) => t.id === template)?.description}</small>}</label>
        <button className="primary" disabled={busy || !name.trim()} onClick={async () => { setBusy(true); await onCreate({ name, team, template: template || null }); setBusy(false) }}>
          {busy ? 'Creating…' : 'Create'}</button>
      </div>
    </div>
  </div>
}

function Studio() {
  const [projects, setProjects] = useState([])
  const [templates, setTemplates] = useState([])
  const [project, setProject] = useState(null)
  const [agent, setAgentRaw] = useState({})
  const [nodes, setNodes, onNodesChange] = useNodesState([])
  const [edges, setEdges, onEdgesChange] = useEdgesState([])
  const [variables, setVariablesRaw] = useState([])
  const [kbs, setKbs] = useState([])
  const [selected, setSelected] = useState(null)   // node id, or 'agent'
  const [hoverEdge, setHoverEdge] = useState(null)
  const [hubSize, setHubSize] = useState(null)
  const [fitPending, setFitPending] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [errors, setErrors] = useState([])
  const [status, setStatus] = useState({ status: 'stopped' })
  const [modal, setModal] = useState(null)
  const [toast, setToast] = useState('')
  const [chatOpen, setChatOpen] = useState(true)
  const [view, setView] = useState('flow')        // flow | tests | api | requests
  const [showConv, setShowConv] = useState(null)  // conversation to open on the Requests page
  // Exact-state condition values in the open test conversation (null: no conversation),
  // and the boxes that have been on at some point in it ("✓ Done" once they turn off).
  const [turn, setTurn] = useState(null)   // the test-chat reply shown on the canvas: {trace, rules, tools, stages}
  const [stageSel, setStageSel] = useState(null)  // {trace, i}: one step of that reply shown alone
  const flow = useReactFlow()
  const clearShowConv = useCallback(() => setShowConv(null), [])
  const leaveTimer = useRef(null)
  const loaded = useRef({ edges: null, count: 0 })
  const importInput = useRef(null)

  const reloadProjects = () => api.projects().then(setProjects)
  const reloadKbs = useCallback(async () => { if (project) setKbs(await api.kbs(project.id)) }, [project])
  useEffect(() => { reloadProjects(); api.templates().then(setTemplates) }, [])
  useEffect(() => { reloadKbs() }, [reloadKbs])

  async function open(id, force = false) {
    if (!force && dirty && !confirm('You have unsaved changes. Switch anyway?')) return
    const p = await api.project(id)
    loaded.current = { edges: p.edges, count: p.nodes.length }
    setProject(p); setAgentRaw(p.agent || {}); setNodes(p.nodes); setEdges(p.edges); setVariablesRaw(p.variables || [])
    setSelected(null); setDirty(false); setErrors([])
    setStatus(await api.status(id))
    setTimeout(() => flow.fitView({ padding: 0.15 }), 50)
  }

  const refreshStatus = useCallback(async () => { if (project) setStatus(await api.status(project.id)) }, [project])

  const setVariables = (v) => { setVariablesRaw(v); setDirty(true) }
  const setAgent = (patch) => { setAgentRaw((a) => ({ ...a, ...patch })); setDirty(true) }
  const markDirty = useCallback(() => setDirty(true), [])
  // Any change to connections, or a box added/removed, means unsaved work.
  useEffect(() => { if (loaded.current.edges && edges !== loaded.current.edges) setDirty(true) }, [edges])
  useEffect(() => { if (loaded.current.edges && nodes.length !== loaded.current.count) { loaded.current.count = nodes.length; setDirty(true) } }, [nodes.length])

  function applyErrors(errs) {
    setErrors(errs)
    const byNode = {}
    errs.forEach((e) => { if (e.node_id && !byNode[e.node_id]) byNode[e.node_id] = e.message })
    setNodes((ns) => ns.map((n) => ({ ...n, data: { ...n.data, _error: byNode[n.id] } })))
  }

  // The project as it is on the canvas now, in the saved JSON format.
  function currentProject() {
    const named = variables.filter((v) => v.name)
    return { ...project, agent, variables, nodes: toSaved(nodes, named), edges: edges.map(({ id, source, target }) => ({ id, source, target })) }
  }

  // Download includes unsaved edits. API keys are not part of the project JSON.
  function exportProject() {
    const url = URL.createObjectURL(new Blob([JSON.stringify(currentProject(), null, 2)], { type: 'application/json' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `${project.id}.json`
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  // Importing always creates a new project, then opens it.
  async function importProject(e) {
    const file = e.target.files[0]
    e.target.value = ''   // so the same file can be picked again
    if (!file) return
    if (dirty && !confirm('You have unsaved changes. Import and switch anyway?')) return
    try {
      let data
      try { data = JSON.parse((await file.text()).replace(/^﻿/, '')) } catch { throw new Error('The file is not valid JSON.') }
      if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Not a project file.')
      const r = await api.importProject(data)
      await reloadProjects()
      await open(r.id, true)
      applyErrors(r.errors)
      setToast(`Imported “${r.name}”.`)
    } catch (err) {
      alert(`Import failed: ${err.message}`)
    }
  }

  async function save() {
    const r = await api.saveProject(project.id, currentProject())
    loaded.current = { edges, count: nodes.length }
    setProject(r.project); setDirty(false); applyErrors(r.errors); reloadProjects()
    return r.errors
  }

  // Starting a test chat uses the saved flow: save unsaved edits first.
  async function beforeChat() {
    if (!dirty) return
    const errs = await save()
    if (errs.length) throw new Error('The flow has problems — see the red boxes.')
  }

  async function createProject(body) {
    const p = await api.createProject(body)
    setModal(null); await reloadProjects(); setDirty(false); await open(p.id)
  }

  const onConnect = useCallback((c) => {
    setEdges((es) => addEdge({ ...c, id: `e-${c.source}-${c.target}-${Date.now()}` }, es)); markDirty()
  }, [setEdges, markDirty])

  const typeOf = useCallback((id) => nodes.find((n) => n.id === id)?.type, [nodes])
  const isValidConnection = useCallback((c) => c.source !== c.target && !!edgeMeaning(typeOf(c.source), typeOf(c.target)), [typeOf])

  const onDrop = useCallback((e) => {
    e.preventDefault()
    const type = e.dataTransfer.getData('application/reactflow')
    if (!type || !NODE_DEFS[type]) return
    const position = flow.screenToFlowPosition({ x: e.clientX - 115, y: e.clientY - 20 })
    const id = `${type}_${Math.random().toString(36).slice(2, 8)}`
    setNodes((ns) => [...ns, { id, type, position, data: NODE_DEFS[type].data() }])
    setSelected(id); markDirty()
  }, [flow, setNodes, markDirty])

  const updateNode = useCallback((id, patch) => {
    setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, ...patch } } : n))); markDirty()
  }, [setNodes, markDirty])

  // Tidy the canvas top to bottom, then animate the view to fit.
  function autoLayout() {
    const measured = Object.fromEntries(flow.getNodes().map((n) => [n.id, n.measured || {}]))
    const pos = layoutFlow(nodes, edges, measured)
    setNodes((ns) => ns.map((n) => (pos[n.id] ? { ...n, position: pos[n.id] } : n)))
    setAgentRaw((a) => ({ ...a, position: pos[HUB] }))
    markDirty()
    setFitPending(true)
  }

  // Fit only after React Flow has applied the new positions.
  useEffect(() => {
    if (!fitPending) return
    setFitPending(false)
    requestAnimationFrame(() => requestAnimationFrame(() => flow.fitView({ padding: 0.1, duration: 500 })))
  }, [fitPending, nodes, flow])


  const edgeEnter = useCallback((id) => { clearTimeout(leaveTimer.current); setHoverEdge(id) }, [])
  const edgeLeave = useCallback(() => { leaveTimer.current = setTimeout(() => setHoverEdge(null), 250) }, [])

  const kbMap = useMemo(() => Object.fromEntries(kbs.map((k) => [k.id, k])), [kbs])
  // The agent sits above the flow; its position is saved with the agent settings.
  const hubPos = useMemo(() => {
    if (agent.position) return agent.position
    if (!nodes.length) return { x: 0, y: -160 }
    const xs = nodes.map((n) => n.position.x), ys = nodes.map((n) => n.position.y)
    return { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: Math.min(...ys) - 180 }
  }, [agent.position, nodes])
  // Boxes the shown turn used, and which of them are new this turn; null when no turn is shown.
  // A reply the engine worked on in several rounds (rules → tool → rules → tool → reply) can be
  // stepped through: the chosen step glows, earlier ones stay lit, later ones are off.
  const stages = turn?.stages?.length > 1 ? turn.stages : null
  const focus = stages && stageSel?.trace === turn.trace && stageSel.i < stages.length ? stageSel.i : null
  const shownTurn = useMemo(() => (!turn ? null : stages ? stageBoxes(nodes, edges, turn, focus) : turnBoxes(nodes, edges, turn)),
    [nodes, edges, turn, stages, focus])
  const stageWhy = (id) => stages?.find((s) => s.rules[id] != null)?.rules[id]
  const titleOf = useCallback((id) => {
    const n = nodes.find((x) => x.id === id)
    return n ? (n.data.title || n.data.name || NODE_DEFS[n.type]?.label || id) : id
  }, [nodes])
  const viewNodes = useMemo(() => [
    { id: HUB, type: HUB, position: hubPos, deletable: false, connectable: false, selected: selected === 'agent', ...(hubSize ? { measured: hubSize } : {}), data: { name: agent.name } },
    ...nodes.map((n) => ({
      ...n, data: {
        ...n.data, _scope: scopeOf(n, nodes, edges), ...(n.type === 'knowledge' ? { _kb: kbMap[n.data.kb_id] } : {}),
        _setBy: setters(n, nodes),
        _turn: shownTurn ? {
          used: shownTurn.used.has(n.id), fresh: shownTurn.fresh.has(n.id), why: turn.rules?.[n.id] ?? stageWhy(n.id),
          step: shownTurn.step?.get(n.id), focus: focus != null,
        } : null,
      },
    })),
  ], [nodes, edges, kbMap, hubPos, agent.name, selected, hubSize, shownTurn, turn, focus])  // eslint-disable-line react-hooks/exhaustive-deps
  // React Flow hands over a change collection; the agent box isn't in `nodes`, so read its own changes here.
  const onNodesChangeView = useCallback((changes) => {
    for (const c of changes.getForElement?.(HUB) || []) {
      if (c.type === 'position' && c.position) setAgentRaw((a) => ({ ...a, position: c.position }))
      else if (c.type === 'dimensions' && c.dimensions) setHubSize(c.dimensions)
    }
    onNodesChange(changes)
  }, [onNodesChange])
  // While a turn is shown, a link lights up when both its ends took part in it (and flows
  // when it leads to something new this turn); the rest fade.
  const lit = useCallback((e) => {
    if (!shownTurn) return undefined
    const { used, fresh } = shownTurn
    if (!((e.source === HUB || used.has(e.source)) && used.has(e.target))) return 'off'
    return fresh.has(e.target) ? 'new' : 'on'
  }, [shownTurn])
  const viewEdges = useMemo(() => edges.map((e) => {
    const kind = edgeMeaning(typeOf(e.source), typeOf(e.target))
    return {
      ...e, type: 'labeled', markerEnd: { type: MarkerType.ArrowClosed, color: EDGE_KINDS[kind]?.color },
      data: { kind, hover: hoverEdge === e.id, onHover: () => edgeEnter(e.id), onLeave: edgeLeave, turn: lit(e) },
    }
    // Tool → condition links would crowd the canvas: draw them only for the selected box.
  }).concat(autoEdges(nodes, edges).filter((a) => !a.data.onDemand || a.source === selected || a.target === selected)
    .map((a) => ({ ...a, data: { ...a.data, turn: lit(a) } }))),
  [nodes, edges, typeOf, hoverEdge, edgeEnter, edgeLeave, selected, lit])

  const selectedNode = nodes.find((n) => n.id === selected)
  const teams = [...new Set(projects.map((p) => p.team))]
  const named = variables.filter((v) => v.name)
  const defaults = useMemo(() => Object.fromEntries(variables.filter((v) => v.name).map((v) => [v.name, parseDefault(v)])), [variables])
  const globalErrors = errors.filter((e) => !e.node_id)

  useEffect(() => { if (toast) { const t = setTimeout(() => setToast(''), 3500); return () => clearTimeout(t) } }, [toast])

  return <div className="app">
    <header>
      <div className="h-left">
        <b className="logo"><span className="logo-mark">A</span><span className="logo-text">Agent Studio</span></b>
        <select value={project?.id || ''} onChange={(e) => e.target.value && open(e.target.value)}>
          <option value="">Choose a project…</option>
          {teams.map((t) => <optgroup key={t} label={t}>
            {projects.filter((p) => p.team === t).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </optgroup>)}
        </select>
        {project && <button className="icon-btn" onClick={() => setModal('new')} title="New project" aria-label="New project">+</button>}
        <button className="io-btn" onClick={() => importInput.current.click()} title="Create a new project from a JSON file" aria-label="Import">⬆<span className="io-label"> Import</span></button>
        {project && <button className="io-btn" onClick={exportProject} title="Download this project as JSON (without API keys and knowledge base records)" aria-label="Export">⬇<span className="io-label"> Export</span></button>}
        <input ref={importInput} type="file" accept=".json,application/json" onChange={importProject} hidden />
      </div>
      {project ? <nav className="views">{[
        { k: 'flow', ico: '🧩', label: 'Flow' },
        { k: 'tests', ico: '🧪', label: 'Tests' },
        { k: 'api', ico: '🔌', label: 'API' },
        { k: 'requests', ico: '📜', label: 'Requests' },
        { k: 'kb', ico: '📚', label: 'Knowledge', badge: kbs.length || null, onClick: () => setModal('kb'),
          title: kbs.length ? kbs.map((b) => `${b.name} · ${b.count} records`).join('\n') : 'Import Q&A files the agent can search' },
        { k: 'models', ico: '⚙', label: 'Models', onClick: () => setModal('models'), title: 'Which model writes replies, matches rules and embeds text' },
      ].map(({ k, ico, label, badge, onClick, title }) => {
        const on = onClick ? modal === k : view === k
        return <button key={k} className={on ? 'on' : ''} onClick={onClick || (() => setView(k))} title={title || label} aria-label={label}>
          <span className="v-ico">{ico}{badge != null && <i className="v-badge">{badge}</i>}</span>
          <span className="v-label">{label}</span>
        </button>
      })}</nav> : <span />}
      <div className="h-right">{project && <>
        <span className={`status ${status.status}`} title={status.status === 'stopped' ? 'The agent is built when you start a test chat' : undefined}>
          <span className="status-text">{{ stopped: '○ Built when you chat', starting: `◌ Preparing… ${status.seconds || 0}s`, running: '● Agent ready', error: '⚠ Error' }[status.status]}</span>
          {status.status === 'running' && <button className="status-stop" title="Stop the agent (it also stops by itself after 15 minutes without chat)" aria-label="Stop agent"
            onClick={async () => { await api.stop(project.id); setStatus({ status: 'stopped' }) }}>■</button>}
        </span>
        <button className={dirty ? 'primary' : 'saved'} onClick={save} disabled={!dirty}>{dirty ? 'Save' : '✓ Saved'}</button>
        {view === 'flow' && <button className={`chat-toggle ${chatOpen ? 'on' : ''}`} onClick={() => setChatOpen((o) => !o)}
          title={chatOpen ? 'Hide the test chat' : 'Show the test chat'}>💬 Test chat</button>}
      </>}</div>
    </header>

    {globalErrors.length > 0 && <div className="banner">{globalErrors.map((e, i) => <div key={i}>⚠ {e.message}</div>)}</div>}
    {toast && <div className="toast">{toast}</div>}

    {!project ? <div className="welcome">
      <h2>No-code agent flows for every team</h2>
      <p>Pick a project or create a new one. Drag boxes from the left, connect them, and try the agent in the chat on the right.</p>
      <button className="primary" onClick={() => setModal('new')}>+ New project</button>
    </div> : <>
    {view === 'tests' && <Tests key={project.id} projectId={project.id} dirty={dirty} onSave={save}
      onShowConversation={(cid) => { setShowConv({ cid }); setView('requests') }} />}
    {view === 'api' && <ApiDocs key={project.id} projectId={project.id} dirty={dirty} onShowRequests={() => setView('requests')} />}
    {view === 'requests' && <Requests key={project.id} projectId={project.id} openConversation={showConv} onOpened={clearShowConv} />}
    <main style={view === 'flow' ? undefined : { display: 'none' }}>
      <aside className="left">
        <div className="sub">Building blocks <small>drag onto the canvas</small></div>
        {Object.entries(NODE_DEFS).map(([type, def]) => <div key={type} className="palette" draggable style={{ '--c': def.color }} title={def.help}
          onDragStart={(e) => { e.dataTransfer.setData('application/reactflow', type); e.dataTransfer.effectAllowed = 'move' }}>
          <span className="pal-ico">{def.icon}</span><div className="grow"><b>{def.label}</b><small>{def.hint}</small></div><i className="pal-grip">⋮⋮</i>
        </div>)}

      </aside>

      <section className="canvas" onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move' }} onDrop={onDrop}>
        <ReactFlow
          nodes={viewNodes} edges={viewEdges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
          onNodesChange={onNodesChangeView} onEdgesChange={onEdgesChange} onNodeDragStop={markDirty}
          onConnect={onConnect} isValidConnection={isValidConnection} connectionMode="loose"
          onNodeClick={(_, n) => setSelected(n.id === HUB ? 'agent' : n.id)} onPaneClick={() => setSelected(null)}
          onEdgeMouseEnter={(_, e) => edgeEnter(e.id)} onEdgeMouseLeave={edgeLeave}
          deleteKeyCode={["Delete", "Backspace"]} forceColorMode="light" fitView minZoom={0.1}
        >
          <Background gap={18} />
          <MiniMap pannable zoomable nodeColor={(n) => NODE_DEFS[n.type]?.color || '#dc0005'} maskColor="rgba(244, 244, 249, .7)" />
          <Controls>
            <ControlButton onClick={autoLayout} title="Auto-arrange the flow top to bottom" aria-label="Auto-arrange">
              <svg viewBox="0 0 24 24" style={{ fill: "none", maxWidth: 14, maxHeight: 14 }} stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="9" y="2" width="6" height="5" rx="1" /><rect x="2" y="17" width="6" height="5" rx="1" /><rect x="16" y="17" width="6" height="5" rx="1" />
                <path d="M12 7v5M5 17v-3h14v3" />
              </svg>
            </ControlButton>
          </Controls>
        </ReactFlow>
        {focus != null && <StageBar stage={stages[focus]} titleOf={titleOf} onAll={() => setStageSel(null)} />}
        {nodes.length === 0 && <div className="canvas-empty">Drag a <b>Rule</b> from the left to start.</div>}
        {selected === 'agent' && <AgentEditor agent={agent} onChange={setAgent} onClose={() => setSelected(null)} variables={named} />}
        {selectedNode && <NodeEditor node={selectedNode} onChange={updateNode}
          onClose={() => setSelected(null)} variables={named} kbs={kbs} onOpenKbs={() => setModal('kb')} />}
      </section>

      <aside className={`right ${chatOpen ? '' : 'closed'}`}>
        <Chat projectId={project.id} version={`${project.id}:${project.updated_at}`} beforeStart={beforeChat} onAgentStatus={refreshStatus}
          defaults={defaults} variables={variables} setVariables={setVariables} onCollapse={() => setChatOpen(false)}
          onTurn={setTurn} stageSel={stageSel} onStage={setStageSel} titleOf={titleOf} />
      </aside>
    </main></>}

    {modal === 'new' && <NewProjectModal templates={templates} teams={teams.length ? teams : ['General']} onCreate={createProject} onClose={() => setModal(null)} />}
    {modal === 'models' && project && <ModelsModal projectId={project.id} onClose={() => setModal(null)}
      onSaved={() => setToast('Models saved. New conversations use them.')} />}
    {modal === 'kb' && project && <KnowledgeModal projectId={project.id} kbs={kbs} reload={reloadKbs} onClose={() => setModal(null)} />}
  </div>
}

function parseDefault(v) {
  const raw = v.default ?? ''
  if (v.type === 'integer') return parseInt(raw || '0', 10)
  if (v.type === 'number') return parseFloat(raw || '0')
  if (v.type === 'boolean') return ['true', '1', 'yes'].includes(String(raw).toLowerCase())
  if (v.type === 'json') { try { return JSON.parse(raw) } catch { return raw } }
  return raw
}

export default function App() {
  return <ReactFlowProvider><Studio /></ReactFlowProvider>
}

import dagre from '@dagrejs/dagre'
import { HUB, autoEdges } from './nodeTypes.jsx'

// Top-to-bottom layout in cause-and-effect order:
// agent → rule → tool → (tool sets a value) → condition → the rule it switches on → its tools …
// `measured` is { id: {width, height} } from React Flow; returns { id: {x, y} } (top-left corners).
export function layoutFlow(nodes, edges, measured) {
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: 'TB', nodesep: 50, ranksep: 90, marginx: 20, marginy: 20 })
  g.setDefaultEdgeLabel(() => ({}))

  const ids = [HUB, ...nodes.map((n) => n.id)]
  for (const id of ids) {
    const m = measured[id] || {}
    g.setNode(id, { width: m.width || 240, height: m.height || 120 })
  }

  const type = Object.fromEntries(nodes.map((n) => [n.id, n.type]))
  const rank = { observation: 0, policy: 1, tool: 2, knowledge: 2, canned: 2, reply: 2, term: 2 }
  for (const e of edges) {
    if (!type[e.source] || !type[e.target]) continue
    // Connections can be drawn either way; lay them out in meaning order (condition above rule above tool).
    let [a, b] = [e.source, e.target]
    if (rank[type[a]] > rank[type[b]]) [a, b] = [b, a]
    g.setEdge(a, b)
  }
  // Automatic links: agent → always-on rules etc., and tool → condition ("sets kyc"),
  // which puts a condition below the tools that make it true.
  const auto = autoEdges(nodes, edges)
  for (const e of auto) g.setEdge(e.source, e.target)
  // A condition nothing sets hangs from the agent.
  const set = new Set(auto.filter((e) => e.source !== HUB).map((e) => e.target))
  for (const n of nodes) if (n.type === 'observation' && !set.has(n.id)) g.setEdge(HUB, n.id)

  dagre.layout(g)
  const out = {}
  for (const id of ids) {
    const p = g.node(id)
    out[id] = { x: p.x - p.width / 2, y: p.y - p.height / 2 }
  }
  return out
}

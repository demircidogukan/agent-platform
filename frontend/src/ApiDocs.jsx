import { useEffect, useState } from 'react'
import { api } from './api.js'

const j = (o) => JSON.stringify(o, null, 2)
// A JSON value written as a Python literal.
const py = (o) => JSON.stringify(o, null, 4).replace(/: (true|false|null)([,\n])/g, (_, v, e) => `: ${{ true: 'True', false: 'False', null: 'None' }[v]}${e}`)

function Code({ title, text }) {
  const [copied, setCopied] = useState(false)
  return <div className="code">
    <div className="code-h"><span>{title}</span>
      <button className="link" onClick={() => { navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1200) }}>{copied ? '✓ copied' : 'Copy'}</button></div>
    <pre>{text}</pre>
  </div>
}

// How to call this flow from another system, with a small console to try it.
export default function ApiDocs({ projectId, dirty, onShowRequests }) {
  const [info, setInfo] = useState(null)
  const [lang, setLang] = useState('curl')
  useEffect(() => { api.apiInfo(projectId).then(setInfo) }, [projectId])
  if (!info) return <div className="page"><div className="muted">Loading…</div></div>

  const url = info.base_url + info.path
  const histUrl = info.base_url + info.history_path
  const startBody = { message: 'Merhaba', trace_id: 'crm-call-48213', state: info.state }
  const greetBody = { trace_id: 'crm-call-48213', state: info.state }
  const nextBody = { conversation_id: 'conv_4f2a9c1b7e00', message: 'Babamın adı Ahmet', trace_id: 'crm-call-48213' }
  const response = {
    conversation_id: 'conv_4f2a9c1b7e00', trace_id: 'crm-call-48213', request_id: 'req_9c1d…',
    messages: ['Teşekkürler, doğum yılınızı da alabilir miyim?'], reply: 'Teşekkürler, doğum yılınızı da alabilir miyim?',
    tool_calls: [{ tool: 'check_father_name', arguments: { answer: 'Ahmet' }, result: { result: 'correct' } }],
    state: { ...info.state }, state_changes: [{ key: 'father_status', from: 'pending', to: 'passed' }], duration_ms: 4210,
  }
  const samples = {
    curl: `curl -X POST "${url}" \\\n  -H "Content-Type: application/json" \\\n  -d '${JSON.stringify(startBody)}'`,
    powershell: `$body = @'\n${j(startBody)}\n'@\nInvoke-RestMethod -Method Post -Uri "${url}" -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))`,
    python: `import httpx\n\nURL = "${url}"\n\n# 1) start: the response carries the conversation_id\nr = httpx.post(URL, json=${py(startBody)}, timeout=200).json()\nprint(r["reply"])\n\n# 2) continue the same conversation\nr = httpx.post(URL, json={"conversation_id": r["conversation_id"], "message": "Babamın adı Ahmet",\n                          "trace_id": "crm-call-48213"}, timeout=200).json()\nprint(r["reply"], r["state"])`,
    javascript: `const URL = "${url}"\n\nlet r = await fetch(URL, {\n  method: "POST",\n  headers: { "Content-Type": "application/json" },\n  body: JSON.stringify(${JSON.stringify(startBody)}),\n}).then((x) => x.json())\nconsole.log(r.reply)\n\nr = await fetch(URL, {\n  method: "POST",\n  headers: { "Content-Type": "application/json" },\n  body: JSON.stringify({ conversation_id: r.conversation_id, message: "Babamın adı Ahmet", trace_id: "crm-call-48213" }),\n}).then((x) => x.json())`,
  }

  return <div className="page docs">
    <div className="docs-col">
      <h2>Call this flow over HTTP</h2>
      <p className="muted">One endpoint does everything: start a conversation, send the customer's message, get the agent's answer.
        The request waits until the agent has finished (tools, state changes and the reply), so it can take a few seconds:
        use a client timeout of ~3 minutes. Every call shows up in <button className="link" onClick={onShowRequests}>Requests</button>.</p>
      {dirty && <div className="warn-box">You have unsaved changes on the canvas. The API always runs the <b>saved</b> flow.</div>}

      <div className="endpoint"><span className="verb post">POST</span><code>{url}</code></div>

      <h3>Request body</h3>
      <table className="params">
        <tbody>
          <tr><td><code>conversation_id</code></td><td>string, optional</td><td>Leave it out to <b>start</b> a new conversation. Send the id from the previous response to <b>continue</b> it.</td></tr>
          <tr><td><code>message</code></td><td>string</td><td>What the customer says. Required when continuing. When starting without a message, the agent sends its greeting (the first message) and that's the reply.</td></tr>
          <tr><td><code>trace_id</code></td><td>string, optional</td><td>Your own id (call id, CRM id…) to find the request later on the Requests page. Also accepted as the <code>X-Trace-Id</code> header. Generated if missing.</td></tr>
          <tr><td><code>stream</code></td><td>boolean, optional</td><td><code>true</code> returns Server-Sent Events instead of one JSON body (see Streaming below).</td></tr>
          <tr><td><code>state</code></td><td>object, optional</td><td>Starting values of state variables, only when starting. Unset variables keep their defaults. Unknown names are rejected (400).</td></tr>
        </tbody>
      </table>

      <h3>State variables of this flow</h3>
      <table className="params">
        <tbody>
          {info.variables.map((v) => <tr key={v.name}><td><code>{v.name}</code></td><td>{v.type}</td><td>{v.description || ''} <span className="muted">default: {String(v.default ?? '') || '—'}</span></td></tr>)}
          {!info.variables.length && <tr><td colSpan={3} className="muted">This flow has no state variables.</td></tr>}
        </tbody>
      </table>

      <h3>Examples</h3>
      <Code title="Start a conversation with a customer message" text={j(startBody)} />
      <Code title="…or start and let the agent speak first (outbound call)" text={j(greetBody)} />
      <Code title="Continue the conversation" text={j(nextBody)} />
      <Code title="Response (200)" text={j(response)} />

      <div className="tabs-mini">{Object.keys(samples).map((k) => <button key={k} className={lang === k ? 'on' : ''} onClick={() => setLang(k)}>{k}</button>)}</div>
      <Code title={lang} text={samples[lang]} />

      <h3>Streaming</h3>
      <p className="muted small">With <code>"stream": true</code> each tool's “Message while it runs” arrives while the turn is still going.
        Events: <code>start</code> (ids), then <code>message</code> (<code>type</code> is <code>wait</code> or <code>reply</code>) and <code>tool</code> as
        they happen, and finally <code>done</code> (the normal response body) or <code>error</code> (<code>status</code>, <code>detail</code>).
        Messages arrive whole, not word by word.</p>
      <Code title="curl" text={`curl -N -X POST ${url} -H "Content-Type: application/json" -d '${JSON.stringify({ ...startBody, stream: true })}'`} />

      <h3>Errors</h3>
      <table className="params"><tbody>
        <tr><td><code>400</code></td><td colSpan={2}>Bad body: unknown state variable, <code>state</code> sent while continuing, missing message.</td></tr>
        <tr><td><code>404</code></td><td colSpan={2}>Unknown project or conversation id.</td></tr>
        <tr><td><code>409</code></td><td colSpan={2}>The conversation can't continue: the agent was rebuilt after a change to the flow or models, or stopped after 15 minutes idle. Start a new one.</td></tr>
        <tr><td><code>422</code></td><td colSpan={2}>The saved flow has problems (red boxes on the canvas).</td></tr>
        <tr><td><code>504</code></td><td colSpan={2}>The agent didn't answer within 3 minutes.</td></tr>
      </tbody></table>
      <p className="muted small">Error bodies look like <code>{'{"detail": "…"}'}</code>.</p>

      <h3>Conversation history</h3>
      <div className="endpoint"><span className="verb get">GET</span><code>{histUrl}</code></div>
      <p className="muted small">Every turn of the conversation with its trace id, message, reply and state.</p>

      <ToolApis projectId={projectId} />
    </div>
    <TryIt projectId={projectId} startState={info.state} />
  </div>
}

// The API contract the mock tools imply, for whoever builds the real services.
function ToolApis({ projectId }) {
  const [tools, setTools] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => { api.toolApi(projectId).then((r) => setTools(r.tools)).catch((e) => setError(e.message)) }, [projectId])
  const href = (format) => `/api/projects/${projectId}/tool-api?format=${format}`
  return <>
    <h2 className="tool-api-h">APIs your tools need</h2>
    <p className="muted">Every tool box is a mock today. This is the contract its real API must meet, built from the saved flow:
      inputs become the request, each mock case becomes a response example, and the response schema is inferred from them.
      Review types and enums before handing it over.</p>
    <div className="row">
      <a className="button" href={href('yaml')} download>⬇ OpenAPI (YAML)</a>
      <a className="button" href={href('json')} download>⬇ OpenAPI (JSON)</a>
      <a className="button" href={href('md')} download>⬇ Markdown for the backend team</a>
    </div>
    {error && <div className="error-box">{error}</div>}
    {!tools && !error && <div className="muted">Loading…</div>}
    {tools && !tools.length && <div className="muted">This flow has no tools.</div>}
    {tools?.map((t) => <details key={t.name} className="tool-api">
      <summary>
        <span className="verb post">POST</span> <code>/tools/{t.name}</code>
        <span className="muted small"> · {t.parameters.length} input{t.parameters.length === 1 ? '' : 's'} · {t.cases.length} case{t.cases.length === 1 ? '' : 's'}</span>
      </summary>
      <p className="small">{t.description}</p>
      <table className="params"><tbody>
        {t.parameters.map((p) => <tr key={p.name}><td><code>{p.name}</code></td><td>{p.type || 'string'}{p.required === false ? ', optional' : ''}</td><td>{p.description || ''}</td></tr>)}
        {!t.parameters.length && <tr><td colSpan={3} className="muted">No inputs.</td></tr>}
      </tbody></table>
      {(t.state_reads.length > 0 || t.state_writes.length > 0) && <p className="small">
        <b>Mock logic uses state</b>: reads {t.state_reads.map((s) => s.name).join(', ') || '—'}; changes {t.state_writes.map((s) => s.name).join(', ') || '—'}.
        <span className="muted"> The real API needs this context as input, or owns this logic itself.</span></p>}
      <Code title="Response schema (inferred)" text={j(t.response_schema)} />
      {t.cases.map((c, i) => <Code key={i} title={`${i + 1}. ${c.label} — when ${c.when || 'always'}`} text={j(c.example_response)} />)}
    </details>)}
  </>
}

function TryIt({ projectId, startState }) {
  const [body, setBody] = useState(() => j({ message: 'Merhaba', trace_id: 'try-' + Math.random().toString(36).slice(2, 8), state: startState }))
  const [res, setRes] = useState(null)
  const [busy, setBusy] = useState(false)
  async function send() {
    setBusy(true); setRes(null)
    const t0 = Date.now()
    try {
      const out = await api.publicChat(projectId, JSON.parse(body))
      setRes({ ok: true, out, t: Date.now() - t0 })
      // Ready for the next message in the same conversation.
      const b = JSON.parse(body)
      setBody(j({ conversation_id: out.conversation_id, message: '', trace_id: b.trace_id }))
    } catch (e) { setRes({ ok: false, out: e.message, t: Date.now() - t0 }) } finally { setBusy(false) }
  }
  return <div className="try">
    <h3>Try it</h3>
    <p className="muted small">Sends the body below to the endpoint. After a reply, the body switches to continuing the same conversation: type the next message.</p>
    <textarea className="mono" rows={12} value={body} onChange={(e) => setBody(e.target.value)} />
    <div className="row"><button className="primary" disabled={busy} onClick={send}>{busy ? 'Waiting for the agent…' : 'Send'}</button>
      <button onClick={() => setBody(j({ message: 'Merhaba', trace_id: 'try-' + Math.random().toString(36).slice(2, 8), state: startState }))}>New conversation</button></div>
    {res && <div className={res.ok ? 'ok-box' : 'error-box'}>{res.ok ? `200 · ${res.t} ms` : res.out}</div>}
    {res?.ok && <>
      {res.out.messages.map((m, i) => <div key={i} className="msg ai">{m}</div>)}
      <pre className="raw">{j(res.out)}</pre>
    </>}
  </div>
}

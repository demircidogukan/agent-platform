import { useEffect, useState } from 'react'
import { api } from './api.js'

export default function KnowledgeModal({ projectId, kbs, reload, onClose }) {
  const [sel, setSel] = useState(kbs[0]?.id || '')
  const [fmt, setFmt] = useState(null)
  const [name, setName] = useState('')
  const [mode, setMode] = useState('replace')
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const [records, setRecords] = useState([])
  const [q, setQ] = useState('')
  const [results, setResults] = useState(null)
  const kb = kbs.find((k) => k.id === sel)

  useEffect(() => { api.kbFormat().then(setFmt) }, [])
  useEffect(() => { if (sel) api.kbRecords(projectId, sel).then(setRecords).catch(() => setRecords([])); else setRecords([]) }, [sel, projectId, kb?.count])

  async function create() {
    if (!name.trim()) return
    const k = await api.createKb(projectId, { name })
    setName(''); await reload(); setSel(k.id)
  }

  async function upload(e) {
    const file = e.target.files[0]
    e.target.value = ''
    if (!file || !sel) return
    setBusy('Importing (creating embeddings + saving to Qdrant)…'); setMsg('')
    try {
      const content = await file.text()
      const r = await api.importKb(projectId, sel, { filename: file.name, content, mode })
      setMsg(`✓ ${file.name} imported. ${r.count} records in total.`)
      await reload()
    } catch (err) { setMsg(`⚠ ${err.message}`) }
    setBusy('')
  }

  const emptyForm = () => ({ id: '', question: '', answer: '', fields: {}, extra: [] })
  const [form, setForm] = useState(null)

  // Typed text -> the field's known type, or a best guess for a new field (like CSV import).
  function coerce(v, ftype) {
    const s = String(v).trim()
    if (ftype === 'text') return s
    if (ftype === 'boolean' || (!ftype && /^(true|false)$/i.test(s))) return /^(true|1|yes|evet)$/i.test(s)
    if ((ftype === 'integer' || ftype === 'number' || !ftype) && /^-?\d+(\.\d+)?$/.test(s)) return Number(s)
    return s
  }

  async function addRecord() {
    if (!form?.question.trim() || !form?.answer.trim()) return
    const rec = { question: form.question.trim(), answer: form.answer.trim() }
    if (form.id.trim()) rec.id = form.id.trim()
    for (const [f, v] of Object.entries(form.fields)) if (String(v).trim() !== '') rec[f] = coerce(v, kb.fields[f]?.type)
    for (const { k, v } of form.extra) if (k.trim() && String(v).trim() !== '') rec[k.trim()] = coerce(v, kb.fields[k.trim()]?.type)
    setBusy('Adding (creating embedding + saving to Qdrant)…'); setMsg('')
    try {
      const r = await api.importKb(projectId, sel, { filename: 'manual.json', content: JSON.stringify([rec]), mode: 'append' })
      setMsg(`✓ Record added. ${r.count} records in total.`)
      setForm(emptyForm())
      await reload()
    } catch (err) { setMsg(`⚠ ${err.message}`) }
    setBusy('')
  }

  async function remove() {
    if (!kb || !confirm(`Delete '${kb.name}'? Its records in Qdrant are deleted too. This can't be undone.`)) return
    await api.deleteKb(projectId, kb.id); await reload(); setSel('')
  }

  async function test() {
    setResults(null)
    try { setResults(await api.searchKb(projectId, sel, { query: q, filters: [], top_k: 5, threshold: 0 })) }
    catch (err) { setMsg(`⚠ ${err.message}`) }
  }

  const download = (text, file) => {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' })); a.download = file; a.click()
  }

  return <div className="modal-bg" onClick={onClose}>
    <div className="modal" onClick={(e) => e.stopPropagation()}>
      <div className="modal-h"><b>📚 Knowledge bases</b><button className="x big" onClick={onClose}>×</button></div>
      <div className="modal-b kb">
        <div className="kb-list">
          {kbs.map((k) => <div key={k.id} className={`kb-item ${k.id === sel ? 'on' : ''}`} onClick={() => setSel(k.id)}>
            <b>{k.name}</b><small>{k.count} records · {Object.keys(k.fields || {}).length} filterable fields</small></div>)}
          <div className="row"><input placeholder="New knowledge base name" value={name} onChange={(e) => setName(e.target.value)} /><button onClick={create}>+</button></div>
          {fmt && <div className="format">
            <b>File format</b>
            <ul>{fmt.rules.map((r) => <li key={r}>{r}</li>)}</ul>
            <button className="link" onClick={() => download(fmt.json, 'example.json')}>Download example.json</button>
            <button className="link" onClick={() => download(fmt.csv, 'example.csv')}>Download example.csv</button>
          </div>}
        </div>
        <div className="kb-detail">
          {!kb && <div className="muted">Pick a knowledge base on the left or create a new one.</div>}
          {kb && <>
            <div className="row between"><h3>{kb.name}</h3><button className="danger" onClick={remove}>Delete</button></div>
            <div className="row">
              <select value={mode} onChange={(e) => setMode(e.target.value)}>
                <option value="replace">Replace all records</option><option value="append">Add / update same id</option>
              </select>
              <label className="upload">⬆ Import JSON / CSV<input type="file" accept=".json,.csv" onChange={upload} hidden /></label>
              <button className="upload" onClick={() => setForm(form ? null : emptyForm())}>{form ? '× Close' : '+ Add record'}</button>
            </div>
            {form && <div className="kb-form">
              <input placeholder="question (required)" value={form.question} onChange={(e) => setForm({ ...form, question: e.target.value })} />
              <textarea rows={3} placeholder="answer (required)" value={form.answer} onChange={(e) => setForm({ ...form, answer: e.target.value })} />
              <input placeholder="id (optional — same id updates an existing record)" value={form.id} onChange={(e) => setForm({ ...form, id: e.target.value })} />
              {Object.entries(kb.fields || {}).map(([f, m]) => <div key={f} className="row">
                <span className="kb-form-k">{f}</span>
                <input list={`kbf-${f}`} placeholder={m.type} value={form.fields[f] ?? ''}
                  onChange={(e) => setForm({ ...form, fields: { ...form.fields, [f]: e.target.value } })} />
                <datalist id={`kbf-${f}`}>{m.values.map((v) => <option key={v} value={v} />)}</datalist>
              </div>)}
              {form.extra.map((x, i) => <div key={i} className="row">
                <input placeholder="new field name" value={x.k} onChange={(e) => setForm({ ...form, extra: form.extra.map((y, j) => j === i ? { ...y, k: e.target.value } : y) })} />
                <input placeholder="value" value={x.v} onChange={(e) => setForm({ ...form, extra: form.extra.map((y, j) => j === i ? { ...y, v: e.target.value } : y) })} />
                <button className="x" onClick={() => setForm({ ...form, extra: form.extra.filter((_, j) => j !== i) })}>×</button>
              </div>)}
              <div className="row between">
                <button className="link" onClick={() => setForm({ ...form, extra: [...form.extra, { k: '', v: '' }] })}>+ New field</button>
                <button className="primary" onClick={addRecord} disabled={!!busy || !form.question.trim() || !form.answer.trim()}>Save record</button>
              </div>
            </div>}
            {busy && <div className="muted">{busy}</div>}
            {msg && <div className={msg.startsWith('⚠') ? 'error-box' : 'ok-box'}>{msg}</div>}
            <div className="sub">Filterable fields</div>
            <div className="tags">{Object.entries(kb.fields || {}).map(([f, m]) => <span key={f} className="tag f" title={m.values.join(', ')}>{f}: {m.type} ({m.values.length} values)</span>)}
              {!Object.keys(kb.fields || {}).length && <span className="muted">none</span>}</div>
            <div className="sub">Try a search</div>
            <div className="row"><input value={q} placeholder="e.g. I lost my card" onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && test()} /><button onClick={test} disabled={!q}>Search</button></div>
            {results && <div className="results">{results.results.map((r, i) => <div key={i} className="card"><small>score {r.score}</small><b>{r.question}</b><div>{r.answer}</div></div>)}
              {!results.results.length && <div className="muted">No results.</div>}</div>}
            <div className="sub">Records (first 50)</div>
            <div className="table-wrap"><table className="records"><thead><tr>
              <th>question</th><th>answer</th>{Object.keys(kb.fields || {}).map((f) => <th key={f}>{f}</th>)}</tr></thead>
              <tbody>{records.map((r, i) => <tr key={i}><td>{r.question}</td><td>{r.answer}</td>
                {Object.keys(kb.fields || {}).map((f) => <td key={f}>{String(r[f] ?? '')}</td>)}</tr>)}</tbody></table></div>
          </>}
        </div>
      </div>
    </div>
  </div>
}

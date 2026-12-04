async function req(method, path, body) {
  const r = await fetch(`/api${path}`, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  const text = await r.text()
  const data = text ? JSON.parse(text) : null
  if (!r.ok) throw new Error(data?.detail || `Error ${r.status}`)
  return data
}

export const api = {
  templates: () => req('GET', '/templates'),
  projects: () => req('GET', '/projects'),
  createProject: (body) => req('POST', '/projects', body),
  importProject: (body) => req('POST', '/projects/import', body),
  project: (id) => req('GET', `/projects/${id}`),
  saveProject: (id, body) => req('PUT', `/projects/${id}`, body),
  deleteProject: (id) => req('DELETE', `/projects/${id}`),
  stop: (id) => req('POST', `/projects/${id}/stop`),
  status: (id) => req('GET', `/projects/${id}/status`),
  newSession: (id) => req('POST', `/projects/${id}/sessions`),
  send: (id, sid, text) => req('POST', `/projects/${id}/sessions/${sid}/messages`, { text }),
  events: (id, sid, after, wait) => req('GET', `/projects/${id}/sessions/${sid}/events?after=${after}&wait=${wait}`),
  models: (id) => req('GET', `/projects/${id}/models`),
  saveModels: (id, body) => req('PUT', `/projects/${id}/models`, body),
  openrouterModels: () => req('GET', '/openrouter/models'),
  kbFormat: () => req('GET', '/kb-format'),
  kbs: (id) => req('GET', `/projects/${id}/kbs`),
  createKb: (id, body) => req('POST', `/projects/${id}/kbs`, body),
  deleteKb: (id, kb) => req('DELETE', `/projects/${id}/kbs/${kb}`),
  importKb: (id, kb, body) => req('POST', `/projects/${id}/kbs/${kb}/import`, body),
  kbRecords: (id, kb) => req('GET', `/projects/${id}/kbs/${kb}/records?limit=50`),
  apiInfo: (id) => req('GET', `/projects/${id}/api-info`),
  toolApi: (id) => req('GET', `/projects/${id}/tool-api`),
  publicChat: (id, body) => req('POST', `/v1/agents/${id}/chat`, body),
  requests: (id, params) => req('GET', `/projects/${id}/requests?${new URLSearchParams(params)}`),
  conversation: (id, cid) => req('GET', `/projects/${id}/conversations/${cid}`),
  tests: (id) => req('GET', `/projects/${id}/tests`),
  saveTests: (id, body) => req('PUT', `/projects/${id}/tests`, body),
  runTests: (id, scenario_ids) => req('POST', `/projects/${id}/tests/run`, { scenario_ids }),
  testRuns: (id) => req('GET', `/projects/${id}/tests/runs`),
  testRun: (id, run) => req('GET', `/projects/${id}/tests/runs/${run}`),
  searchKb: (id, kb, body) => req('POST', `/projects/${id}/kbs/${kb}/search`, body),
}

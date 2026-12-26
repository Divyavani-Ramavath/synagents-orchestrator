// All calls to the FastAPI backend go through this file.

// An error with the same three parts as the backend's error replies.
export class ApiError extends Error {
  constructor({ code, message, hint }) {
    super(message)
    this.code = code
    this.hint = hint
  }
}

async function getJson(path, signal, method = 'GET') {
  let response, body
  try {
    response = await fetch(path, {
      method,
      // Stop when the component goes away, or after 10 seconds.
      signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]),
    })
    body = await response.json()
  } catch {
    // No answer, or an answer that is not JSON. The second case is Vite's proxy
    // saying that it could not connect to FastAPI.
    throw new ApiError({
      code: 'backend_unreachable',
      message: 'Cannot reach the backend API.',
      hint: 'Check it is running: docker compose ps backend (and docker compose logs backend).',
    })
  }
  if (!response.ok) {
    throw new ApiError(
      body.error ?? { code: 'unknown', message: `Request failed (HTTP ${response.status}).` },
    )
  }
  return body
}

export const getHealth = (signal) => getJson('/api/health', signal)
export const getCurrent = (signal) => getJson('/api/metrics/current', signal)
export const getHistory = (range, signal) =>
  getJson(`/api/metrics/history?range=${encodeURIComponent(range)}`, signal)

// --- Phase 2: orchestrator and stored data ---------------------------------

export const getOrchestratorStatus = (signal) => getJson('/api/orchestrator/status', signal)
export const getOrchestratorGraph = (signal) => getJson('/api/orchestrator/graph', signal)
export const getIncidents = (signal) => getJson('/api/incidents?limit=50', signal)
export const getAgentActions = (signal) => getJson('/api/agent-actions?limit=50', signal)

// Starts one orchestrator run and waits for it to finish.
export const runOrchestrator = (signal) => getJson('/api/orchestrator/run', signal, 'POST')

// --- Phase 11: what started each run, events, and agent messages -------------

export const getOrchestratorRuns = (signal) => getJson('/api/orchestrator/runs?limit=30', signal)
export const getEventStatus = (signal) => getJson('/api/orchestrator/events', signal)
export const getConversations = (signal) =>
  getJson('/api/agent-messages/conversations?limit=50', signal)
export const getConversation = (id, signal) =>
  getJson(`/api/agent-messages?conversation=${encodeURIComponent(id)}`, signal)

// --- Phase 3: predictions and the model ------------------------------------

export const getCurrentPredictions = (signal) => getJson('/api/predictions/current', signal)
export const getPredictedIncidents = (signal) =>
  getJson('/api/predicted-incidents?limit=50', signal)
export const getModelInfo = (signal) => getJson('/api/model/info', signal)
// Read-only: did the stored warnings come true? Judges the whole warning system.
export const getTrackRecord = (signal) => getJson('/api/predictions/track-record', signal)
export const getStoredMetrics = (range, signal) =>
  getJson(`/api/metrics/stored?range=${encodeURIComponent(range)}`, signal)

// Trains on the stored history. Fails with `not_enough_training_data` when
// there is too little, which the page shows as a normal answer, not a crash.
export const trainModel = (signal) => getJson('/api/predict/train', signal, 'POST')

// --- Phase 4: remediation (proposals, approvals, history) ----------------------

export const getPendingRemediation = (signal) => getJson('/api/remediation/pending', signal)
// Phase 12: what past fixes did (advice only).
export const getLearning = (signal) => getJson('/api/learning', signal)
// Phase 13: environments (one REAL, two SIMULATED clouds) and central logs.
export const getEnvironments = (signal) => getJson('/api/environments', signal)
export function getLogs(params, signal) {
  const query = new URLSearchParams(
    Object.entries(params).filter(([, v]) => v !== undefined && v !== ''))
  return getJson(`/api/logs?${query}`, signal)
}
export const getIncidentLogs = (id, signal) =>
  getJson(`/api/incidents/${encodeURIComponent(id)}/logs`, signal)
export const getRemediationActions = (signal) =>
  getJson('/api/remediation/actions?limit=50', signal)

// Approve or reject one proposal. The approver token is typed in by the person
// approving and sent in a header; it is never built into this code.
async function decide(id, verb, { approver, note, token }) {
  let response, body
  try {
    response = await fetch(`/api/remediation/${id}/${verb}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Approver-Token': token },
      body: JSON.stringify({ approver, note: note || null }),
      signal: AbortSignal.timeout(15_000),
    })
    body = await response.json()
  } catch {
    throw new ApiError({
      code: 'backend_unreachable',
      message: 'Cannot reach the backend API.',
      hint: 'Nothing was approved or rejected. Check the backend is running, then try again.',
    })
  }
  if (!response.ok) {
    throw new ApiError(
      body.error ?? { code: 'unknown', message: `Request failed (HTTP ${response.status}).` },
    )
  }
  return body
}

export const approveAction = (id, decision) => decide(id, 'approve', decision)
export const rejectAction = (id, decision) => decide(id, 'reject', decision)

// --- Phase 5: deployments -----------------------------------------------------

export const getDeploymentVersions = (signal) => getJson('/api/deployments/versions', signal)
export const getDeployments = (signal) => getJson('/api/deployments?limit=50', signal)

// Every deployment change needs the approver token, sent in a header. A
// refused request (409 deployment_blocked) comes back as an ApiError whose
// `reasons` and `checks` say exactly which pre-check failed.
async function postWithToken(path, body, token) {
  let response, reply
  try {
    response = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Approver-Token': token },
      body: JSON.stringify(body),
      // A request runs one orchestrator cycle first, so allow a little longer.
      signal: AbortSignal.timeout(30_000),
    })
    reply = await response.json()
  } catch {
    throw new ApiError({
      code: 'backend_unreachable',
      message: 'Cannot reach the backend API.',
      hint: 'Nothing was changed. Check the backend is running, then try again.',
    })
  }
  if (!response.ok) {
    const error = new ApiError(
      reply.error ?? { code: 'unknown', message: `Request failed (HTTP ${response.status}).` },
    )
    error.reasons = reply.error?.reasons
    error.checks = reply.error?.checks
    throw error
  }
  return reply
}

export const requestDeployment = ({ version, requestedBy, reason, token }) =>
  postWithToken('/api/deployments', { version, requested_by: requestedBy, reason }, token)
export const requestRollback = ({ requestedBy, reason, token }) =>
  postWithToken('/api/deployments/rollback', { requested_by: requestedBy, reason }, token)
export const approveDeployment = (id, { approver, note, token }) =>
  postWithToken(`/api/deployments/${id}/approve`, { approver, note: note || null }, token)
export const rejectDeployment = (id, { approver, note, token }) =>
  postWithToken(`/api/deployments/${id}/reject`, { approver, note: note || null }, token)

// --- Phase 6: reports ------------------------------------------------------------

export const getReports = (signal) => getJson('/api/reports?limit=50', signal)
export const getReport = (id, signal) => getJson(`/api/reports/${id}`, signal)

// The browser downloads the file itself, so a plain link is enough.
export const reportDownloadUrl = (id, format) => `/api/reports/${id}/download?format=${format}`

// --- Phase 9: the CMDB (services) and SLA ------------------------------------------

export const getSla = (signal) => getJson('/api/sla', signal)

// --- Phase 10: resource advice (read-only: there is no call that changes a limit) ---

export const getResources = (signal) => getJson('/api/resources', signal)
export const getService = (name, signal) =>
  getJson(`/api/services/${encodeURIComponent(name)}`, signal)

// Editing a service needs the approver token, like approving a fix. `fields`
// holds only what changed; the backend checks the whole service and answers 422
// with the reason if a value is not allowed (nothing is half-saved).
export async function editService(name, { editor, note, token, fields }) {
  let response, reply
  try {
    response = await fetch(`/api/services/${encodeURIComponent(name)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', 'X-Approver-Token': token },
      body: JSON.stringify({ editor, note: note || null, ...fields }),
      signal: AbortSignal.timeout(15_000),
    })
    reply = await response.json()
  } catch {
    throw new ApiError({
      code: 'backend_unreachable',
      message: 'Cannot reach the backend API.',
      hint: 'Nothing was saved. Check the backend is running, then try again.',
    })
  }
  if (!response.ok) {
    throw new ApiError(
      reply.error ?? { code: 'unknown', message: `Request failed (HTTP ${response.status}).` },
    )
  }
  return reply
}

// Asks for a report. It needs no token: a report only reads data.
// The reply says `duplicate: true` when the same report already existed.
export async function generateReport(request) {
  let response, reply
  try {
    response = await fetch('/api/reports', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
      signal: AbortSignal.timeout(60_000),
    })
    reply = await response.json()
  } catch {
    throw new ApiError({
      code: 'backend_unreachable',
      message: 'Cannot reach the backend API.',
      hint: 'No report was made. Check the backend is running, then try again.',
    })
  }
  if (!response.ok) {
    throw new ApiError(
      reply.error ?? { code: 'unknown', message: `Request failed (HTTP ${response.status}).` },
    )
  }
  return reply
}

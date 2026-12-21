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
      hint: 'Start it from the backend folder with: python -m uvicorn app.main:app',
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

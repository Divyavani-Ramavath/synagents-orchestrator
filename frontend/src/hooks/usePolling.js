import { useEffect, useState } from 'react'

// Calls `load` now, and again `intervalMs` after each reply. Waiting for the
// reply first means slow requests never pile up.
//
// `load` must be a stable function (defined outside the component, or wrapped
// in useCallback). When it changes, polling restarts.
export function usePolling(load, intervalMs) {
  const [state, setState] = useState({ data: null, error: null, source: null })

  useEffect(() => {
    const controller = new AbortController()
    let timer

    async function tick() {
      let next
      try {
        next = { data: await load(controller.signal), error: null, source: load }
      } catch (error) {
        // Drop the old data, so stale numbers are never shown as live ones.
        next = { data: null, error, source: load }
      }
      if (controller.signal.aborted) return
      setState(next)
      timer = setTimeout(tick, intervalMs)
    }

    tick()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [load, intervalMs])

  // True until the first reply from the current `load` function arrives.
  return { data: state.data, error: state.error, loading: state.source !== load }
}

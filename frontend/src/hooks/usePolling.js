import { useEffect, useState } from 'react'

// Calls `load` now, and again `intervalMs` after each reply. Waiting for the
// reply first means slow requests never pile up.
//
// While the browser tab is in the background nothing is fetched, because nobody
// can see it. Coming back to the tab fetches at once.
//
// `load` must be a stable function (defined outside the component, or wrapped
// in useCallback). When it changes, polling restarts.
export function usePolling(load, intervalMs) {
  const [state, setState] = useState({ data: null, error: null, source: null })

  useEffect(() => {
    const controller = new AbortController()
    let timer
    let busy = false

    async function tick() {
      timer = undefined
      if (document.hidden) return // onVisible starts it again
      busy = true
      let next
      try {
        next = { data: await load(controller.signal), error: null, source: load }
      } catch (error) {
        // Drop the old data, so stale numbers are never shown as live ones.
        next = { data: null, error, source: load }
      }
      busy = false
      if (controller.signal.aborted) return
      setState(next)
      timer = setTimeout(tick, intervalMs)
    }

    function onVisible() {
      if (document.hidden || busy) return
      clearTimeout(timer)
      tick()
    }

    document.addEventListener('visibilitychange', onVisible)
    tick()
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      controller.abort()
      clearTimeout(timer)
    }
  }, [load, intervalMs])

  // True until the first reply from the current `load` function arrives.
  return { data: state.data, error: state.error, loading: state.source !== load }
}

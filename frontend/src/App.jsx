import { useEffect, useState } from 'react'
import MonitorPage from './pages/MonitorPage.jsx'
import OrchestratorPage from './pages/OrchestratorPage.jsx'
import PredictionsPage from './pages/PredictionsPage.jsx'
import RemediationPage from './pages/RemediationPage.jsx'
import DeploymentsPage from './pages/DeploymentsPage.jsx'
import ReportsPage from './pages/ReportsPage.jsx'
import ServicesPage from './pages/ServicesPage.jsx'
import ResourcesPage from './pages/ResourcesPage.jsx'

// No router library is needed for a few pages: a tab simply picks which to show.
const PAGES = [
  ['monitor', 'System monitor', MonitorPage],
  ['orchestrator', 'Orchestrator', OrchestratorPage],
  ['predictions', 'Predictions', PredictionsPage],
  ['remediation', 'Remediation', RemediationPage],
  ['deployments', 'Deployments', DeploymentsPage],
  ['reports', 'Reports', ReportsPage],
  ['services', 'Services & SLA', ServicesPage],
  ['resources', 'Resources', ResourcesPage],
]

// The open tab is kept in the address (#reports, ...), so refreshing the page
// during a demo stays on the same tab, and a tab can be opened by its link.
const fromHash = () => {
  const id = window.location.hash.slice(1)
  return PAGES.some(([page]) => page === id) ? id : 'monitor'
}

export default function App() {
  const [active, setActive] = useState(fromHash)
  const Page = PAGES.find(([id]) => id === active)[2]

  useEffect(() => {
    const onHash = () => setActive(fromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const open = (id) => {
    setActive(id)
    window.history.replaceState(null, '', `#${id}`)
  }

  return (
    <main>
      <h1>SynAgents Orchestrator</h1>
      <nav className="tabs" aria-label="Pages">
        {PAGES.map(([id, label]) => (
          <button
            key={id}
            className={id === active ? 'tab tab-active' : 'tab'}
            aria-current={id === active ? 'page' : undefined}
            onClick={() => open(id)}
          >
            {label}
          </button>
        ))}
      </nav>
      <Page />
    </main>
  )
}

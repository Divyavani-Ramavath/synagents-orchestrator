import { useEffect, useState } from 'react'
import Icon from './components/Icon.jsx'
import MonitorPage from './pages/MonitorPage.jsx'
import OrchestratorPage from './pages/OrchestratorPage.jsx'
import PredictionsPage from './pages/PredictionsPage.jsx'
import RemediationPage from './pages/RemediationPage.jsx'
import DeploymentsPage from './pages/DeploymentsPage.jsx'
import ReportsPage from './pages/ReportsPage.jsx'
import ServicesPage from './pages/ServicesPage.jsx'
import ResourcesPage from './pages/ResourcesPage.jsx'
import EnvironmentsPage from './pages/EnvironmentsPage.jsx'
import LogsPage from './pages/LogsPage.jsx'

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
  ['environments', 'Environments', EnvironmentsPage],
  ['logs', 'Logs', LogsPage],
]

// The open tab is kept in the address (#reports, ...), so refreshing the page
// during a demo stays on the same tab, and a tab can be opened by its link.
const fromHash = () => {
  // Phase 13: a tab may carry filters after "?" (#logs?environment=aws-sim).
  const id = window.location.hash.slice(1).split('?')[0]
  return PAGES.some(([page]) => page === id) ? id : 'monitor'
}

export default function App() {
  const [active, setActive] = useState(fromHash)
  const [menuOpen, setMenuOpen] = useState(false) // small screens only
  const Page = PAGES.find(([id]) => id === active)[2]

  useEffect(() => {
    const onHash = () => setActive(fromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const open = (id) => {
    setActive(id)
    setMenuOpen(false)
    window.scrollTo(0, 0)
    window.history.replaceState(null, '', `#${id}`)
    window.dispatchEvent(new HashChangeEvent('hashchange')) // the Logs page re-reads its filters
  }

  return (
    <div className="app">
      <aside className="side">
        <div className="brand">
          <h1>Synagents-orchestrator</h1>
          <p className="brand-tagline">IT Operations Orchestrator</p>
        </div>
        <button className="menu-toggle" aria-expanded={menuOpen} aria-controls="pages"
          onClick={() => setMenuOpen((o) => !o)}>
          <Icon name="menu" /> Menu
        </button>
        <nav id="pages" className={menuOpen ? 'tabs tabs-open' : 'tabs'} aria-label="Pages">
          {PAGES.map(([id, label]) => (
            <button
              key={id}
              className={id === active ? 'tab tab-active' : 'tab'}
              aria-current={id === active ? 'page' : undefined}
              onClick={() => open(id)}
            >
              <Icon name={id} />
              {label}
            </button>
          ))}
        </nav>
      </aside>
      <main>
        <Page />
      </main>
    </div>
  )
}

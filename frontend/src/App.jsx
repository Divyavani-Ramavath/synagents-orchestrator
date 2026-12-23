import { useState } from 'react'
import MonitorPage from './pages/MonitorPage.jsx'
import OrchestratorPage from './pages/OrchestratorPage.jsx'
import PredictionsPage from './pages/PredictionsPage.jsx'
import RemediationPage from './pages/RemediationPage.jsx'
import DeploymentsPage from './pages/DeploymentsPage.jsx'
import ReportsPage from './pages/ReportsPage.jsx'

// No router library is needed for a few pages: a tab simply picks which to show.
const PAGES = [
  ['monitor', 'System monitor', MonitorPage],
  ['orchestrator', 'Orchestrator', OrchestratorPage],
  ['predictions', 'Predictions', PredictionsPage],
  ['remediation', 'Remediation', RemediationPage],
  ['deployments', 'Deployments', DeploymentsPage],
  ['reports', 'Reports', ReportsPage],
]

export default function App() {
  const [active, setActive] = useState('monitor')
  const Page = PAGES.find(([id]) => id === active)[2]

  return (
    <main>
      <h1>SynAgents Orchestrator</h1>
      <nav className="tabs" aria-label="Pages">
        {PAGES.map(([id, label]) => (
          <button
            key={id}
            className={id === active ? 'tab tab-active' : 'tab'}
            aria-current={id === active ? 'page' : undefined}
            onClick={() => setActive(id)}
          >
            {label}
          </button>
        ))}
      </nav>
      <Page />
    </main>
  )
}

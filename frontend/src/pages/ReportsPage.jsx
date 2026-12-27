import { useCallback, useState } from 'react'
import {
  getIncidents,
  getOrchestratorGraph,
  getOrchestratorStatus,
  getReport,
  getReports,
} from '../api.js'
import AgentGraph from '../components/AgentGraph.jsx'
import ErrorNote from '../components/ErrorNote.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import ReportForm from '../components/ReportForm.jsx'
import ReportList from '../components/ReportList.jsx'
import ReportPreview from '../components/ReportPreview.jsx'
import { usePolling } from '../hooks/usePolling.js'

// Phase 6: the Reporting Agent.
// Reports are made three ways: when an incident is resolved, once a day on the
// schedule in .env (REPORT_DAILY_AT), and on demand with the form below.
// Every number in a report comes from a database query on the backend.

const REFRESH_MS = 5_000

export default function ReportsPage() {
  const [version, setVersion] = useState(0)
  const [selected, setSelected] = useState(null)

  // `version` is listed only so a new report shows up at once, not 5 s later.
  const loadReports = useCallback((signal) => getReports(signal), [version])
  const loadReport = useCallback(
    (signal) => (selected == null ? Promise.resolve(null) : getReport(selected, signal)),
    [selected, version],
  )

  const reports = usePolling(loadReports, REFRESH_MS)
  const report = usePolling(loadReport, REFRESH_MS)
  const incidents = usePolling(getIncidents, 15_000)
  const graph = usePolling(getOrchestratorGraph, 60_000)
  const status = usePolling(getOrchestratorStatus, REFRESH_MS)

  const settings = reports.data?.settings
  const next = reports.data?.next_daily_report

  function showReport(id) {
    setSelected(id)
    setVersion((v) => v + 1)
  }

  return (
    <>
      <PageHeader
        title="Reports"
        description={
          settings
            ? [
              next
                ? `Daily report for ${next.day} is made after ${next.after} (${next.timezone}).`
                : 'Daily reports are off (REPORT_DAILY_ENABLED=false).',
              settings.incident_auto
                ? 'An incident report is made when each incident is resolved.'
                : 'Automatic incident reports are off (REPORT_INCIDENT_AUTO=false).',
            ].join(' ')
            : 'Schedule unknown.'
        }
      />

      <section aria-labelledby="generate-heading">
        <h2 id="generate-heading">Generate a report</h2>
        <ReportForm incidents={incidents.data?.incidents ?? []}
          timezone={settings?.timezone ?? 'REPORT_TIMEZONE'} onDone={showReport} />
      </section>

      <section aria-labelledby="list-heading">
        <h2 id="list-heading">Saved reports</h2>
        {reports.error && <ErrorNote error={reports.error} />}
        <Loading of={reports} what="the reports" />
        {reports.data && (
          <ReportList reports={reports.data.reports} selected={selected} onSelect={showReport} />
        )}
      </section>

      {selected != null && (
        <section aria-labelledby="preview-heading">
          <h2 id="preview-heading">Preview of report #{selected}</h2>
          {report.error && <ErrorNote error={report.error} />}
          {report.loading && !report.data && <p className="empty-text">{'Loading\u2026'}</p>}
          {report.data && <ReportPreview report={report.data.report} />}
        </section>
      )}

      <section aria-labelledby="graph-heading">
        <h2 id="graph-heading">Agent graph</h2>
        {graph.error && <ErrorNote error={graph.error} />}
        <Loading of={graph} what="the agent graph" />
        {graph.data && (
          <AgentGraph graph={graph.data} path={status.data?.last_run?.path}
            reportsGenerating={reports.data?.generating ?? 0} />
        )}
      </section>
    </>
  )
}

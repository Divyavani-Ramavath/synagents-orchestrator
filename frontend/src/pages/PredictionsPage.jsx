import { useCallback, useState } from 'react'
import {
  getCurrentPredictions,
  getModelInfo,
  getTrackRecord,
  getPredictedIncidents,
  getStoredMetrics,
  trainModel,
} from '../api.js'
import ErrorNote from '../components/ErrorNote.jsx'
import ForecastChart from '../components/ForecastChart.jsx'
import ModelInfoCard from '../components/ModelInfoCard.jsx'
import Loading from '../components/Loading.jsx'
import PageHeader from '../components/PageHeader.jsx'
import PredictedIncidentsTable from '../components/PredictedIncidentsTable.jsx'
import RiskGauge from '../components/RiskGauge.jsx'
import TrackRecordCard from '../components/TrackRecordCard.jsx'
import { usePolling } from '../hooks/usePolling.js'
import { THRESHOLDS } from '../thresholds.js'

const REFRESH_MS = 5_000

// Only these three have a limit to cross, so only they get a forecast chart.
const FORECAST_METRICS = [
  ['cpu', THRESHOLDS.cpu],
  ['memory', THRESHOLDS.memory],
  ['disk', THRESHOLDS.disk],
]

export default function PredictionsPage() {
  const [version, setVersion] = useState(0)
  const [training, setTraining] = useState(false)
  const [trainResult, setTrainResult] = useState(null)
  const [asTable, setAsTable] = useState(false)

  // `version` is listed only so these functions change after a retrain,
  // which makes usePolling fetch again at once.
  const loadCurrent = useCallback((signal) => getCurrentPredictions(signal), [version])
  const loadModel = useCallback((signal) => getModelInfo(signal), [version])
  const loadPredicted = useCallback((signal) => getPredictedIncidents(signal), [version])
  const loadHistory = useCallback((signal) => getStoredMetrics('1h', signal), [version])
  const loadRecord = useCallback((signal) => getTrackRecord(signal), [version])

  const current = usePolling(loadCurrent, REFRESH_MS)
  const model = usePolling(loadModel, REFRESH_MS * 4)
  const predicted = usePolling(loadPredicted, REFRESH_MS)
  const history = usePolling(loadHistory, REFRESH_MS * 2)
  const record = usePolling(loadRecord, REFRESH_MS * 4)

  async function retrain() {
    setTraining(true)
    setTrainResult(null)
    try {
      setTrainResult({ model: await trainModel(new AbortController().signal) })
    } catch (error) {
      setTrainResult({ error })
    }
    setTraining(false)
    setVersion((v) => v + 1)
  }

  const prediction = current.data?.prediction
  const metrics = prediction?.metrics ?? []
  const byMetric = Object.fromEntries(metrics.map((m) => [m.metric, m]))
  const points = history.data?.points ?? []

  return (
    <>
      <PageHeader
        title="Predictions"
        description={
          <>
            Risk of a failure that has <strong>not happened yet</strong>, from the real stored
            history of this machine.
          </>
        }
      >
        <label className="table-toggle">
          <input
            type="checkbox"
            checked={asTable}
            onChange={(e) => setAsTable(e.target.checked)}
          />{' '}
          Show charts as tables
        </label>
      </PageHeader>

      {current.error && <ErrorNote error={current.error} />}
      {trainResult?.error && <ErrorNote error={trainResult.error} />}
      {trainResult?.model && (
        <p className="note" role="status">
          <strong>Trained {trainResult.model.version}</strong> on{' '}
          {trainResult.model.training.samples_total.toLocaleString()} stored readings.
        </p>
      )}

      <section aria-labelledby="risk-heading">
        <h2 id="risk-heading">Risk right now</h2>
        {prediction ? (
          <>
            <ScoreAge source={current.data.source} createdAt={current.data.created_at} />
            <Overall overall={prediction.overall} anomaly={prediction.anomaly} />
            <div className="grid cards">
              {metrics.map((result) => (
                <RiskGauge key={`${result.metric}:${result.target ?? ''}`} result={result} />
              ))}
            </div>
          </>
        ) : (
          <p className="empty-text">
            {current.data?.message ?? (current.loading ? 'Loading the risk scores\u2026' : 'No prediction yet.')}
          </p>
        )}
      </section>

      <section aria-labelledby="forecast-heading">
        <h2 id="forecast-heading">Where each metric is heading</h2>
        {history.error && <ErrorNote error={history.error} />}
        <div className="grid charts">
          {FORECAST_METRICS.map(([metric, threshold]) => (
            <ForecastChart
              key={metric}
              metric={metric}
              history={points}
              trend={byMetric[metric]?.trend}
              threshold={threshold}
              asTable={asTable}
            />
          ))}
        </div>
      </section>

      <section aria-labelledby="predicted-heading">
        <h2 id="predicted-heading">Predicted failures</h2>
        {predicted.error && <ErrorNote error={predicted.error} />}
        <Loading of={predicted} what="the predicted failures" />
        {predicted.data && (
          <PredictedIncidentsTable predicted={predicted.data.predicted_incidents} />
        )}
      </section>

      <section aria-labelledby="model-heading">
        <h2 id="model-heading">The model and the warning record</h2>
        <div className="grid charts">
          <div>
            {model.error && <ErrorNote error={model.error} />}
            <ModelInfoCard info={model.data} onRetrain={retrain} retraining={training} />
          </div>
          <div>
            {record.error && <ErrorNote error={record.error} />}
            <TrackRecordCard record={record.data} />
          </div>
        </div>
      </section>
    </>
  )
}

// When the score was made. A score saved before a backend restart, or one
// older than a few runs, is labelled as such: it is never passed off as live.
const STALE_AFTER_SECONDS = 60

function ScoreAge({ source, createdAt }) {
  if (!createdAt) return null
  const at = new Date(createdAt)
  const age = Math.round((Date.now() - at.getTime()) / 1000)
  if (source === 'database') {
    return (
      <p className="note note-warning" role="status">
        <strong>Saved score from {at.toLocaleTimeString()}</strong>, read back from the database
        after the backend restarted. It is not live: the next orchestrator run makes a fresh one.
      </p>
    )
  }
  if (age > STALE_AFTER_SECONDS) {
    return (
      <p className="note note-warning" role="status">
        <strong>This score is {age} seconds old</strong> (made at {at.toLocaleTimeString()}). The
        orchestrator should score every few seconds: check the Orchestrator tab.
      </p>
    )
  }
  return <p className="subtitle">Scored at {at.toLocaleTimeString()} by the last orchestrator run.</p>
}

// The headline number, with the reason spelled out underneath it.
function Overall({ overall, anomaly }) {
  const level = overall.level ?? 'normal'
  return (
    <div className={`card overall overall-${level}`}>
      <div className="overall-score">
        <span className="overall-value">{overall.risk.toFixed(0)}</span>
        <span className="gauge-of">/100</span>
      </div>
      <div>
        <h3>Overall risk</h3>
        <p>{overall.reason}</p>
        {anomaly && (
          <p className="card-detail">
            {anomaly.available
              ? `Anomaly check: ${anomaly.is_anomaly ? 'unusual' : 'normal'} (score ${anomaly.score}/100). ${anomaly.reason}`
              : anomaly.reason}
          </p>
        )}
      </div>
    </div>
  )
}

// What the trained model is, and how well it actually scored.
//
// The accuracy numbers shown here are whatever the backend measured. When it
// could not measure them, this card prints the backend's explanation instead
// of a figure. It never shows a 0 or a 100 in place of "not measured", because
// those look like results.

import { formatDateTime } from '../format.js'

export default function ModelInfoCard({ info, onRetrain, retraining }) {
  if (!info) return <p className="empty-text">Loading model details{'\u2026'}</p>

  return (
    <article className="card model-card">
      <div className="gauge-head">
        <h3>Prediction model</h3>
        {info.trained ? (
          <span className="badge badge-resolved">{info.version}</span>
        ) : (
          <span className="badge badge-unscored">not trained</span>
        )}
      </div>

      {info.trained ? <Trained info={info} /> : <NotTrained info={info} />}

      <button className="primary" onClick={onRetrain} disabled={retraining}>
        {retraining ? 'Training\u2026' : 'Retrain model'}
      </button>
      <LastAttempt attempt={info.last_attempt} trained={info.trained} />
    </article>
  )
}

function Trained({ info }) {
  const t = info.training
  return (
    <>
      <dl className="model-facts">
        <dt>Trained</dt>
        <dd>{formatDateTime(info.trained_at)}</dd>

        <dt>Learned from</dt>
        <dd>
          {t.samples_total.toLocaleString()} readings covering{' '}
          {formatSpan(t.span_minutes)} ({t.samples_train.toLocaleString()} to train,{' '}
          {t.samples_test.toLocaleString()} held back to measure)
        </dd>

        <dt>Method</dt>
        <dd>
          IsolationForest, {t.trees} trees, on {info.feature_names.length} features from{' '}
          {t.metrics_used.join(', ')}
        </dd>

        {t.metrics_dropped_mostly_missing?.length > 0 && (
          <>
            <dt>Left out</dt>
            <dd>{t.metrics_dropped_mostly_missing.join(', ')} (missing too often)</dd>
          </>
        )}

        {t.constant_features?.length > 0 && (
          <>
            <dt>Flat features</dt>
            <dd>
              {t.constant_features.length} of {info.feature_names.length} never changed during
              training, so they taught the model nothing
            </dd>
          </>
        )}
      </dl>

      <Evaluation evaluation={info.evaluation} note={info.evaluation_note} />
    </>
  )
}

function Evaluation({ evaluation, note }) {
  if (!evaluation) {
    return (
      <div className="model-scores model-scores-none">
        <h4>Anomaly model accuracy (Isolation Forest): not measured</h4>
        <p className="card-detail">{note}</p>
      </div>
    )
  }
  return (
    <div className="model-scores">
      <h4>Anomaly model accuracy (Isolation Forest)</h4>
      <div className="score-row">
        <Score label="Precision" value={evaluation.precision} help="Of the readings it flagged, the share that really were before a failure" />
        <Score label="Recall" value={evaluation.recall} help="Of the readings that really were before a failure, the share it flagged" />
        <Score label="F1" value={evaluation.f1} help="The two above combined into one number" />
      </div>
      <p className="card-detail">
        From {evaluation.test_rows} held-back readings, {evaluation.rows_before_a_real_incident} of
        which came within {evaluation.lead_minutes} minutes of a real incident. The model flagged{' '}
        {evaluation.flagged_by_model}: {evaluation.true_positives} correct,{' '}
        {evaluation.false_positives} false alarms, {evaluation.false_negatives} missed.
      </p>
      <p className="card-detail">{note}</p>
    </div>
  )
}

function Score({ label, value, help }) {
  return (
    <div className="score" title={help}>
      <span className="score-value">{(value * 100).toFixed(0)}%</span>
      <span className="score-label">{label}</span>
    </div>
  )
}

function NotTrained({ info }) {
  return (
    <>
      <p>{info.message}</p>
      <p className="card-detail">{info.hint}</p>
      <p className="card-detail">
        Until then, risk comes from the limits and the trend lines only. Anomaly detection
        across all five metrics together needs the model.
      </p>
    </>
  )
}

function LastAttempt({ attempt, trained }) {
  if (!attempt) return null
  if (attempt.status === 'refused') {
    return (
      <p className="note note-error" role="status">
        <strong>Last attempt ({formatDateTime(attempt.at)}) was refused:</strong> {attempt.reason}
      </p>
    )
  }
  if (!trained) return null
  return (
    <p className="card-detail">
      Last trained {formatDateTime(attempt.at)} ({attempt.trigger}, took {attempt.duration_ms} ms).
    </p>
  )
}

function formatSpan(minutes) {
  if (minutes < 90) return `${Math.round(minutes)} minutes`
  const hours = minutes / 60
  return hours < 36 ? `${hours.toFixed(1)} hours` : `${(hours / 24).toFixed(1)} days`
}

// Draws the LangGraph as SVG. The nodes and edges come from the backend
// (GET /api/orchestrator/graph), so this is the real graph, not a hand-drawn
// copy. Only the POSITIONS are decided here.

// Centre of each node, in SVG units. Left to right = order of execution:
// monitor -> analyze -> predict -> route -> one of three branches -> log.
const POSITIONS = {
  __start__: [30, 152],
  monitor: [115, 152],
  analyze: [235, 152],
  predict: [355, 152],
  route: [475, 152],
  remediate: [630, 60],
  deploy: [630, 152],
  report: [630, 245],
  log: [785, 152],
  __end__: [875, 152],
}
const WIDTH = 110
const HEIGHT = 46
const ENDPOINTS = ['__start__', '__end__']

// The edges that the last run walked: START, each node in `path`, then END.
function walkedEdges(path) {
  const steps = ['__start__', ...path]
  if (path.at(-1) === 'log') steps.push('__end__')
  return new Set(steps.slice(1).map((to, i) => `${steps[i]}>${to}`))
}

function Edge({ from, to, walked, conditional }) {
  const [x1, y1] = POSITIONS[from.id]
  const [x2, y2] = POSITIONS[to.id]
  // Start at the right edge of the source, end at the left edge of the target.
  const startX = x1 + (ENDPOINTS.includes(from.id) ? 14 : WIDTH / 2)
  const endX = x2 - (ENDPOINTS.includes(to.id) ? 14 : WIDTH / 2)
  const mid = (startX + endX) / 2
  const d = `M${startX},${y1} C${mid},${y1} ${mid},${y2} ${endX},${y2}`
  const cls = ['edge', walked && 'edge-walked', conditional && 'edge-conditional']
  return <path d={d} className={cls.filter(Boolean).join(' ')} markerEnd="url(#arrow)" />
}

// `note` is a line of live status under a node (e.g. "2 awaiting approval");
// `active` marks a node whose work is still going on after the run ended
// (Phase 5: the deploy node while a deployment is being deployed or verified;
// Phase 6: the report node while a report is being generated).
function Node({ node, visited, note, active }) {
  const [x, y] = POSITIONS[node.id]
  if (ENDPOINTS.includes(node.id)) {
    return (
      <g className={visited ? 'node node-visited' : 'node'}>
        <circle cx={x} cy={y} r="14" />
        <text x={x} y={y + 32} textAnchor="middle" className="node-sub">
          {node.id === '__start__' ? 'START' : 'END'}
        </text>
      </g>
    )
  }
  const stub = node.implemented === false
  const cls = ['node', visited && 'node-visited', stub && 'node-stub', active && 'node-active']
    .filter(Boolean).join(' ')
  return (
    <g className={cls}>
      <title>{`${node.label}: ${node.description}${visited ? ' (on the last path)' : ''}${note ? ` (${note})` : ''}`}</title>
      <rect x={x - WIDTH / 2} y={y - HEIGHT / 2} width={WIDTH} height={HEIGHT} rx="8" />
      <text x={x} y={stub ? y - 3 : y + 4} textAnchor="middle" className="node-label">
        {visited ? '\u2713 ' : ''}
        {node.label}
      </text>
      {stub && (
        <text x={x} y={y + 13} textAnchor="middle" className="node-sub">
          Not implemented · Phase {node.phase}
        </text>
      )}
      {note && (
        <text x={x} y={y + HEIGHT / 2 + 14} textAnchor="middle" className="node-waiting">
          {note}
        </text>
      )}
    </g>
  )
}

// `waiting` = number of remediation proposals waiting for a human (Phase 4).
// `deployStatus` = status of the deployment in progress, if any (Phase 5).
// `reportsGenerating` = number of reports being built right now (Phase 6).
export default function AgentGraph({ graph, path = [], waiting = 0, deployStatus = null,
  reportsGenerating = 0 }) {
  const notes = {
    remediate: waiting > 0 ? `${waiting} awaiting approval` : null,
    deploy: deployStatus === 'requested' ? 'awaiting approval'
      : deployStatus ? `deployment ${deployStatus.replace('_', ' ')}\u2026` : null,
    report: reportsGenerating > 0
      ? `${reportsGenerating} report${reportsGenerating > 1 ? 's' : ''} generating\u2026` : null,
  }
  // A node stays highlighted while its work goes on after the run has ended.
  const active = {
    deploy: ['approved', 'deploying', 'verifying', 'rolling_back'].includes(deployStatus),
    report: reportsGenerating > 0,
  }
  const nodes = Object.fromEntries(graph.nodes.map((n) => [n.id, n]))
  const walked = walkedEdges(path)
  const visited = new Set(path)
  if (path.length) visited.add('__start__')
  if (path.at(-1) === 'log') visited.add('__end__')

  return (
    <figure className="graph">
      <svg viewBox="0 0 900 305" role="img" aria-label="Orchestrator agent graph">
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7"
            orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" className="arrowhead" />
          </marker>
        </defs>
        {graph.edges.map((e) => (
          <Edge key={`${e.source}>${e.target}`} from={nodes[e.source]} to={nodes[e.target]}
            walked={walked.has(`${e.source}>${e.target}`)} conditional={e.conditional} />
        ))}
        {graph.nodes.map((n) => (
          <Node key={n.id} node={n} visited={visited.has(n.id)} note={notes[n.id]}
            active={Boolean(active[n.id])} />
        ))}
      </svg>
      <figcaption>
        {path.length
          ? `Last path: ${path.join(' \u2192 ')}`
          : 'No run yet, so no path is highlighted.'}
        {deployStatus && ` \u00b7 Deployment ${deployStatus.replace('_', ' ')}.`}
        {reportsGenerating > 0 && ` \u00b7 Reporting Agent: ${reportsGenerating} generating.`}
      </figcaption>
    </figure>
  )
}

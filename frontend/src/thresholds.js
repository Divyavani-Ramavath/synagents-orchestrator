// Alert limits in percent. These only control what the dashboard draws.
// The real alerts are in monitoring/prometheus/alerts.yml: keep both the same.
export const THRESHOLDS = { cpu: 85, memory: 90, disk: 90 }

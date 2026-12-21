// Turns raw numbers into readable text. A missing reading (null) becomes a
// dash, never a zero.

const NONE = '\u2014'

function scale(value, base, units) {
  let i = 0
  while (value >= base && i < units.length - 1) {
    value /= base
    i++
  }
  return `${value.toFixed(i === 0 || value >= 100 ? 0 : 1)} ${units[i]}`
}

export const formatPercent = (v) => (v == null ? NONE : `${v.toFixed(1)}%`)

// Memory and disk sizes: 1 GiB = 1024 MiB, the same units as `free -h`.
export const formatBytes = (v) =>
  v == null ? NONE : scale(v, 1024, ['B', 'KiB', 'MiB', 'GiB', 'TiB'])

// Network speed: 1 MB = 1000 kB, the usual convention for networks.
export const formatRate = (v) =>
  v == null ? NONE : scale(v, 1000, ['B/s', 'kB/s', 'MB/s', 'GB/s'])

export function formatUptime(seconds) {
  if (seconds == null) return NONE
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return days > 0 ? `${days}d ${hours}h ${minutes}m` : `${hours}h ${minutes}m`
}

export const formatTime = (date) =>
  date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

// Date and time for tables. Missing (null) becomes a dash.
export const formatDateTime = (iso) => (iso == null ? NONE : new Date(iso).toLocaleString())

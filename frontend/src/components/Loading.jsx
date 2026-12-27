// Shown until the first reply arrives. An error or the data then replaces it.
export default function Loading({ of, what }) {
  if (of.data || of.error) return null
  return <p className="empty-text" role="status">Loading {what}{'\u2026'}</p>
}

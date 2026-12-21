// A red note that says what failed and what to do about it.
// `error` has the same parts as the backend's error replies: message and hint.
export default function ErrorNote({ error }) {
  return (
    <p className="note note-error" role="alert">
      <strong>No data: {error.message}</strong> {error.hint}
    </p>
  )
}

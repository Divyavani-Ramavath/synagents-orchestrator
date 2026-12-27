// The panel at the top of every page: the title, one short description and,
// on the right, whatever that page needs there (a button, the live status).
export default function PageHeader({ title, description, children }) {
  return (
    <header className="page-header">
      <div className="page-header-text">
        <h2 className="page-title">{title}</h2>
        <p className="subtitle">{description}</p>
      </div>
      {children}
    </header>
  )
}

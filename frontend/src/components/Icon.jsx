// Simple line icons for the side menu, drawn here so nothing is loaded from
// the internet. They repeat the tab's name, so screen readers skip them.
const PATHS = {
  monitor: 'M3 4h18v12H3zM8 20h8M12 16v4M6 11h3l2-4 2 6 2-2h3',
  orchestrator: 'M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4',
  predictions: 'M3 3v18h18M7 15l4-5 3 3 6-7M16 6h4v4',
  remediation: 'M14.5 6.5a4 4 0 0 1 5-3.8l-2.6 2.6 1.8 1.8 2.6-2.6a4 4 0 0 1-5.3 4.8L8 17.3a2.5 2.5 0 1 1-3.5-3.5l8-8',
  deployments: 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9',
  reports: 'M6 3h8l5 5v13H6zM14 3v5h5M9 13h7M9 17h7',
  services: 'M12 3l8 3v6c0 4.5-3.3 7.7-8 9-4.7-1.3-8-4.5-8-9V6zM8.5 12l2.5 2.5 4.5-5',
  resources: 'M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4',
  environments: 'M7 18a4 4 0 0 1-.5-8 5.5 5.5 0 0 1 10.6-1.2A4.6 4.6 0 0 1 17 18z',
  logs: 'M4 6h2M4 12h2M4 18h2M9 6h11M9 12h11M9 18h11',
  menu: 'M4 7h16M4 12h16M4 17h16',
}

export default function Icon({ name }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  )
}

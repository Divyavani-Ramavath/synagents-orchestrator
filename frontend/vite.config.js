import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// Ports come from the project's single .env file (one folder up), so they are
// changed in one place. Defaults apply when the file or a key is missing.
export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, '..', ''), ...process.env }
  const frontendPort = Number(env.FRONTEND_PORT ?? 5173)
  const backend = env.BACKEND_URL ?? `http://127.0.0.1:${env.BACKEND_PORT ?? 8000}`

  // The browser calls /api/... on the dashboard's own address, and Vite passes
  // the request on to FastAPI. This way the backend needs no CORS settings.
  const proxy = { '/api': backend }

  return {
    plugins: [react()],
    // strictPort: stop with an error if the port is taken, instead of silently
    // picking another one that the README does not mention.
    server: { port: frontendPort, strictPort: true, proxy },
    preview: { port: 4173, proxy },
  }
})

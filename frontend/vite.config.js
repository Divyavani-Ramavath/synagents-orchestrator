import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The browser calls /api/... on the dashboard's own address, and Vite passes
// the request on to FastAPI. This way the backend needs no CORS settings.
const proxy = {
  '/api': process.env.BACKEND_URL ?? 'http://127.0.0.1:8000',
}

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy },
  preview: { port: 4173, proxy },
})

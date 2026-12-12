import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/auth': 'http://127.0.0.1:8000',
      '/projects': 'http://127.0.0.1:8000',
      '/requirements': 'http://127.0.0.1:8000',
      '/pipeline': 'http://127.0.0.1:8000',
      '/evaluation': 'http://127.0.0.1:8000',
      '/export': 'http://127.0.0.1:8000',
      '/meta': 'http://127.0.0.1:8000',
      '/health': 'http://127.0.0.1:8000',
    },
  },
})

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    watch: {
      // External editors can miss Windows file events, leaving transformed modules stale.
      usePolling: process.platform === 'win32',
      interval: 300
    },
    proxy: {
      '/api': 'http://127.0.0.1:8021'
    }
  }
})

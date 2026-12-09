import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': process.env.VITE_API_PROXY_TARGET || 'http://localhost:8000',
      '/health': process.env.VITE_API_PROXY_TARGET || 'http://localhost:8000',
      '/ws': { target: (process.env.VITE_API_PROXY_TARGET || 'http://localhost:8000').replace(/^http/, 'ws'), ws: true },
    },
  },
})

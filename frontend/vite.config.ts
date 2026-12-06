import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue(), {
    name: 'pgo-local-launch',
    apply: 'serve',
    transformIndexHtml() {
      const token = process.env.PGO_LAUNCH_SECRET
      return token ? [{ tag: 'meta', attrs: { name: 'pgo-launch-token', content: token }, injectTo: 'head' }] : []
    },
  }],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    headers: { 'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'same-origin' },
    proxy: { '/api': { target: 'http://127.0.0.1:8000' } },
  },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true },
})

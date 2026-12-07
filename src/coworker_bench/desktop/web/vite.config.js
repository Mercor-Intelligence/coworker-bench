import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// `npm run build` writes dist/, which `cb desktop` serves. `npm run dev` proxies /api to a running `cb desktop`.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': 'http://127.0.0.1:8870' } },
})

import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// PDF.js loads decoders by filename at runtime. Ship them with the same package
// as the worker so embedded images also work on the private home network.
function pdfDecoders() {
  const directory = join(dirname(fileURLToPath(import.meta.resolve('pdfjs-dist/package.json'))), 'wasm')
  return {
    name: 'pdf-decoders',
    generateBundle() {
      for (const name of readdirSync(directory)) {
        this.emitFile({ type: 'asset', fileName: `pdfjs/wasm/${name}`, source: readFileSync(join(directory, name)) })
      }
    },
  }
}

// `npm run build` output is served by the home server. For UI development,
// UI development uses the same home server. Enable Test mode in Settings before experimenting.
export default defineConfig({
  plugins: [react(), tailwindcss(), pdfDecoders()],
  server: {
    proxy: {
      // Preserve the browser-facing Host so the API can validate its Origin.
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false },
    },
  },
})

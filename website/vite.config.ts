import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [
    react(),
    {
      name: 'preview-prerendered-pages',
      configurePreviewServer({ config, middlewares }) {
        const dist = join(config.root, config.build.outDir)
        middlewares.use((req, _res, next) => {
          // Match the production directory indexes before Vite's SPA fallback.
          const path = req.url?.split('?')[0]
          if (path && /^\/(?:[a-z0-9-]+\/)*[a-z0-9-]+$/i.test(path) && existsSync(join(dist, path, 'index.html'))) {
            req.url = req.url?.replace(path, path + '/index.html')
          }
          next()
        })
      },
    },
  ],
})

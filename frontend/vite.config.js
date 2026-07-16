import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: Number(process.env.PORT) || 5173,
    proxy: {
      // Backend target is configurable so parallel worktrees can each run their
      // own frontend against their own backend port. Defaults to 8200.
      '/api': process.env.API_TARGET || 'http://localhost:8200',
    },
  },
})

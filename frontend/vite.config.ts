import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Proxies below run only under `vite dev`. `vite preview` and the built
  // production output do NOT carry them; a deployed Buddies needs a real
  // reverse proxy (caddy / nginx) putting both backend ports behind the
  // canonical public origin. v1 is dev-only per the local-only-until-MVP
  // workflow, so this is documented and accepted.
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:3000',
        changeOrigin: true,
      },
      '/socket.io': {
        target: 'http://localhost:3000',
        changeOrigin: true,
        ws: true,
      },
      '/session-event': { target: 'http://127.0.0.1:3001', changeOrigin: true },
      '/session': { target: 'http://127.0.0.1:3001', changeOrigin: true },
      '/tasks': { target: 'http://127.0.0.1:3001', changeOrigin: true },
      '/config': { target: 'http://127.0.0.1:3001', changeOrigin: true },
      '/onboarding': { target: 'http://127.0.0.1:3001', changeOrigin: true },
      '/autonomous-messages': { target: 'http://127.0.0.1:3001', changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
  },
});

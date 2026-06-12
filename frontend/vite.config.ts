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
      // 127.0.0.1 EXPLICITLY, never `localhost`: Node resolves localhost to
      // ::1 first, and anything squatting the wildcard v6 socket on :3000
      // (live incident 2026-06-12: Mako Market's Next dev server on
      // [::]:3000) silently hijacks every /api call — the UI then shows
      // that server's 404 page as "Request failed (404)". The backend
      // deliberately binds 127.0.0.1 only (loopback security), so the
      // proxy must speak IPv4 to reach it. The :3001 entries below were
      // already pinned; these two were the gap.
      '/api': {
        target: 'http://127.0.0.1:3000',
        changeOrigin: true,
      },
      '/socket.io': {
        target: 'http://127.0.0.1:3000',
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

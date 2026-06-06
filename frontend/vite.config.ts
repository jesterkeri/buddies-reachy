import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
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

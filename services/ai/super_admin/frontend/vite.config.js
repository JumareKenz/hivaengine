import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
// Dev server proxies /api and /health to the real backend on 8600 so `npm run dev` works without
// a separate CORS setup; production build is served by nginx directly on the same origin (see
// super-admin.hiva.chat.conf), so no proxy config is needed there.
export default defineConfig({
    plugins: [react()],
    server: {
        port: 5173,
        proxy: {
            '/api/v1/admin': 'http://127.0.0.1:8600',
            '/health': 'http://127.0.0.1:8600',
        },
    },
    build: {
        outDir: 'dist',
    },
});

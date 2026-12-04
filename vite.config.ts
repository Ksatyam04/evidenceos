import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

const loopback = '127.0.0.1';
const frontend = fileURLToPath(new URL('./frontend/', import.meta.url));
const dependencies = fileURLToPath(new URL('./node_modules/', import.meta.url));
const apiProxy = (port: number) => ({
  '/api/v1/': `http://${loopback}:${port}`,
  '^/health/(live|ready)$': `http://${loopback}:${port}`,
});

export default defineConfig({
  root: frontend,
  envDir: false,
  publicDir: false,
  plugins: [react()],
  server: {
    host: loopback, port: 5104, strictPort: true, proxy: apiProxy(8104),
    fs: { allow: [frontend, dependencies] },
  },
  preview: { host: loopback, port: 5104, strictPort: true, proxy: apiProxy(8104) },
  test: { environment: 'jsdom', include: ['src/**/*.test.tsx'] },
});

import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'X_CLOSET_');
  const target = env.X_CLOSET_API_TARGET || 'http://127.0.0.1:8010';
  const proxy = { '/api': target, '/media': target, '/healthz': target };
  return { plugins: [react()], server: { host: '127.0.0.1', proxy }, preview: { host: '127.0.0.1', proxy } };
});

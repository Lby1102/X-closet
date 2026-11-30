import { defineConfig } from '@playwright/test';

// Explicit opt-in: supply the backend/ directory of PR #1 and a Python with its dependencies.
const backend = process.env.X_CLOSET_MOCK_BACKEND;
const python = process.env.X_CLOSET_PYTHON || 'python';
const url = 'http://127.0.0.1:15173';
export default defineConfig({
  testDir: './tests',
  testIgnore: backend ? [] : ['**/pr1.spec.ts'],
  workers: 2,
  fullyParallel: true,
  reporter: 'list',
  timeout: 30_000,
  expect: { timeout: 8_000 },
  use: {
    baseURL: url,
    channel: process.env.PW_BROWSER_CHANNEL || undefined,
    viewport: { width: 1280, height: 850 },
    locale: 'zh-CN',
    trace: 'retain-on-failure',
  },
  webServer: [
    ...(backend
      ? [
          {
            command: `"${python}" -B -m app.liuboyuan.http_server --port 18010 --users u_demo`,
            cwd: backend,
            port: 18010,
            reuseExistingServer: false,
          },
        ]
      : []),
    {
      command: 'npm run dev -- --host 127.0.0.1 --port 15173 --strictPort',
      url,
      reuseExistingServer: false,
      env: {
        X_CLOSET_API_TARGET: 'http://127.0.0.1:18010',
        VITE_DEMO_USER_ID: 'u_demo',
        VITE_VISION_MODE: 'auto',
      },
    },
  ],
});

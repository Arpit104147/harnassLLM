import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  expect: {
    timeout: 20_000,
  },
  // Every test makes its own chats, so they can share one backend
  fullyParallel: true,
  workers: 3,
  projects: [
    { name: "app", grepInvert: /@speed/ },
    // How long something takes can only be told while nothing else uses the computer, so these come last and one by one
    { name: "speed", grep: /@speed/, dependencies: ["app"], workers: 1 },
  ],
  use: {
    baseURL: "http://127.0.0.1:15173",
    trace: "retain-on-failure",
    // E2E_BROWSER=/path/of/chrome takes a browser that is there already, instead of the one from `playwright install`
    launchOptions: { executablePath: process.env.E2E_BROWSER || undefined },
  },
  webServer: [
    {
      command: "../.venv/bin/python e2e/mock_backend.py",
      url: "http://127.0.0.1:18765/health",
      reuseExistingServer: false,
      timeout: 20_000,
    },
    {
      command: "npx vite --host 127.0.0.1 --port 15173 --strictPort",
      url: "http://127.0.0.1:15173",
      reuseExistingServer: false,
      timeout: 20_000,
      env: {
        VITE_DAEMON_URL: "http://127.0.0.1:18765",
        VITE_DAEMON_TOKEN: "e2e-secret-token",
      },
    },
  ],
});

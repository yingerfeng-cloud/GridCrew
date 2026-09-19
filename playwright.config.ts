import { defineConfig, devices } from "@playwright/test";

const localBrowserChannel = process.env.GRIDCREW_PLAYWRIGHT_CHANNEL;

export default defineConfig({
  testDir: "./tests/e2e",
  fullyParallel: false,
  retries: 0,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:5173",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        ...(localBrowserChannel ? { channel: localBrowserChannel } : {}),
      },
    },
  ],
  webServer: {
    command: "pnpm --filter @gridcrew/web dev",
    url: "http://127.0.0.1:5173/health",
    reuseExistingServer: true,
    timeout: 60_000,
  },
});

import { defineConfig, devices } from "@playwright/test";

const localBrowserChannel = process.env.GRIDCREW_PLAYWRIGHT_CHANNEL;
const directVite = process.env.GRIDCREW_PLAYWRIGHT_DIRECT_VITE === "true";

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
    command: directVite
      ? "apps/web/node_modules/.bin/vite apps/web --config apps/web/vite.config.ts"
      : "pnpm --filter @gridcrew/web dev",
    url: "http://127.0.0.1:5173/health",
    reuseExistingServer: true,
    timeout: 60_000,
  },
});

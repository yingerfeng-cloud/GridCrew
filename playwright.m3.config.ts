import { randomUUID } from "node:crypto";
import { defineConfig, devices } from "@playwright/test";

import { browserEndpoints } from "./tests/e2e-m3/profile.mts";

// A new private output directory for every invocation; never erase a prior run.
process.umask(0o077);

export default defineConfig({
  testDir: "./tests/e2e-m3",
  testMatch: "**/*.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  globalTimeout: 600_000,
  reporter: "list",
  outputDir: `.tools/m3-browser-${randomUUID()}`,
  preserveOutput: "always",
  use: {
    baseURL: browserEndpoints().web,
    trace: "off",
    screenshot: "off",
    video: "off",
    ...devices["Desktop Chrome"],
    ...(process.env.GRIDCREW_PLAYWRIGHT_CHANNEL
      ? { channel: process.env.GRIDCREW_PLAYWRIGHT_CHANNEL }
      : {}),
  },
  // Services must already be explicitly started by the owned runtime procedure.
  // Importing/listing/running this config never starts Vite or a backend.
});

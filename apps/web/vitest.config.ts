import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    setupFiles: ["./tests/setup.ts"],
    // AntD/jsdom interaction tests need bounded file concurrency on shared CI hosts.
    maxWorkers: 4,
  },
});

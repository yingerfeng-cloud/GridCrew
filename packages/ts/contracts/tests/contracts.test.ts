import { describe, expect, it } from "vitest";

import type { DependencyStatus } from "../src/index";

describe("contracts", () => {
  it("represents a typed dependency status", () => {
    const status: DependencyStatus = {
      name: "postgresql",
      status: "healthy",
      checked_at: "2026-09-19T00:00:00Z",
    };
    expect(status.status).toBe("healthy");
  });
});

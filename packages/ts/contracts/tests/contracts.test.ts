import { describe, expect, it } from "vitest";

import type { DependencyStatus } from "../src/index";

describe("contracts", () => {
  it("represents a typed dependency status", () => {
    const status: DependencyStatus = {
      name: "postgresql",
      status: "ok",
      latency_ms: 4.2,
      message: null,
    };
    expect(status.status).toBe("ok");
  });
});

import { describe, expect, it } from "vitest";

import type { DependencyStatus, EventEnvelope, paths } from "../src/index";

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

  it("exports event and API path types from the generated OpenAPI document", () => {
    const event: EventEnvelope = {
      event_id: "00000000-0000-4000-8000-000000000001",
      event_type: "gridcrew.platform.smoke.completed",
      event_version: 1,
      occurred_at: "2026-09-20T00:00:00Z",
      producer: "gridcrew-api",
      tenant_id: null,
      correlation_id: "correlation",
      trace_id: "00000000000000000000000000000001",
      payload: {},
    };
    const path: keyof paths = "/api/v1/system/smoke/temporal";

    expect(event.event_version).toBe(1);
    expect(path).toContain("smoke");
  });
});

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";

const healthResponse = {
  status: "ok",
  service: "gridcrew-api",
  version: "0.0.0",
  dependencies: [
    { name: "postgresql", status: "ok", latency_ms: 3.2, message: null },
    { name: "temporal", status: "ok", latency_ms: null, message: null },
    { name: "s3", status: "ok", latency_ms: 2.1, message: null },
    { name: "otel", status: "ok", latency_ms: null, message: "OTLP exporter configured" },
    { name: "worker_agent", status: "ok", latency_ms: null, message: null },
    { name: "worker_tool", status: "ok", latency_ms: null, message: null },
    { name: "worker_artifact", status: "ok", latency_ms: null, message: null },
  ],
  correlation_id: "health-correlation",
  trace_id: "health-trace",
  request_id: "health-request",
};

const systemInfo = {
  name: "GridCrew",
  release: "0.0.0",
  environment: "test",
  service: "gridcrew-api",
  smoke_endpoint_enabled: true,
};

const smokeResult = {
  workflow_id: "gridcrew-smoke-test",
  run_id: "run-test",
  request_id: "test",
  tool_activity_attempt: 2,
  database_status: "ok",
  object_store_status: "ok",
  checksum_verified: true,
  correlation_id: "smoke-correlation",
  trace_id: "smoke-trace",
  started_at: "2026-09-19T00:00:00Z",
  completed_at: "2026-09-19T00:00:01Z",
};

const currentPrincipal = {
  principal_id: "22000000-0000-4000-8000-000000000001",
  actor_type: "human",
  display_name: "Local Admin",
  selected_tenant_id: "33000000-0000-4000-8000-000000000001",
  tenants: [
    {
      tenant_id: "33000000-0000-4000-8000-000000000001",
      business_key: "local",
      name: "GridCrew Local",
    },
  ],
  csrf_token: "csrf-token",
};
const organizationId = "44000000-0000-4000-8000-000000000001";
const workspaceId = "55000000-0000-4000-8000-000000000001";

const organizationList = {
  items: [
    {
      id: organizationId,
      tenant_id: currentPrincipal.selected_tenant_id,
      business_key: "operations",
      name: "运行中心",
      parent_id: null,
      status: "active",
      version: 1,
    },
  ],
  total: 1,
  next_cursor: null,
};

const workspaceList = {
  items: [
    {
      id: workspaceId,
      tenant_id: currentPrincipal.selected_tenant_id,
      organization_id: organizationId,
      business_key: "daily",
      name: "日报空间",
      status: "active",
      version: 1,
    },
  ],
  total: 1,
  next_cursor: null,
};

const artifact = {
  id: "66000000-0000-4000-8000-000000000001",
  tenant_id: currentPrincipal.selected_tenant_id,
  organization_id: organizationId,
  workspace_id: workspaceId,
  business_key: "daily-report",
  title: "真实日报",
  status: "active",
  current_version: 1,
  version: 1,
};

function jsonResponse(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installSuccessfulApi(): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn((input: string | URL | Request) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith("/health/ready")) return Promise.resolve(jsonResponse(healthResponse));
    if (url.endsWith("/api/v1/me")) return Promise.resolve(jsonResponse(currentPrincipal));
    if (url.endsWith("/api/v1/me/authorization-scope")) {
      return Promise.resolve(
        jsonResponse({
          tenant_id: currentPrincipal.selected_tenant_id,
          action_candidates: ["artifact:read", "artifact:create_version"],
          organization_ids: [organizationId],
          workspace_ids: [workspaceId],
          policy_versions: ["policy:1"],
        }),
      );
    }
    if (url.includes("/api/v1/organizations?")) {
      return Promise.resolve(jsonResponse(organizationList));
    }
    if (url.includes("/api/v1/workspaces?")) {
      return Promise.resolve(jsonResponse(workspaceList));
    }
    if (url.includes("/api/v1/artifacts?") && !url.includes("/versions")) {
      return Promise.resolve(jsonResponse({ items: [artifact], total: 1, next_cursor: null }));
    }
    if (url.endsWith(`/api/v1/artifacts/${artifact.id}/versions`)) {
      return Promise.resolve(
        jsonResponse({
          items: [
            {
              artifact_id: artifact.id,
              version: 1,
              checksum: "a".repeat(64),
              size_bytes: 19,
              media_type: "application/json",
              storage_status: "available",
              scan_status: "not_scanned",
              created_by: currentPrincipal.principal_id,
            },
          ],
          total: 1,
        }),
      );
    }
    if (url.includes("/api/v1/evidence?")) {
      return Promise.resolve(
        jsonResponse({
          items: [
            {
              id: "77000000-0000-4000-8000-000000000001",
              tenant_id: currentPrincipal.selected_tenant_id,
              organization_id: organizationId,
              workspace_id: workspaceId,
              source_kind: "user_upload",
              source: "report.json",
              request_id: "request-1",
              service_or_model_version: "gridcrew-api:0.0.0",
              data_time: null,
              checksum: "a".repeat(64),
              verification_status: "verified",
              verification_details: {},
              schema_version: 1,
              actor_id: currentPrincipal.principal_id,
              correlation_id: "correlation",
              trace_id: "a".repeat(32),
              created_at: "2026-09-21T00:00:00Z",
            },
          ],
          total: 1,
          next_cursor: null,
        }),
      );
    }
    if (url.endsWith("/api/v1/system/info")) return Promise.resolve(jsonResponse(systemInfo));
    if (url.endsWith("/api/v1/system/smoke/temporal")) {
      return Promise.resolve(jsonResponse(smokeResult));
    }
    return Promise.resolve(jsonResponse({}, 404));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("App", () => {
  beforeEach(() => {
    window.history.pushState({}, "", "/health");
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders live dependency status returned by the API", async () => {
    const fetchMock = installSuccessfulApi();
    render(<App />);

    expect(await screen.findByRole("heading", { name: "平台健康工作台" })).toBeInTheDocument();
    expect(await screen.findByText("PostgreSQL")).toBeInTheDocument();
    expect(screen.getByText("Agent Worker")).toBeInTheDocument();
    expect(screen.getByText(/health-trace/)).toBeInTheDocument();
    expect(screen.getByText("尚未在此浏览器运行烟雾测试")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/health/ready",
      expect.any(Object),
    );
  });

  it("runs a real smoke request and displays its receipt", async () => {
    installSuccessfulApi();
    render(<App />);

    const smokeButton = await screen.findByRole("button", { name: "运行平台烟雾测试" });
    await waitFor(() => expect(smokeButton).toBeEnabled());
    fireEvent.click(smokeButton);

    expect(await screen.findByText("gridcrew-smoke-test")).toBeInTheDocument();
    expect(screen.getByText("run-test")).toBeInTheDocument();
    expect(screen.getByText("smoke-trace")).toBeInTheDocument();
  });

  it("shows a retry state when the API is unavailable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.reject(new Error("network down"))),
    );
    render(<App />);

    expect(await screen.findByText("平台状态加载失败")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重\s*试/ })).toBeInTheDocument();
  });

  it("renders the M0-specific not found page", async () => {
    installSuccessfulApi();
    window.history.pushState({}, "", "/not-a-page");
    render(<App />);

    await waitFor(() => expect(screen.getByText("页面不存在")).toBeInTheDocument());
    expect(screen.getByText("当前 M1 提供身份入口与平台健康工作台。")).toBeInTheDocument();
  });

  it("shows the authenticated principal and database-backed tenant", async () => {
    installSuccessfulApi();
    window.history.pushState({}, "", "/account");
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Local Admin" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "当前租户" })).toBeInTheDocument();
    expect(screen.getByText("GridCrew Local")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "退出登录" })).toBeInTheDocument();
    expect(await screen.findByText("运行中心")).toBeInTheDocument();
    expect(screen.getByText("日报空间")).toBeInTheDocument();
    expect(screen.getByText("真实日报 · daily-report")).toBeInTheDocument();
    expect(screen.getByText(/report.json/)).toBeInTheDocument();
  });
});

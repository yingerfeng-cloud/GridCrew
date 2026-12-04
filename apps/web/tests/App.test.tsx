import { focusManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
const taskId = "88000000-0000-4000-8000-000000000001";
const createdTaskId = "88000000-0000-4000-8000-000000000002";
const releaseId = "ee000000-0000-4000-8000-000000000001";
const approvalId = "99000000-0000-4000-8000-000000000001";
const scheduleId = "aa000000-0000-4000-8000-000000000001";
const scheduleCommandId = "bb000000-0000-4000-8000-000000000001";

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

function installSuccessfulApi(options: { pendingInput?: boolean } = {}): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn((input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith("/api/v1/tasks") && init?.method === "POST") {
      return Promise.resolve(
        jsonResponse(
          {
            id: createdTaskId,
            business_key: "browser-file-check",
            goal: "核验真实文件",
            dispatch_status: "pending",
            execution: null,
            deliverables: [],
          },
          202,
        ),
      );
    }
    if (
      url.endsWith(`/api/v1/tasks/${taskId}/input-requests/1/revisions`) &&
      init?.method === "POST"
    ) {
      if (typeof init.body !== "string") throw new Error("Input revision body must be JSON");
      const body = JSON.parse(init.body) as { command_id: string };
      return Promise.resolve(
        jsonResponse(
          {
            tenant_id: currentPrincipal.selected_tenant_id,
            task_id: taskId,
            command_id: body.command_id,
            command_type: "provide_input",
            target_input_round: 1,
            target_approval_round: null,
            phase: "persisted",
            result_code: null,
            result_summary: {},
            run_id: "run-test",
            run_generation: 1,
            accepted_at: null,
            completed_at: null,
            receipt_sequence: 1,
          },
          202,
        ),
      );
    }
    if (
      url.endsWith(`/api/v1/approvals/${approvalId}/rounds/1/decisions`) &&
      init?.method === "POST"
    ) {
      if (typeof init.body !== "string") throw new Error("Approval body must be JSON");
      const body = JSON.parse(init.body) as { command_id: string };
      return Promise.resolve(
        jsonResponse(
          {
            tenant_id: currentPrincipal.selected_tenant_id,
            task_id: taskId,
            command_id: body.command_id,
            command_type: "approval_decide",
            target_input_round: null,
            target_approval_round: 1,
            phase: "persisted",
            result_code: null,
            result_summary: {},
            run_id: "run-test",
            run_generation: 1,
            accepted_at: null,
            completed_at: null,
            receipt_sequence: 1,
          },
          202,
        ),
      );
    }
    if (url.includes(`/api/v1/tasks/${taskId}/commands/`) && url.endsWith("/receipt")) {
      return Promise.resolve(
        jsonResponse({
          phase: "completed",
          result_code: "approved",
          result_summary: { decision: "approved" },
        }),
      );
    }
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
    if (url.endsWith("/api/v1/employee-releases?limit=100")) {
      return Promise.resolve(
        jsonResponse({
          items: [
            {
              id: releaseId,
              employee_id: "dd000000-0000-4000-8000-000000000001",
              release_version: 1,
              status: "executable",
            },
          ],
          total: 1,
          next_cursor: null,
        }),
      );
    }
    if (url.includes("/api/v1/tasks?")) {
      return Promise.resolve(
        jsonResponse({
          items: [{ id: taskId, business_key: "inspection-1", goal: "核验文件" }],
          total: 1,
          next_cursor: null,
        }),
      );
    }
    if (url.endsWith(`/api/v1/tasks/${taskId}/input-requests`)) {
      return Promise.resolve(
        jsonResponse({
          items: options.pendingInput
            ? [
                {
                  id: "aa000000-0000-4000-8000-000000000001",
                  task_id: taskId,
                  round: 1,
                  schema: { type: "object" },
                  assignee_principal_id: currentPrincipal.principal_id,
                  deadline_at: "2026-09-25T00:00:00Z",
                  close_reason: null,
                  closed_at: null,
                  revisions: [],
                },
              ]
            : [],
        }),
      );
    }
    if (url.endsWith("/api/v1/approvals")) {
      return Promise.resolve(
        jsonResponse({
          items: [
            {
              id: approvalId,
              task_id: taskId,
              approval_type: "task_result",
              rounds: [
                {
                  round: 1,
                  target_action: "task:deliver_result",
                  subject_digest: "a".repeat(64),
                  risk_level: "high",
                  approver_principal_id: currentPrincipal.principal_id,
                  escalation_principal_id: null,
                  deadline_at: "2026-09-25T00:00:00Z",
                  status_view: "pending",
                  decision: null,
                },
              ],
            },
          ],
        }),
      );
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

  it("returns to the employee workspace from an unknown page", async () => {
    installSuccessfulApi();
    window.history.pushState({}, "", "/not-a-page");
    render(<App />);

    await waitFor(() => expect(screen.getByText("页面不存在")).toBeInTheDocument());
    expect(screen.getByText("请返回员工工作台或检查访问地址。")).toBeInTheDocument();
  });

  it("shows the authenticated principal and database-backed tenant", async () => {
    const fetchMock = installSuccessfulApi();
    window.history.pushState({}, "", "/account?view=operations");
    render(<App />);

    expect(await screen.findByText("Local Admin")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "当前租户" })).toBeInTheDocument();
    expect(screen.getByText("GridCrew Local")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "退出登录" })).toBeInTheDocument();
    expect(await screen.findByText("运行中心")).toBeInTheDocument();
    expect(screen.getByText("日报空间")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "成果与证据" }));
    expect(await screen.findByText("真实日报 · daily-report")).toBeInTheDocument();
    expect(screen.getByText(/report.json/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "任务与审批" }));
    expect(await screen.findByText("任务补参与审批")).toBeInTheDocument();
    expect(await screen.findByText(`任务 ${taskId} · 第 1 轮`)).toBeInTheDocument();
    expect(screen.queryByText(/命令被接收不代表业务已完成/)).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.every(
        ([, init]) => (init as RequestInit | undefined)?.method !== "POST",
      ),
    ).toBe(true);
  });

  it("submits a human approval with CSRF and displays a separate final receipt", async () => {
    const fetchMock = installSuccessfulApi();
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);

    expect(await screen.findByText(`任务 ${taskId} · 第 1 轮`)).toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "审批原因" }), {
      target: { value: "已核对来源和摘要" },
    });
    fireEvent.click(screen.getByRole("button", { name: "提交审批命令" }));

    expect(await screen.findByText("最近命令回执")).toBeInTheDocument();
    expect(await screen.findByText("approved")).toBeInTheDocument();
    const approvalCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith(`/api/v1/approvals/${approvalId}/rounds/1/decisions`) &&
        (init as RequestInit | undefined)?.method === "POST",
    );
    expect(approvalCall).toBeDefined();
    expect(approvalCall?.[1]).toMatchObject({
      headers: { "X-CSRF-Token": "csrf-token" },
    });
  });

  it("refreshes the session on a quick return to the page and preserves unsaved input", async () => {
    const successful = installSuccessfulApi() as unknown as (
      input: string | URL | Request,
      init?: RequestInit,
    ) => Promise<Response>;
    let sessionReads = 0;
    const fetchMock = vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.endsWith("/api/v1/me")) {
        sessionReads++;
        return Promise.resolve(
          jsonResponse({ ...currentPrincipal, csrf_token: `csrf-page-${sessionReads}` }),
        );
      }
      return successful(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);
    await screen.findByText(`任务 ${taskId} · 第 1 轮`);
    const reason = screen.getByRole("textbox", { name: "审批原因" });
    fireEvent.change(reason, { target: { value: "切回页面后保留这份未提交的意见" } });
    expect(sessionReads).toBe(1);
    try {
      act(() => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
      });
      await waitFor(() => expect(sessionReads).toBe(2));
      expect(reason).toHaveValue("切回页面后保留这份未提交的意见");
      fireEvent.click(screen.getByRole("button", { name: "提交审批命令" }));
      await screen.findByText("最近命令回执");
      const writes = fetchMock.mock.calls.filter(
        ([input, init]) =>
          typeof input === "string" &&
          input.endsWith(`/api/v1/approvals/${approvalId}/rounds/1/decisions`) &&
          init?.method === "POST",
      );
      expect(writes).toHaveLength(1);
      expect(writes[0]?.[1]).toMatchObject({
        headers: { "X-CSRF-Token": "csrf-page-2" },
      });
    } finally {
      focusManager.setFocused(undefined);
    }
  });

  it("submits a pending input revision with CSRF and keeps its receipt separate", async () => {
    const fetchMock = installSuccessfulApi({ pendingInput: true });
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);

    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "选择任务" }));
    fireEvent.click(await screen.findByText("inspection-1 · 核验文件"));
    fireEvent.change(await screen.findByRole("textbox", { name: "补充说明" }), {
      target: { value: "现场复核完成" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "补充原因" }), {
      target: { value: "第一轮审批要求补充" },
    });
    fireEvent.click(screen.getByRole("button", { name: "提交补参命令" }));

    expect(await screen.findByText("最近命令回执")).toBeInTheDocument();
    const inputCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith(`/api/v1/tasks/${taskId}/input-requests/1/revisions`) &&
        (init as RequestInit | undefined)?.method === "POST",
    );
    expect(inputCall).toBeDefined();
    expect(inputCall?.[1]).toMatchObject({
      headers: { "X-CSRF-Token": "csrf-token" },
    });
    expect(JSON.parse((inputCall?.[1] as RequestInit).body as string)).toMatchObject({
      values: { review_context: "现场复核完成" },
      reason: "第一轮审批要求补充",
    });
  });

  it("creates a real task request with a fixed file checksum and stable request key", async () => {
    const fetchMock = installSuccessfulApi();
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);

    expect(await screen.findByRole("heading", { name: "正式任务执行" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "任务标识" }), {
      target: { value: "browser-file-check" },
    });
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "任务空间" }));
    fireEvent.click((await screen.findAllByText("日报空间")).at(-1) as HTMLElement);
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "员工运行快照" }));
    fireEvent.click(await screen.findByText(/dd000000.*v1/));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "任务输入成果" }));
    fireEvent.click((await screen.findAllByText("真实日报 · daily-report")).at(-1) as HTMLElement);
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "任务输入版本" }));
    fireEvent.click(await screen.findByText(/版本 1 · a{12}/));
    fireEvent.change(screen.getByRole("textbox", { name: "任务目标" }), {
      target: { value: "核验真实文件" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "发起原因" }), {
      target: { value: "日常验收" },
    });
    fireEvent.click(screen.getByRole("button", { name: "提交任务请求" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([input, init]) =>
            String(input).endsWith("/api/v1/tasks") &&
            (init as RequestInit | undefined)?.method === "POST",
        ),
      ).toBe(true),
    );
    const creation = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith("/api/v1/tasks") &&
        (init as RequestInit | undefined)?.method === "POST",
    );
    if (!creation) throw new Error("Expected an actual task creation request");
    const headers = (creation[1] as RequestInit).headers as Record<string, string>;
    expect(headers["X-CSRF-Token"]).toBe("csrf-token");
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(JSON.parse((creation[1] as RequestInit).body as string)).toMatchObject({
      business_key: "browser-file-check",
      workspace_id: workspaceId,
      employee_release_id: releaseId,
      artifact_id: artifact.id,
      artifact_version: 1,
      expected_checksum: "a".repeat(64),
      require_approval: false,
    });
    expect(await screen.findByText("任务请求已保存；请查看下方递送和执行状态")).toBeInTheDocument();
    expect(screen.queryByText("任务已完成")).not.toBeInTheDocument();
  });

  it.each(["available", "unavailable", "closed"])(
    "distinguishes the durable projection from the %s live query",
    async (queryStatus) => {
      const successfulFetch = installSuccessfulApi() as unknown as (
        input: string | URL | Request,
        init?: RequestInit,
      ) => Promise<Response>;
      const observedAt = "2026-10-01T02:00:00Z";
      vi.stubGlobal(
        "fetch",
        vi.fn((input: string | URL | Request, init?: RequestInit) => {
          const url =
            typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
          if (url.endsWith(`/api/v1/tasks/${taskId}`)) {
            return Promise.resolve(
              jsonResponse({
                id: taskId,
                dispatch_status: "acknowledged",
                execution: {
                  state: "validated",
                  chain_sequence: 3,
                  observed_at: observedAt,
                  sync_status: "current",
                },
                deliverables: [],
              }),
            );
          }
          if (url.endsWith(`/api/v1/tasks/${taskId}/execution`)) {
            return Promise.resolve(
              jsonResponse({
                current_run_id: "original-run",
                runs: [{ run_generation: 1, run_id: "original-run", close_status: null }],
                query_status: queryStatus,
                live_phase: queryStatus === "available" ? "waiting_approval" : null,
                query_observed_at: queryStatus === "closed" ? null : observedAt,
              }),
            );
          }
          return successfulFetch(input, init);
        }),
      );
      window.history.pushState({}, "", "/account?view=tasks");
      render(<App />);
      const taskSearch = await screen.findByRole("combobox", { name: "查看正式任务" });
      fireEvent.mouseDown(taskSearch);
      fireEvent.change(taskSearch, { target: { value: "inspection-1" } });
      fireEvent.click(
        (await screen.findAllByText("inspection-1 · 核验文件")).at(-1) as HTMLElement,
      );
      expect(await screen.findByText("validated", { exact: true })).toBeInTheDocument();
      expect(screen.getByText("持久化执行状态")).toBeInTheDocument();
      expect(
        await screen.findByText(
          queryStatus === "available"
            ? "waiting_approval"
            : queryStatus === "closed"
              ? "原 Run 已关闭，不再查询"
              : "实时查询不可用；持久化状态不代表当前等待阶段",
        ),
      ).toBeInTheDocument();
      expect(screen.getByText("Temporal Query（只读）")).toBeInTheDocument();
      expect(screen.getByText(/original-run · 关闭状态尚未核验/)).toBeInTheDocument();
    },
  );

  it.each([
    ["agent_result", taskId, "verified", "b", "交付证据已核验并关联到此任务"],
    ["agent_result", createdTaskId, "verified", "a", "Evidence 与任务交付引用不一致"],
    ["agent_result", taskId, "unverified", "a", "Evidence 与任务交付引用不一致"],
    ["verification_result", taskId, "verified", "a", "Evidence 与交付摘要及核验状态一致"],
    ["verification_result", taskId, "verified", "b", "Evidence 与任务交付引用不一致"],
  ])(
    "checks %s evidence for %s (%s, digest %s)",
    async (relation, owner, status, digest, message) => {
      installSuccessfulApi();
      const previous = globalThis.fetch;
      const evidenceId = "99000000-0000-4000-8000-000000000009";
      let taskListReads = 0;
      const scope = {
        tenant_id: currentPrincipal.selected_tenant_id,
        organization_id: organizationId,
        workspace_id: workspaceId,
      };
      vi.stubGlobal("fetch", (input: string | URL | Request, init?: RequestInit) => {
        const url = input instanceof Request ? input.url : String(input);
        if (new URL(url).pathname === "/api/v1/tasks") taskListReads++;
        if (url.endsWith(`/api/v1/tasks/${taskId}`)) {
          return Promise.resolve(
            jsonResponse({
              ...scope,
              id: taskId,
              execution: null,
              dispatch_status: "acknowledged",
              deliverables: [
                {
                  artifact_id: artifact.id,
                  artifact_version: 1,
                  checksum: "a".repeat(64),
                  evidence_id: evidenceId,
                  relation_type: relation,
                  delivery_status: "delivered",
                },
              ],
            }),
          );
        }
        if (url.endsWith(`/api/v1/evidence/${evidenceId}`)) {
          return Promise.resolve(
            jsonResponse({
              ...scope,
              id: evidenceId,
              checksum: digest.repeat(64),
              verification_status: status,
              source_kind:
                relation === "agent_result" ? "task_agent_delivery_v1" : "file_verification",
              verification_details: { profile: "gridcrew.task.agent.delivery.v1", task_id: owner },
            }),
          );
        }
        return previous(input, init);
      });
      window.history.pushState({}, "", "/account?view=tasks");
      render(<App />);
      fireEvent.change(await screen.findByRole("textbox", { name: "按 ID 查找任务" }), {
        target: { value: taskId },
      });
      fireEvent.click(screen.getByRole("button", { name: "按 ID 查询" }));
      fireEvent.click(await screen.findByRole("button", { name: "查看证据" }));
      expect(await screen.findByText(message)).toBeVisible();
      expect(taskListReads).toBe(0);
    },
  );

  it("loads the next authorized task page and searches records beyond the first page", async () => {
    const successfulFetch = installSuccessfulApi() as unknown as (
      input: string | URL | Request,
      init?: RequestInit,
    ) => Promise<Response>;
    const cursor = "next+/=page";
    const fetchMock = vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes("/api/v1/tasks?")) {
        const next = new URL(url).searchParams.get("cursor") === cursor;
        return Promise.resolve(
          jsonResponse({
            items: [
              {
                id: next ? taskId : createdTaskId,
                business_key: next ? "sandbox-later" : "older-task",
                goal: "只读核对",
              },
            ],
            total: 2,
            next_cursor: next ? null : cursor,
          }),
        );
      }
      if (url.endsWith(`/api/v1/tasks/${taskId}`)) {
        return Promise.resolve(
          jsonResponse({
            id: taskId,
            dispatch_status: "acknowledged",
            execution: null,
            deliverables: [],
          }),
        );
      }
      if (url.includes(`/api/v1/tasks/${taskId}/timeline?`)) {
        return Promise.resolve(jsonResponse({ items: [], total: 0, next_cursor: null }));
      }
      if (url.endsWith(`/api/v1/tasks/${createdTaskId}`)) {
        return Promise.resolve(
          jsonResponse(
            { error: { code: "GC-AUTH-FORBIDDEN", message: "当前账号无权读取该任务" } },
            403,
          ),
        );
      }
      return successfulFetch(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);

    const search = await screen.findByRole("combobox", { name: "查看正式任务" });
    fireEvent.mouseDown(search);
    await screen.findByText("older-task · 只读核对");
    fireEvent.keyDown(search, { key: "Escape", keyCode: 27 });
    fireEvent.click(await screen.findByRole("button", { name: "加载更多可见任务" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "加载更多可见任务" })).not.toBeInTheDocument(),
    );
    fireEvent.mouseDown(search);
    fireEvent.change(search, { target: { value: "sandbox-later" } });
    fireEvent.click((await screen.findAllByText("sandbox-later · 只读核对")).at(-1) as HTMLElement);
    expect(await screen.findByText(taskId, { exact: true })).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([input]) =>
        (typeof input === "string"
          ? input
          : input instanceof URL
            ? input.href
            : input.url
        ).includes("cursor=next%2B%2F%3Dpage"),
      ),
    ).toBe(true);
    expect(screen.getByRole("button", { name: "按 ID 查询" })).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox", { name: "按 ID 查找任务" }), {
      target: { value: createdTaskId },
    });
    fireEvent.click(screen.getByRole("button", { name: "按 ID 查询" }));
    expect(await screen.findByText("当前账号无权读取该任务")).toBeInTheDocument();
    expect(screen.queryByText("持久化执行状态", { exact: true })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.every(([, init]) => init?.method !== "POST")).toBe(true);
    expect(screen.queryByText("任务已完成")).not.toBeInTheDocument();
  });

  it("queries and retries an uncertain approval using the original command ID", async () => {
    const successfulFetch = installSuccessfulApi() as unknown as (
      input: string | URL | Request,
      init?: RequestInit,
    ) => Promise<Response>;
    const approvalBodies: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string | URL | Request, init?: RequestInit) => {
        const url =
          typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        if (
          url.endsWith(`/api/v1/approvals/${approvalId}/rounds/1/decisions`) &&
          init?.method === "POST"
        ) {
          if (typeof init.body !== "string") throw new Error("Approval body must be JSON");
          approvalBodies.push(init.body);
          if (approvalBodies.length === 1) return Promise.reject(new Error("reply lost"));
        }
        if (
          url.includes(`/api/v1/tasks/${taskId}/commands/`) &&
          url.endsWith("/receipt") &&
          approvalBodies.length < 2
        ) {
          return Promise.resolve(jsonResponse({}, 404));
        }
        return successfulFetch(input, init);
      }),
    );
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);

    expect(await screen.findByText(`任务 ${taskId} · 第 1 轮`)).toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "审批原因" }), {
      target: { value: "已核对来源和摘要" },
    });
    fireEvent.click(screen.getByRole("button", { name: "提交审批命令" }));
    const retry = await screen.findByRole("button", { name: "用原命令 ID 重试审批" });
    expect(screen.getByRole("button", { name: "提交审批命令" })).toBeDisabled();
    fireEvent.click(screen.getByRole("link", { name: "成果与证据" }));
    expect(screen.queryByRole("button", { name: "用原命令 ID 重试审批" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "任务与审批" }));
    expect(screen.getByRole("button", { name: "用原命令 ID 重试审批" })).toBe(retry);
    expect(approvalBodies).toHaveLength(1);
    fireEvent.click(retry);
    await waitFor(() => expect(approvalBodies).toHaveLength(2));
    const [firstBody, retriedBody] = approvalBodies;
    if (!firstBody || !retriedBody) throw new Error("Expected two approval requests");
    expect(JSON.parse(firstBody)).toEqual(JSON.parse(retriedBody));
    expect(await screen.findByText("approved")).toBeInTheDocument();
  });

  it("reads live Schedule drift and submits a versioned manual control", async () => {
    const successfulFetch = installSuccessfulApi() as unknown as (
      input: string | URL | Request,
      init?: RequestInit,
    ) => Promise<Response>;
    const schedule = {
      id: scheduleId,
      business_key: "daily-check",
      status: "paused",
      version: 3,
      current_revision: { task_template: { goal: "核验成果" } },
    };
    const fetchMock = vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.endsWith("/api/v1/me/authorization-scope")) {
        return Promise.resolve(
          jsonResponse({
            tenant_id: currentPrincipal.selected_tenant_id,
            action_candidates: ["schedule:read", "schedule:trigger"],
            organization_ids: [organizationId],
            workspace_ids: [workspaceId],
            policy_versions: ["policy:1"],
          }),
        );
      }
      if (url.endsWith("/api/v1/schedules?limit=100")) {
        return Promise.resolve(jsonResponse({ items: [schedule], total: 1, next_cursor: null }));
      }
      if (url.endsWith(`/api/v1/schedules/${scheduleId}/sync`)) {
        return Promise.resolve(
          jsonResponse({
            schedule_id: scheduleId,
            status: "drifted",
            binding_status: "paused",
            temporal_status: "enabled",
            binding_revision: 2,
            temporal_revision: 2,
            observed_at: "2026-09-24T15:00:00Z",
            differences: ["state"],
          }),
        );
      }
      if (url.endsWith(`/api/v1/schedules/${scheduleId}/runs?limit=100`)) {
        return Promise.resolve(jsonResponse({ items: [], total: 0, next_cursor: null }));
      }
      if (url.endsWith(`/api/v1/schedules/${scheduleId}/trigger`) && init?.method === "POST") {
        return Promise.resolve(
          jsonResponse(
            {
              schedule_id: scheduleId,
              command_id: scheduleCommandId,
              operation: "trigger",
              status: "pending",
              requested_version: 3,
              temporal_request_id: scheduleCommandId,
            },
            202,
          ),
        );
      }
      if (url.endsWith(`/api/v1/schedules/${scheduleId}/control-receipts/${scheduleCommandId}`)) {
        return Promise.resolve(
          jsonResponse({
            schedule_id: scheduleId,
            command_id: scheduleCommandId,
            operation: "trigger",
            status: "acknowledged",
            requested_version: 3,
            temporal_request_id: scheduleCommandId,
          }),
        );
      }
      if (url.endsWith(`/api/v1/schedules/${scheduleId}`)) {
        return Promise.resolve(jsonResponse(schedule));
      }
      return successfulFetch(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);
    window.history.pushState({}, "", "/account?view=tasks");
    render(<App />);

    expect(await screen.findByRole("heading", { name: "定时计划" })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "daily-check" }));
    expect(await screen.findByText("配置差异：state")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "删除计划" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "控制操作原因" }), {
      target: { value: "人工核验一次" },
    });
    fireEvent.click(screen.getByRole("button", { name: "手动运行一次" }));
    await waitFor(() => expect(screen.getByText(/控制回执/)).toBeInTheDocument());
    const triggerCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        (typeof input === "string"
          ? input
          : input instanceof URL
            ? input.href
            : input.url
        ).endsWith(`/api/v1/schedules/${scheduleId}/trigger`) && init?.method === "POST",
    );
    expect(triggerCall).toBeDefined();
    const headers = triggerCall?.[1]?.headers as Record<string, string> | undefined;
    expect(headers?.["X-CSRF-Token"]).toBe("csrf-token");
    expect(headers?.["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(JSON.parse((triggerCall?.[1] as RequestInit).body as string)).toEqual({
      expected_version: 3,
      reason: "人工核验一次",
    });
  });
});

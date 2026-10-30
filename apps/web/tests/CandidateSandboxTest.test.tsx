// JSDOM/HTTP software checks; these do not claim browser or real-model acceptance.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { CandidateSandboxTest } from "../src/CandidateSandboxTest";
import { readSandboxRecovery, sandboxScope } from "../src/sandboxTaskRecovery";
import { installEvaluationBrowser } from "./fixtures/evaluationBrowser";
import { sandboxJson as json, sandboxVectors } from "./sandboxTestVectors";

const actions = [
  "evaluation:read",
  "workspace:read",
  "employee_assembly:read",
  "employee_release:read",
  "task:read",
  "evaluation:run",
  "task:create",
];
let restore: () => void;
function clearSandbox() {
  for (let i = localStorage.length - 1; i >= 0; i--) {
    const key = localStorage.key(i);
    if (key?.startsWith("gridcrew.m3.sandbox-start.v1:")) localStorage.removeItem(key);
  }
}
beforeEach(() => {
  restore = installEvaluationBrowser();
  clearSandbox();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  clearSandbox();
  restore();
});
function mount(f = sandboxVectors(), grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    ...render(
      <QueryClientProvider client={client}>
        <CandidateSandboxTest principal={f.principal} candidate={f.candidate} actions={grants} />
      </QueryClientProvider>,
    ),
    client,
  };
}
async function choose(name: string, label: string) {
  fireEvent.mouseDown(await screen.findByRole("combobox", { name }));
  fireEvent.click((await screen.findAllByText(label)).at(-1)!);
}
async function selectCase(f: ReturnType<typeof sandboxVectors>) {
  await choose("单次测试数据集", `${f.dataset.name} · ${f.dataset.business_key}`);
  await choose("单次测试案例", f.payload.case_id);
  fireEvent.change(screen.getByRole("textbox", { name: "单次测试说明" }), {
    target: { value: f.payload.reason },
  });
}
function install(
  f: ReturnType<typeof sandboxVectors>,
  extra?: (url: string, init?: RequestInit) => Response | undefined,
) {
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    const result = extra?.(url, init);
    if (result) return result;
    if (url.includes("/evaluation-datasets?")) return json({ items: [f.dataset], has_more: false });
    if (url.includes(`/evaluation-datasets/${f.dataset.id}/versions/`)) return json(f.fixed);
    if (url.endsWith("/sandbox-tasks"))
      return json(f.receipt, 202, { Location: `/api/v1/tasks/${f.task.id}` });
    if (url.endsWith(`/tasks/${f.task.id}`)) return json(f.task);
    if (url.includes("/model-calls?"))
      return json({
        tenant_id: f.task.tenant_id,
        task_id: f.task.id,
        items: [],
        next_cursor: null,
      });
    if (url.includes("/timeline?")) return json({ items: [], next_cursor: null });
    throw new Error(`Unexpected declared software request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

it("does not read or create sandbox metadata without the required read actions", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  mount(
    sandboxVectors(),
    actions.filter((a) => a !== "task:read"),
  );
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByText("单次候选沙箱测试")).not.toBeInTheDocument();
});

it("distinguishes identically named readable datasets by business key and submits the selected fixed case", async () => {
  const f = sandboxVectors();
  const manifest = f.fixed.snapshot.request_manifest!;
  if ("source_requests" in manifest) {
    throw new Error("This software fixture requires the original request manifest");
  }
  manifest.cases = [{ ...manifest.cases[0]!, case_id: "source_cite-N01" }, ...manifest.cases];
  const other = {
    ...f.dataset,
    id: "55555555-5555-4555-8555-555555555555",
    business_key: "software-other-dataset",
  };
  const fetch = install(f, (url) =>
    url.includes("/evaluation-datasets?")
      ? json({ items: [other, f.dataset], has_more: false })
      : undefined,
  );
  mount(f);
  const select = await screen.findByRole("combobox", { name: "单次测试数据集" });
  fireEvent.mouseDown(select);
  await screen.findByText(`${other.name} · ${other.business_key}`);
  fireEvent.change(select, { target: { value: f.dataset.business_key } });
  await waitFor(() =>
    expect(screen.queryByText(`${other.name} · ${other.business_key}`)).not.toBeInTheDocument(),
  );
  fireEvent.click(
    (await screen.findAllByText(`${f.dataset.name} · ${f.dataset.business_key}`)).at(-1)!,
  );
  const caseSelect = await screen.findByRole("combobox", { name: "单次测试案例" });
  fireEvent.mouseDown(caseSelect);
  await screen.findAllByText("source_cite-N01");
  fireEvent.change(caseSelect, { target: { value: f.payload.case_id } });
  await waitFor(() => expect(screen.queryByText("source_cite-N01")).not.toBeInTheDocument());
  fireEvent.click((await screen.findAllByText(f.payload.case_id)).at(-1)!);
  fireEvent.change(screen.getByRole("textbox", { name: "单次测试说明" }), {
    target: { value: f.payload.reason },
  });
  expect(screen.getByRole("textbox", { name: "共享测试批次" })).toHaveValue("sandbox-manual");
  fireEvent.click(screen.getByRole("button", { name: "运行单次真实测试" }));
  await screen.findByText("单次沙箱 Task 已登记");
  await screen.findByText("此任务尚无已登记的模型调用");
  expect(screen.getByText("单次测试不计入发布资格")).toBeInTheDocument();
  expect(screen.getByText("尚未观测到执行")).toBeInTheDocument();
  const posts = fetch.mock.calls.filter(
    ([url, init]) => url.endsWith("/sandbox-tasks") && init?.method === "POST",
  );
  expect(posts).toHaveLength(1);
  expect(fetch.mock.calls.some(([url]) => url.includes("/evaluation-datasets?limit=50"))).toBe(
    true,
  );
  expect(JSON.parse(posts[0]![1]!.body as string)).toEqual(f.payload);
  expect(
    fetch.mock.calls.some(
      ([url]) => url.includes("/evaluation-runs") || url.includes("/publication-requests"),
    ),
  ).toBe(false);
  expect(screen.getByRole("combobox", { name: "单次测试数据集" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "查询原单次测试" }));
  await waitFor(() =>
    expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1),
  );
});

it("requires a v2 request manifest instead of deriving cases from old fixture names", async () => {
  const f = sandboxVectors();
  f.fixed.snapshot.schema_version = 1;
  f.fixed.snapshot.request_manifest = null;
  const fetch = install(f);
  mount(f);
  await choose("单次测试数据集", `${f.dataset.name} · ${f.dataset.business_key}`);
  await screen.findByText("此版本没有可选的固定案例请求");
  expect(screen.getByRole("button", { name: "运行单次真实测试" })).toBeDisabled();
  expect(screen.getByRole("combobox", { name: "单次测试案例" })).toBeDisabled();
  expect(fetch.mock.calls.every(([, init]) => init?.method !== "POST")).toBe(true);
});

it("keeps the shared budget batch when explicitly preparing another single test", async () => {
  const f = sandboxVectors();
  install(f);
  mount(f);
  await selectCase(f);
  fireEvent.change(screen.getByRole("textbox", { name: "共享测试批次" }), {
    target: { value: "shared-repair-batch" },
  });
  fireEvent.click(screen.getByRole("button", { name: "运行单次真实测试" }));
  await screen.findByText("单次沙箱 Task 已登记");
  fireEvent.click(screen.getByRole("button", { name: "准备下一次单次测试" }));
  await screen.findByRole("button", { name: "运行单次真实测试" });
  expect(screen.getByRole("textbox", { name: "共享测试批次" })).toHaveValue("shared-repair-batch");
});

it("shows current native failure details and preserves the saved request across a remount", async () => {
  const f = sandboxVectors();
  f.task.execution = {
    state: "failed",
    detail_code: "agent_validation_failed",
    chain_sequence: 3,
    namespace: "software",
    observed_at: "2026-10-29T00:01:00Z",
    progress: 0,
    run_generation: 1,
    run_id: "software-run",
    run_sequence: 3,
    source: "temporal_history",
    sync_status: "current",
    synchronized_at: "2026-10-29T00:01:00Z",
    workflow_id: "software-workflow",
  };
  const fetch = install(f, (url) =>
    url.endsWith("/execution")
      ? json({
          task_id: f.task.id,
          query_status: "closed",
          runs: [{ run_generation: 1, run_id: "software-run", close_status: "failed" }],
        })
      : undefined,
  );
  const first = mount(f);
  await selectCase(f);
  fireEvent.click(screen.getByRole("button", { name: "运行单次真实测试" }));
  await screen.findByText("agent_validation_failed");
  await screen.findByText(/原 Run 已关闭/);
  expect(readSandboxRecovery(sandboxScope(f.principal, f.candidate))?.taskId).toBe(f.task.id);
  first.unmount();
  mount(f);
  await screen.findByText("已保留原单次测试请求");
  await screen.findByText("agent_validation_failed");
  fireEvent.click(screen.getByRole("button", { name: "查询原单次测试" }));
  await waitFor(() =>
    expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1),
  );
});

it("reuses checked optional human assignment and never treats that check as approval", async () => {
  const f = sandboxVectors();
  const human = { approver_principal_id: "44444444-4444-4444-8444-444444444444" };
  const fetch = install(f, (url) => {
    if (url.includes("/users?"))
      return json({
        items: [
          {
            id: human.approver_principal_id,
            actor_type: "human",
            status: "active",
            membership_status: "active",
            display_name: "独立合成审批人",
          },
        ],
        next_cursor: null,
      });
    if (url.endsWith("/approval-assignments/check"))
      return json({
        tenant_id: f.principal.selected_tenant_id,
        release_id: f.candidate.release_id,
        candidate_checksum: f.candidate.checksum,
        workspace_id: f.candidate.evaluation_workspace_id,
        evaluation_context_id: f.candidate.evaluation_context_id,
        execution_principal_id: f.candidate.evaluation_principal_id,
        human_approval: human,
        status: "eligible_at_check",
        checked_at: "2026-10-29T00:00:00Z",
      });
  });
  mount(f, [...actions, "identity:read"]);
  f.task.input_manifest.approver_principal_id = human.approver_principal_id;
  await selectCase(f);
  fireEvent.click(screen.getByRole("checkbox", { name: "为本次测试指派人工审批人" }));
  expect(screen.getByRole("button", { name: "运行单次真实测试" })).toBeDisabled();
  await choose("主审批人", "独立合成审批人");
  fireEvent.click(screen.getByRole("button", { name: "检查人工指派" }));
  await screen.findByText("人工指派范围检查通过");
  fireEvent.click(screen.getByRole("button", { name: "运行单次真实测试" }));
  await screen.findByText("单次沙箱 Task 已登记");
  const post = fetch.mock.calls.find(([url]) => url.endsWith("/sandbox-tasks"))!;
  expect(JSON.parse(post[1]!.body as string)).toEqual({ ...f.payload, human_approval: human });
});

it("hides a cached selected dataset version after the current readable list withdraws it", async () => {
  const f = sandboxVectors();
  let withdrawn = false;
  const fetch = install(f, (url) =>
    url.includes("/evaluation-datasets?")
      ? json({ items: withdrawn ? [] : [f.dataset], has_more: false })
      : undefined,
  );
  const { client } = mount(f);
  await selectCase(f);
  withdrawn = true;
  await client.invalidateQueries({ queryKey: ["sandbox-datasets"] });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "运行单次真实测试" })).toBeDisabled(),
  );
  expect(fetch.mock.calls.every(([, init]) => init?.method !== "POST")).toBe(true);
});

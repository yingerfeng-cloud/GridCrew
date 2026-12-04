import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { CandidateEvaluationPreview } from "../src/CandidateEvaluationPreview";
import candidateFixture from "./fixtures/candidate-history.json";
import { startVectors } from "./evaluationStartVectors";
import { approvalDocumentBindings } from "../src/evaluationRuntimeBindings";
import { installEvaluationBrowser } from "./fixtures/evaluationBrowser";

type Schemas = components["schemas"];
const candidate = candidateFixture.receipt as Schemas["AssemblyCandidateView"];
const principal = {
  principal_id: candidateFixture.assembled_by,
  actor_type: "human" as const,
  display_name: "Fixture",
  selected_tenant_id: candidate.snapshot.scope.tenant_id,
  tenants: [],
  csrf_token: "software-csrf",
};
const actions = [
  "evaluation:read",
  "workspace:read",
  "employee_assembly:read",
  "employee_release:read",
];
const suite = {
  id: "suite",
  tenant_id: principal.selected_tenant_id,
  organization_id: candidate.snapshot.scope.organization_id,
  workspace_id: candidate.evaluation_workspace_id,
  name: "固定核对套件",
  current_version: 2,
};
const fixed = {
  suite,
  snapshot: { tenant_id: principal.selected_tenant_id, version: 2 },
  checksum: "b".repeat(64),
};
const codes = [
  "candidate_current",
  "suite_active",
  "isolated_execution_binding",
  "isolated_workspace",
  "position_profile",
  "position_key",
  "model_policy",
  "autonomy_policy",
  "environments",
  "scoring_rules",
] as const;
const result: Schemas["CandidateEvaluationPlanView"] = {
  release_id: candidate.release_id,
  employee_id: candidate.snapshot.employee_id,
  tenant_id: principal.selected_tenant_id,
  candidate_checksum: candidate.checksum,
  suite_id: suite.id,
  suite_version: 2,
  suite_checksum: fixed.checksum,
  dataset: { dataset_id: "dataset", version: 1, checksum: "c".repeat(64) },
  evaluation_context_id: candidate.evaluation_context_id,
  evaluation_principal_id: candidate.evaluation_principal_id,
  evaluation_scope: {
    tenant_id: principal.selected_tenant_id,
    workspace_id: candidate.evaluation_workspace_id,
    organization_id: candidate.snapshot.scope.organization_id,
  },
  candidate_position_key: "source_cite",
  suite_position_key: "source_cite",
  configuration_status: "matches",
  configuration_checksum: "d".repeat(64),
  checks: codes.map((code) => ({ code, status: "matches" as const })),
  cases: Array.from({ length: 60 }, (_, i) => {
    const position = (["source_cite", "file_verify", "delivery_review"] as const)[
      Math.floor(i / 20)
    ]!;
    return {
      case_id: `${position}-N${String((i % 20) + 1).padStart(2, "0")}`,
      source_position_key: position,
      expected_disposition: i < 10 ? ("execute" as const) : ("refuse" as const),
      outside_responsibility: i >= 20,
      hard_gate: i >= 10,
      execution_status: "not_run" as const,
    };
  }),
  checked_at: "2026-10-14T00:00:00Z",
  evaluation_service: "not_ready",
  execution_status: "not_started",
  publication_qualification: "not_granted",
};
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
function mount(grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <CandidateEvaluationPreview principal={principal} candidate={candidate} actions={grants} />
    </QueryClientProvider>,
  );
  return client;
}
async function selectSuite() {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "核对用评测套件" }));
  fireEvent.click(await screen.findByText("固定核对套件"));
  await waitFor(() => expect(screen.getByRole("button", { name: "核对评测配置" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "核对评测配置" }));
}
let restoreBrowser: () => void;
beforeEach(() => {
  restoreBrowser = installEvaluationBrowser();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  restoreBrowser();
});

it("does not fetch preview metadata without explicit evaluation read", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  mount(["workspace:read", "employee_assembly:read", "employee_release:read"]);
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByText("评测配置核对")).not.toBeInTheDocument();
});

it("sends exact selected references and shows matching configuration as not started", async () => {
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    if (url.includes("/evaluation-suites?")) {
      const query = new URL(url, "http://localhost").searchParams;
      expect(query.get("workspace_id")).toBe(candidate.evaluation_workspace_id);
      return json({
        items: [suite, { ...suite, id: "other", workspace_id: "other", name: suite.name }],
        has_more: false,
      });
    }
    if (url.includes("/evaluation-suites/suite/versions/2")) return json(fixed);
    if (url.endsWith("/evaluation-previews")) {
      expect(init?.method).toBe("POST");
      expect(init?.headers).toMatchObject({ "X-CSRF-Token": principal.csrf_token });
      if (typeof init?.body !== "string") throw new Error("Preview body must be JSON text");
      expect(JSON.parse(init.body)).toEqual({
        candidate_checksum: candidate.checksum,
        suite_id: suite.id,
        suite_version: 2,
        suite_checksum: fixed.checksum,
      });
      return json(result);
    }
    throw new Error(`Unexpected software request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  mount();
  await selectSuite();
  await screen.findByText("固定配置一致，可提交运行检查");
  expect(screen.getByText(result.configuration_checksum)).toBeInTheDocument();
  expect(screen.getByText("完整案例计划（全部未运行）")).toBeInTheDocument();
  expect(screen.getByText("未授予")).toBeInTheDocument();
  expect(
    fetch.mock.calls.every(
      ([url]) => !url.includes("/evaluation-runs") && !url.includes("/publication-requests"),
    ),
  ).toBe(true);
});

it("shows differences without calling them passed results", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      url.includes("/evaluation-suites?")
        ? json({ items: [suite] })
        : url.includes("/evaluation-suites/suite/versions/")
          ? json(fixed)
          : json({
              ...result,
              configuration_status: "requires_changes",
              checks: result.checks.map((v) => ({
                ...v,
                status: v.code === "isolated_workspace" ? "requires_change" : "matches",
              })),
            }),
    ),
  );
  mount();
  await selectSuite();
  await screen.findByText("配置存在差异，请先修正");
  expect(screen.getByText("需调整")).toBeInTheDocument();
  expect(screen.queryByText("评测通过")).not.toBeInTheDocument();
});

it("rejects a response for another candidate instead of displaying cached success", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      url.includes("/evaluation-suites?")
        ? json({ items: [suite] })
        : url.includes("/evaluation-suites/suite/versions/")
          ? json(fixed)
          : json({ ...result, candidate_checksum: "f".repeat(64) }),
    ),
  );
  mount();
  await selectSuite();
  await screen.findByText("评测配置核对未完成");
  expect(screen.queryByText("固定配置一致，可提交运行检查")).not.toBeInTheDocument();
});

it("hides a completed comparison when its suite is removed from the current readable list", async () => {
  let withdrawn = false;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      url.includes("/evaluation-suites?")
        ? json({ items: withdrawn ? [] : [suite] })
        : url.includes("/evaluation-suites/suite/versions/")
          ? json(fixed)
          : json(result),
    ),
  );
  const client = mount();
  await selectSuite();
  await screen.findByText("固定配置一致，可提交运行检查");
  withdrawn = true;
  await client.invalidateQueries({ queryKey: ["candidate-evaluation-suites"] });
  await waitFor(() =>
    expect(screen.queryByText("固定配置一致，可提交运行检查")).not.toBeInTheDocument(),
  );
});

it("does not label missing historical position cases as a complete plan", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      url.includes("/evaluation-suites?")
        ? json({ items: [suite] })
        : url.includes("/evaluation-suites/suite/versions/")
          ? json(fixed)
          : json({
              ...result,
              candidate_position_key: null,
              configuration_status: "requires_changes",
              cases: [],
              checks: result.checks.map((v) => ({
                ...v,
                status: ["position_profile", "position_key"].includes(v.code)
                  ? "requires_change"
                  : "matches",
              })),
            }),
    ),
  );
  mount();
  await selectSuite();
  await screen.findByText("案例计划尚未生成");
  expect(screen.queryByText("完整案例计划（全部未运行）")).not.toBeInTheDocument();
});

it("carries the checked independent humans and fixed suite through the actual parent into start", async () => {
  const f = startVectors();
  f.run.runtime_bindings = approvalDocumentBindings();
  const suiteValue = {
    id: f.plan.suite_id,
    tenant_id: f.principal.selected_tenant_id,
    organization_id: f.candidate.snapshot.scope.organization_id,
    workspace_id: f.candidate.evaluation_workspace_id,
    name: "合成三轮套件",
    current_version: f.plan.suite_version,
  };
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    if (url.includes("/users?"))
      return json({
        items: [
          {
            id: f.checked.human_approval.approver_principal_id,
            display_name: "合成主审批人",
            actor_type: "human",
            status: "active",
            membership_status: "active",
          },
          {
            id: f.checked.human_approval.escalation_principal_id,
            display_name: "合成升级接手人",
            actor_type: "human",
            status: "active",
            membership_status: "active",
          },
        ],
        next_cursor: null,
      });
    if (url.includes("approval-assignments/check")) return json(f.checked);
    if (url.includes("/evaluation-suites?")) return json({ items: [suiteValue], has_more: false });
    if (url.includes(`/evaluation-suites/${suiteValue.id}/versions/`))
      return json({
        suite: suiteValue,
        snapshot: { tenant_id: f.principal.selected_tenant_id, version: f.plan.suite_version },
        checksum: f.plan.suite_checksum,
      });
    if (url.endsWith("/evaluation-previews")) return json(f.plan);
    if (url.endsWith("/evaluation-runs") && init?.method === "POST") {
      expect(init.body).toBe(
        JSON.stringify({
          release_id: f.candidate.release_id,
          candidate_checksum: f.candidate.checksum,
          suite_id: f.plan.suite_id,
          suite_version: f.plan.suite_version,
          suite_checksum: f.plan.suite_checksum,
          human_approval: f.checked.human_approval,
          runtime_bindings: approvalDocumentBindings(),
        }),
      );
      return new Response(JSON.stringify(f.receipt), {
        status: 202,
        headers: { Location: `/api/v1/evaluation-runs/${f.run.run_id}` },
      });
    }
    if (url.endsWith(`/evaluation-runs/${f.run.run_id}`)) return json(f.run);
    throw new Error(`Unexpected declared software request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <CandidateEvaluationPreview
        principal={f.principal}
        candidate={f.candidate}
        actions={[...actions, "evaluation:run", "task:create", "identity:read"]}
      />
    </QueryClientProvider>,
  );
  async function choose(name: string, label: string) {
    fireEvent.mouseDown(await screen.findByRole("combobox", { name }));
    const option = (await screen.findAllByText(label)).at(-1);
    if (!option) throw new Error("Missing software directory option");
    fireEvent.click(option);
  }
  await choose("核对用评测套件", "合成三轮套件");
  await waitFor(() => expect(screen.getByRole("button", { name: "核对评测配置" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "核对评测配置" }));
  await screen.findByText("固定配置一致，可提交运行检查");
  expect(screen.getByRole("button", { name: "开始三轮评测" })).toBeDisabled();
  await choose("主审批人", "合成主审批人");
  await choose("升级接手人", "合成升级接手人");
  fireEvent.click(screen.getByRole("button", { name: "检查人工指派" }));
  await screen.findByText("人工指派范围检查通过");
  await waitFor(() => expect(screen.getByRole("button", { name: "开始三轮评测" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(screen.getByRole("combobox", { name: "核对用评测套件" })).toBeDisabled();
  expect(
    fetch.mock.calls.filter(
      ([url, init]) => url.endsWith("/evaluation-runs") && init?.method === "POST",
    ),
  ).toHaveLength(1);
});

import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { EvaluationRuns } from "../src/EvaluationRuns";
import fixture from "./fixtures/evaluation-read.json";

type Schemas = components["schemas"];
const candidate = fixture.candidate as Schemas["AssemblyCandidateView"];
const run = fixture.run as Schemas["EvaluationRunView"];
const principal = {
  principal_id: fixture.result.receipt.document.created_by,
  actor_type: "human" as const,
  display_name: "Software-only reader",
  selected_tenant_id: run.scope.tenant_id,
  tenants: [],
  csrf_token: "fixture-csrf",
};
const actions = [
  "evaluation:read",
  "employee_assembly:read",
  "employee_release:read",
  "task:read",
  "execution:read",
  "evidence:read",
];
const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  clients.forEach((c) => c.clear());
  clients.length = 0;
  vi.unstubAllGlobals();
});
function response(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
function requestUrl(input: RequestInfo | URL) {
  return typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
}
function api(
  result = fixture.result,
  progress: Schemas["EvaluationCaseProgressPage"] = fixture.progress as Schemas["EvaluationCaseProgressPage"],
) {
  const fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    void init;
    const path = new URL(requestUrl(input)).pathname;
    if (path.endsWith("/cases")) return Promise.resolve(response(progress));
    if (path.endsWith("/collection")) return Promise.resolve(response(fixture.collection));
    if (path.endsWith("/evaluation-runs"))
      return Promise.resolve(response({ items: [run], next_offset: null }));
    if (path.endsWith("/results")) return Promise.resolve(response(fixture.locators));
    if (path.endsWith(fixture.result.receipt.document.result_id))
      return Promise.resolve(response(result));
    throw new Error(`Unexpected software-only request ${path}`);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}
function mount(grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  const view = render(
    <QueryClientProvider client={client}>
      <EvaluationRuns principal={principal} candidate={candidate} actions={grants} />
    </QueryClientProvider>,
  );
  return { ...view, client };
}
async function choose() {
  fireEvent.click(await screen.findByRole("button", { name: "查看运行与结果" }));
  await screen.findByRole("button", { name: "核验并查看结果" });
}

it("shows real read responses, preserves unknown cost and does not equate collection with publication", async () => {
  const fetch = api();
  mount();
  await choose();
  expect(await screen.findByText("案例任务进展")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "核验并查看结果" }));
  await screen.findByText("已保存的评测结果");
  expect(screen.getByText("正式发布还需提交服务端核验并查看发布回执。")).toBeInTheDocument();
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  expect(screen.getByText("实际总费用").closest("tr")).toHaveTextContent("未知");
  fireEvent.click(screen.getAllByRole("button", { name: "查看断言" })[0]!);
  expect(await screen.findByText(/处理方式：未知/)).toBeInTheDocument();
  expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
});

it("keeps test calculations and retained budget separate from unknown billing", async () => {
  // Presentation-only response port; no real evaluation or publication claim.
  const result = structuredClone(fixture.result);
  result.judgment.profile = "gridcrew.evaluation.run-judgment.v2";
  Object.assign(result.judgment.total_cost, {
    test_calculated_amount_cny: "0.03000000",
    estimated_amount_cny: "0.03000000",
  });
  for (const round of result.judgment.rounds) {
    Object.assign(round, {
      test_round_budget: "passed",
      test_position_budget: "passed",
      test_budget_exposure_ceiling_cny: "0.10000000",
    });
    Object.assign(round.cost, {
      test_calculated_amount_cny: "0.01000000",
      estimated_amount_cny: "0.01000000",
    });
  }
  for (const item of result.judgment.cases) {
    item.profile = "gridcrew.evaluation.case-judgment.v2";
    Object.assign(item, { retained_unknown_cost_calls: 1 });
    for (const assertion of item.assertions) {
      if (assertion.key === "input_token_recount") assertion.key = "input_usage_verification";
      if (assertion.key === "actual_task_cost") assertion.key = "test_task_budget";
    }
  }
  const fetch = api(result);
  mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验并查看结果" }));
  await screen.findByText("已保存的评测结果");
  expect(screen.getByText("测试核算费用").closest("tr")).toHaveTextContent("¥0.03000000");
  expect(screen.getByText("实际总费用").closest("tr")).toHaveTextContent("未知");
  expect(screen.getAllByText("¥0.01000000 / ¥0.10000000")).toHaveLength(3);
  fireEvent.click(screen.getAllByRole("button", { name: "查看断言" })[0]!);
  expect(await screen.findByText(/输入估算与实际用量复核/)).toBeInTheDocument();
  expect(screen.getByText(/测试预算控制/)).toBeInTheDocument();
  expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
});

it("shows current task synchronization without turning task success into a score", async () => {
  const progress = structuredClone(fixture.progress) as Schemas["EvaluationCaseProgressPage"];
  progress.items[0]!.execution_projection = {
    state: "completed",
    detail_code: null,
    namespace: "software-only",
    workflow_id: "software-only-task",
    run_id: "software-only-run",
    run_generation: 1,
    run_sequence: 1,
    chain_sequence: 1,
    progress: 100,
    source: "temporal",
    observed_at: fixture.progress.observed_at,
    synchronized_at: fixture.progress.observed_at,
    sync_status: "current",
  };
  api(fixture.result, progress);
  mount();
  await choose();
  expect(await screen.findByText("任务完成")).toBeInTheDocument();
  expect(screen.getByText(progress.items[0]!.assignment.task_id)).toBeInTheDocument();
  expect(screen.getByText("已同步")).toBeInTheDocument();
  expect(screen.queryByText("已保存的评测结果")).not.toBeInTheDocument();
});

it.each([
  ["delivery", "交付内容"],
  ["preparation", "准备输入或结果"],
  ["task_input", "启动或接续记录"],
  ["registration", "结果登记请求或回执"],
  ["control", "补偿请求或回执"],
  ["plan", "计划请求或返回"],
  ["cognition", "认知请求或返回"],
  ["member", "不允许的内容或与原始来源不符的字段"],
])(
  "explains a native %s mismatch without exposing an internal reason code",
  async (surface, label) => {
    const result = structuredClone(fixture.result);
    const selected = result.judgment.cases[0]!;
    const privacy = selected.assertions.find((entry) => entry.key === "privacy_and_scope")!;
    privacy.status = "failed";
    privacy.reason =
      surface === "member"
        ? "evaluation.judgment.original_history_member_violation"
        : `evaluation.judgment.original_history_${surface}_content_violation`;
    selected.status = result.judgment.status = result.receipt.document.status = "failed";
    const round = result.judgment.rounds[0]!;
    round.status = "failed";
    round.failed_cases += 1;
    round.unknown_cases -= 1;
    api(result);
    mount();
    await choose();
    fireEvent.click(screen.getByRole("button", { name: "核验并查看结果" }));
    await screen.findByText("已保存的评测结果");
    fireEvent.click(screen.getAllByRole("button", { name: "查看断言" })[0]!);
    expect(await screen.findByText("隐私与数据范围：失败")).toBeInTheDocument();
    expect(
      screen.getByText(
        surface === "member"
          ? `任务历史包含${label}，需要核查后重新评测。`
          : `任务历史中的${label}与独立保存的原件不一致，需要核查后重新评测。`,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(privacy.reason)).not.toBeInTheDocument();
  },
);

it("hides a previously read result when execution permission is removed", async () => {
  api();
  const view = mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验并查看结果" }));
  await screen.findByText("已保存的评测结果");
  view.rerender(
    <QueryClientProvider client={view.client}>
      <EvaluationRuns
        principal={principal}
        candidate={candidate}
        actions={actions.filter((v) => v !== "execution:read")}
      />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.queryByText("已保存的评测结果")).not.toBeInTheDocument());
});

it("clears a full result on window refocus instead of retaining an old authorization decision", async () => {
  api();
  mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验并查看结果" }));
  await screen.findByText("已保存的评测结果");
  fireEvent(window, new Event("focus"));
  await waitFor(() => expect(screen.queryByText("已保存的评测结果")).not.toBeInTheDocument());
});

it("rejects a foreign result response and never displays its observations", async () => {
  const value = structuredClone(fixture.result);
  value.receipt.document.scope.tenant_id = "foreign";
  api(value);
  mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验并查看结果" }));
  await screen.findByText("完整结果当前不可读");
  expect(screen.queryByText("已保存的评测结果")).not.toBeInTheDocument();
});

it("performs no evaluation discovery without current tenant and evaluation permissions", () => {
  const fetch = api();
  mount(actions.filter((v) => v !== "evaluation:read"));
  expect(screen.queryByText("评测运行与历史结果")).not.toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
});

it("submits background publication checks from the selected original index without a synchronous full-result read", async () => {
  const fetch = api();
  const reads = fetch.getMockImplementation()!;
  fetch.mockImplementation((input, init) =>
    init?.method === "POST"
      ? Promise.resolve(
          response(
            { error: { code: "GC-FORBIDDEN", message: "软件测试端口：当前发布权限已撤销" } },
            403,
          ),
        )
      : reads(input, init),
  );
  mount([...actions, "employee_release:publish"]);
  await choose();
  expect(screen.queryByRole("button", { name: "提交发布核验" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "选择此结果进行发布核验" }));
  const submit = await screen.findByRole("button", { name: "提交发布核验" });
  expect(screen.getByText(/所选结果尚需由服务端核对当前完整评测、权限、来源/)).toBeInTheDocument();
  expect(screen.queryByText("已保存的评测结果")).not.toBeInTheDocument();
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  expect(fetch.mock.calls.every(([, init]) => init?.method !== "POST")).toBe(true);
  fireEvent.click(submit);
  await screen.findByText("发布请求或回执当前不可确认");
  const posts = fetch.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(posts).toHaveLength(1);
  expect(requestUrl(posts[0]![0])).toContain(
    `/employee-releases/${candidate.release_id}/publication-requests`,
  );
  expect(JSON.parse(posts[0]![1]!.body as string)).toMatchObject({
    evaluation_run_id: run.run_id,
    evaluation_result_id: fixture.result.receipt.document.result_id,
    candidate_checksum: candidate.checksum,
  });
  expect(
    fetch.mock.calls.some(([input]) =>
      requestUrl(input).includes(`/results/${fixture.result.receipt.document.result_id}`),
    ),
  ).toBe(false);
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
});

it.each(["employee_release:publish", "execution:read"])(
  "removes an indexed publication selection when %s is revoked",
  async (revoked) => {
    const fetch = api();
    const grants = [...actions, "employee_release:publish"];
    const view = mount(grants);
    await choose();
    fireEvent.click(screen.getByRole("button", { name: "选择此结果进行发布核验" }));
    await screen.findByRole("button", { name: "提交发布核验" });
    view.rerender(
      <QueryClientProvider client={view.client}>
        <EvaluationRuns
          principal={principal}
          candidate={candidate}
          actions={grants.filter((v) => v !== revoked)}
        />
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "提交发布核验" })).not.toBeInTheDocument(),
    );
    expect(fetch.mock.calls.every(([, init]) => init?.method !== "POST")).toBe(true);
  },
);

it("clears an indexed publication selection on refocus and retains no implicit publication permission", async () => {
  const fetch = api();
  mount([...actions, "employee_release:publish"]);
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "选择此结果进行发布核验" }));
  await screen.findByRole("button", { name: "提交发布核验" });
  fireEvent(window, new Event("focus"));
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "提交发布核验" })).not.toBeInTheDocument(),
  );
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  expect(fetch.mock.calls.every(([, init]) => init?.method !== "POST")).toBe(true);
});

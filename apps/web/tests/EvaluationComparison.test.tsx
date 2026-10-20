import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { EvaluationComparison } from "../src/EvaluationComparison";
import fixture from "./fixtures/evaluation-comparison.json";

type Schemas = components["schemas"];
const baseline = fixture.baseline_candidate as Schemas["AssemblyCandidateView"];
const candidate = fixture.candidate as Schemas["AssemblyCandidateView"];
const principal = {
  principal_id: fixture.comparison.candidate.receipt.document.created_by,
  actor_type: "human" as const,
  display_name: "Software-only reader",
  selected_tenant_id: candidate.snapshot.scope.tenant_id,
  tenants: [],
  csrf_token: "fixture",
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
function api(comparison = fixture.comparison) {
  let denied = false;
  const fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    void init;
    const path = new URL(
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url,
      "http://software-only",
    ).pathname;
    if (path.endsWith("/comparison"))
      return Promise.resolve(
        denied
          ? response({ error: { code: "GC-FORBIDDEN", message: "已撤权" } }, 403)
          : response(comparison),
      );
    if (path === `/api/v1/employee-releases/${baseline.release_id}/evaluation-runs`)
      return Promise.resolve(response({ items: [fixture.baseline_run], next_offset: null }));
    if (path === `/api/v1/employee-releases/${candidate.release_id}/evaluation-runs`)
      return Promise.resolve(response({ items: [fixture.run], next_offset: null }));
    if (path === `/api/v1/evaluation-runs/${fixture.baseline_run.run_id}/results`)
      return Promise.resolve(response(fixture.baseline_results));
    if (path === `/api/v1/evaluation-runs/${fixture.run.run_id}/results`)
      return Promise.resolve(response(fixture.results));
    throw new Error(`Unexpected software-only request ${path}`);
  });
  vi.stubGlobal("fetch", fetch);
  return {
    fetch,
    deny: () => {
      denied = true;
    },
  };
}
function mount(grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  const view = render(
    <QueryClientProvider client={client}>
      <EvaluationComparison
        baseline={baseline}
        candidate={candidate}
        principal={principal}
        actions={grants}
      />
    </QueryClientProvider>,
  );
  return { ...view, client };
}
async function select(name: string, label: string) {
  const input = screen.getByRole("combobox", { name });
  await waitFor(() => expect(input).not.toBeDisabled());
  fireEvent.mouseDown(input);
  fireEvent.click((await screen.findAllByText(label)).at(-1)!);
}
async function choose() {
  await select(
    "基准版本评测运行",
    `${fixture.baseline_run.created_at} · ${fixture.baseline_run.run_id}`,
  );
  await select(
    "基准版本保存结果",
    `${fixture.baseline_results.items[0]!.created_at} · ${fixture.baseline_results.items[0]!.result_id}`,
  );
  await select("待比较版本评测运行", `${fixture.run.created_at} · ${fixture.run.run_id}`);
  await select(
    "待比较版本保存结果",
    `${fixture.results.items[0]!.created_at} · ${fixture.results.items[0]!.result_id}`,
  );
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "核验两个版本并对比" })).toBeEnabled(),
  );
}

it("shows hard regressions and unknown fees from the complete server response without granting publication", async () => {
  const { fetch } = api();
  mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验两个版本并对比" }));
  expect(await screen.findByText("发现硬门禁回归")).toBeInTheDocument();
  expect(screen.getByText("实际总费用变化").closest("tr")).toHaveTextContent("未知");
  expect(screen.getByText("对比展示原保存结果，尚未获得发布资格。")).toBeInTheDocument();
  expect(screen.getAllByText("隐私与数据范围").length).toBeGreaterThan(0);
  expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
});

it("removes an old comparison after a denied current-source read", async () => {
  const { deny } = api();
  mount();
  await choose();
  const button = screen.getByRole("button", { name: "核验两个版本并对比" });
  fireEvent.click(button);
  await screen.findByText("原三轮结果对比");
  deny();
  fireEvent.click(button);
  await screen.findByText("版本对比当前不可读");
  expect(screen.queryByText("原三轮结果对比")).not.toBeInTheDocument();
});

it("clears previously visible comparisons when permissions change or the window regains focus", async () => {
  api();
  const view = mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验两个版本并对比" }));
  await screen.findByText("原三轮结果对比");
  fireEvent(window, new Event("focus"));
  await waitFor(() => expect(screen.queryByText("原三轮结果对比")).not.toBeInTheDocument());
  view.rerender(
    <QueryClientProvider client={view.client}>
      <EvaluationComparison
        baseline={baseline}
        candidate={candidate}
        principal={principal}
        actions={actions.filter((v) => v !== "execution:read")}
      />
    </QueryClientProvider>,
  );
  expect(screen.queryByText("两个版本的评测对比")).not.toBeInTheDocument();
});

it("rejects another employee's comparison and never displays its details", async () => {
  const value = structuredClone(fixture.comparison);
  value.employee_id = "foreign";
  api(value);
  mount();
  await choose();
  fireEvent.click(screen.getByRole("button", { name: "核验两个版本并对比" }));
  await screen.findByText("版本对比当前不可读");
  expect(screen.queryByText("原三轮结果对比")).not.toBeInTheDocument();
});

it("does not discover records without current evaluation read permission", () => {
  const { fetch } = api();
  mount(actions.filter((v) => v !== "evaluation:read"));
  expect(fetch).not.toHaveBeenCalled();
});

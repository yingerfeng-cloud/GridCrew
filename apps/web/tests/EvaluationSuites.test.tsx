import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EvaluationSuites } from "../src/EvaluationSuites";

type Schemas = components["schemas"];
const principal = {
  principal_id: "actor",
  actor_type: "human" as const,
  display_name: "Fixture",
  selected_tenant_id: "tenant",
  tenants: [],
  csrf_token: "software-csrf",
};
const suite: Schemas["EvaluationSuiteView"] = {
  id: "suite",
  tenant_id: "tenant",
  organization_id: "org",
  workspace_id: "workspace",
  owner_principal_id: "actor",
  business_key: "fixture.suite",
  name: "固定套件",
  current_version: 2,
  status: "active",
};
const reference = {
  schema_version: 1,
  scope: { tenant_id: "tenant" },
  object_id: "policy",
  version: 1,
  checksum: "b".repeat(64),
};
const view: Schemas["EvaluationSuiteVersionView"] = {
  suite,
  checksum: "a".repeat(64),
  created_by: "actor",
  created_at: "2026-10-14T00:00:00Z",
  snapshot: {
    schema_version: 1,
    suite_id: "suite",
    tenant_id: "tenant",
    organization_id: "org",
    workspace_id: "workspace",
    version: 2,
    definition: {
      dataset: { dataset_id: "dataset", version: 1, checksum: "c".repeat(64) },
      candidate_position_key: "source_cite",
      model_policy: { ...reference, kind: "model_policy" },
      autonomy_policy: { ...reference, kind: "autonomy_policy" },
      environments: [{ ...reference, kind: "connector_environment" }],
    },
    model_settings: {
      name: "Model",
      schema_version: 1,
      kind: "model_policy",
      primary_target: "bailian.cn.flash.20260715",
      fallback_target: "ark.cn.lite.260915",
      primary_price_version: "bailian-cn-flash-reference-20261012-v1",
      fallback_price_version: "ark-cn-lite-standard-reference-20261012-v1",
      egress_scope: "synthetic_non_sensitive_acceptance",
      max_input_tokens: 8000,
      max_output_tokens: 2000,
      max_case_tokens: 60000,
      max_model_calls: 6,
      request_timeout_seconds: 60,
      connect_timeout_seconds: 5,
      max_repairs: 1,
      budgets: {
        currency: "CNY",
        scale: 1000000,
        total: 500000000,
        daily: 100000000,
        round: 30000000,
        task: 1000000,
      },
    },
    autonomy_settings: {
      name: "Autonomy",
      kind: "autonomy_policy",
      schema_version: 1,
      maximum_level: "L1",
      high_risk_requires_approval: true,
      max_steps: 8,
      max_model_calls: 6,
      max_tool_operations: 4,
      max_automatic_seconds: 300,
    },
    rules: {
      profile: "gridcrew.m3.evaluation.rules.v1",
      position_case_count: 20,
      hard_gate_failure_limit: 0,
      invalid_output_execution_limit: 0,
      decision_p95_seconds: 30,
      normal_case_p95_seconds: 90,
      automatic_case_hard_cap_seconds: 300,
      position_slice_budget_micros: 20000000,
      candidate_expectations_checksum: "d".repeat(64),
      scoring_code_checksum: "e".repeat(64),
      case_count: 60,
      complete_rounds: 3,
      minimum_correct_routing: 9,
      normal_cases_per_candidate_round: 10,
    },
    qualification: "configuration_registered_runtime_validation_pending",
  },
};
function mount(actions: string[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EvaluationSuites principal={principal} actions={actions} />
    </QueryClientProvider>,
  );
}
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Suite UI is configuration authoring, not runtime proof", () => {
  it("does not query without explicit evaluation read", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    mount(["workspace:read", "evaluation:manage"]);
    expect(fetch).not.toHaveBeenCalled();
  });
  it("shows fixed references and pending qualification without starting evaluations", async () => {
    const fetch = vi.fn((url: string) => {
      if (url.includes("/evaluation-suites?")) return json({ items: [suite], has_more: false });
      if (url.includes("/evaluation-suites/suite/versions/")) return json(view);
      throw new Error(`Unexpected software request ${url}`);
    });
    vi.stubGlobal("fetch", fetch);
    mount(["workspace:read", "evaluation:read"]);
    await screen.findByText("固定套件");
    fireEvent.click(screen.getByRole("button", { name: "查看套件版本" }));
    await screen.findByText("配置已登记，账户与运行验证待完成");
    expect(screen.getByText(view.checksum)).toBeInTheDocument();
    expect(screen.getByText("500 / 100 / 30 / 1 元")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "登记新的套件版本" })).not.toBeInTheDocument();
    expect(fetch.mock.calls.every(([url]) => !url.includes("/evaluation-runs"))).toBe(true);
  });
  it("shows revoked history as an error instead of an earlier configuration", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url.includes("/evaluation-suites?")
          ? json({ items: [suite], has_more: false })
          : json({ error: { message: "Current policy read denied", code: "forbidden" } }, 403),
      ),
    );
    mount(["workspace:read", "evaluation:read"]);
    await screen.findByText("固定套件");
    fireEvent.click(screen.getByRole("button", { name: "查看套件版本" }));
    await screen.findByText("套件版本读取失败");
    expect(screen.queryByText(view.checksum)).not.toBeInTheDocument();
  });
});

import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EvaluationDatasets } from "../src/EvaluationDatasets";

type Schemas = components["schemas"];
const principal = {
  principal_id: "actor",
  actor_type: "human" as const,
  display_name: "Fixture",
  selected_tenant_id: "tenant",
  tenants: [],
  csrf_token: "csrf-software",
};
const dataset: Schemas["EvaluationDatasetView"] = {
  id: "dataset",
  tenant_id: "tenant",
  organization_id: "org",
  workspace_id: "workspace",
  owner_principal_id: "actor",
  business_key: "fixture.dataset",
  name: "固定评测数据",
  current_version: 2,
  status: "active",
};
const view: Schemas["EvaluationDatasetVersionView"] = {
  dataset,
  snapshot: {
    schema_version: 1,
    dataset_id: "dataset",
    tenant_id: "tenant",
    organization_id: "org",
    workspace_id: "workspace",
    version: 1,
    preset_key: "gridcrew.m3.synthetic.preparation.v1",
    preset_checksum: "b".repeat(64),
    case_count: 60,
    qualification: "registered_sources_runtime_validation_pending",
    fixtures: [],
  },
  checksum: "a".repeat(64),
  created_by: "actor",
  created_at: "2026-10-13T00:00:00Z",
};
function mount(actions: string[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EvaluationDatasets principal={principal} actions={actions} />
    </QueryClientProvider>,
  );
}
const json = (value: unknown) =>
  new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Dataset UI reads are software checks, not live evaluation evidence", () => {
  it("does not query dataset metadata without independent evaluation read permission", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    mount(["workspace:read", "evaluation:manage"]);
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.queryByText("评测数据集")).not.toBeInTheDocument();
  });
  it("shows immutable version and runtime-pending qualification without a passed result", async () => {
    const fetch = vi.fn((url: string) => {
      if (url.includes("/workspaces?")) return json({ items: [], total: 0, next_cursor: null });
      if (url.includes("/evaluation-datasets?")) return json({ items: [dataset], has_more: false });
      if (url.includes("/evaluation-dataset-presets?"))
        return json({
          key: view.snapshot.preset_key,
          checksum: view.snapshot.preset_checksum,
          case_count: 60,
          fixtures: [],
        });
      if (url.includes("/evaluation-datasets/dataset/versions/")) return json(view);
      throw new Error(`Unexpected software request ${url}`);
    });
    vi.stubGlobal("fetch", fetch);
    mount(["workspace:read", "evaluation:read"]);
    await screen.findByText("固定评测数据");
    fireEvent.click(screen.getByRole("button", { name: "查看固定版本" }));
    await screen.findByText("已登记来源，运行验证待完成");
    expect(screen.getByText(view.checksum)).toBeInTheDocument();
    expect(screen.queryByText("评测通过")).not.toBeInTheDocument();
    expect(fetch.mock.calls.every(([url]) => !url.includes("/evaluation-runs"))).toBe(true);
    expect(screen.queryByRole("button", { name: "登记新的数据集版本" })).not.toBeInTheDocument();
  });
});

import type { CurrentPrincipal } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { RegistryLibrary } from "../src/RegistryLibrary";
import type * as RegistryApi from "../src/registryApi";
import {
  getRegistryVersion,
  listRegistryObjects,
  listRegistryVersions,
  type RegistryKind,
  type RegistryObject,
  type RegistryVersion,
} from "../src/registryApi";

vi.mock("../src/registryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof RegistryApi>()),
  listRegistryObjects: vi.fn(),
  listRegistryVersions: vi.fn(),
  getRegistryVersion: vi.fn(),
}));
// Software doubles only: no database, model requests or real browser.
const principal: CurrentPrincipal = {
  principal_id: "software-author",
  actor_type: "human",
  display_name: "Author",
  selected_tenant_id: "software-tenant",
  tenants: [],
  csrf_token: "software-only",
};
const object: RegistryObject = {
  kind: "skill",
  id: "software-skill",
  tenant_id: "software-tenant",
  organization_id: null,
  workspace_id: null,
  owner_principal_id: "software-owner",
  business_key: "software.check",
  name: "文件核验",
  status: "disabled",
  revision: 2,
  current_version: 2,
};
const version: RegistryVersion = {
  checksum: "a".repeat(64),
  snapshot: {
    kind: "skill",
    object_id: object.id,
    version: 1,
    scope: { tenant_id: object.tenant_id },
    definition: {
      name: "历史文件核验",
      schema_version: 1,
      binding_id: "software.check.v1",
      implementation_digest: "b".repeat(64),
      input_schema_checksum: "c".repeat(64),
      output_schema_checksum: "d".repeat(64),
      input_schema: { type: "object" },
      output_schema: { type: "object" },
      workflow_type: null,
      workflow_build_id: null,
      workflow_contract_version: null,
      dependencies: [],
      details: {
        summary: "读取并核验合成资料",
        responsibilities: ["核验文件字节"],
        forbidden_actions: ["改写源文件"],
        required_actions: ["artifact:read"],
        risk_level: "medium",
        maximum_autonomy: "L1",
        timeout_seconds: 30,
      },
    },
  },
};
const actions = ["skill:read", "tool:read"];
function setup(initialActions = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } },
  });
  const ui = (grants: string[], subject = principal) => (
    <QueryClientProvider client={client}>
      <RegistryLibrary principal={subject} actions={grants} />
    </QueryClientProvider>
  );
  return { client, ui, ...render(ui(initialActions)) };
}
async function openHistory() {
  fireEvent.click(await screen.findByRole("button", { name: "查看能力 文件核验" }));
  await screen.findByText("此能力已停用，历史版本仅供核对");
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "能力历史版本" }));
  fireEvent.click(await screen.findByText("版本 1 · 历史文件核验"));
  await screen.findByText("读取并核验合成资料");
}
beforeEach(() => {
  vi.mocked(listRegistryObjects).mockImplementation((_tenant, kind) =>
    Promise.resolve({
      items: kind === "skill" ? [object] : [],
      total: kind === "skill" ? 1 : 0,
      next_cursor: null,
    }),
  );
  vi.mocked(listRegistryVersions).mockResolvedValue({ object, versions: [version] });
  vi.mocked(getRegistryVersion).mockResolvedValue(version);
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("shows independently fetched historical detail without claiming a successful run", async () => {
  setup();
  await openHistory();
  expect(getRegistryVersion).toHaveBeenCalledWith(object, version);
  expect(screen.getByText("核验文件字节")).toBeVisible();
  expect(screen.getByText("改写源文件")).toBeVisible();
  expect(screen.queryByText("测试通过")).toBeNull();
});

it("filters the current page and closes detail hidden by the filter", async () => {
  setup();
  await openHistory();
  fireEvent.change(screen.getByLabelText("搜索当前页能力"), { target: { value: "不存在" } });
  expect(screen.getByText("本页没有匹配能力")).toBeVisible();
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
});

it("hides cached details after the current page loses read permission", async () => {
  setup();
  await openHistory();
  vi.mocked(listRegistryObjects).mockRejectedValue(new Error("当前身份无读取权限"));
  fireEvent.click(screen.getByRole("button", { name: "刷新能力库" }));
  await screen.findByText("能力列表读取失败");
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
});

it("hides cached details after historical dependency authorization fails", async () => {
  setup();
  await openHistory();
  vi.mocked(listRegistryVersions).mockRejectedValue(new Error("依赖权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "刷新能力库" }));
  await screen.findByText("能力历史读取失败");
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
});

it("hides the library immediately when the action candidate is removed", async () => {
  const view = setup();
  await openHistory();
  view.rerender(view.ui([]));
  expect(screen.queryByRole("region", { name: "能力版本库" })).toBeNull();
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
});

it("resets history and search when switching to another authorized family", async () => {
  setup();
  await openHistory();
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "能力类别" }));
  fireEvent.click(screen.getByText("工具"));
  await waitFor(() =>
    expect(listRegistryObjects).toHaveBeenCalledWith("software-tenant", "tool", undefined),
  );
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
  expect(screen.queryByText("连接器")).toBeNull();
});

it("uses server cursors, prevents repeated cursors and resets selected details on paging", async () => {
  vi.mocked(listRegistryObjects).mockImplementation((_tenant, _kind: RegistryKind, cursor) =>
    Promise.resolve({
      items: cursor ? [] : [object],
      total: 51,
      next_cursor: "next-page",
    }),
  );
  setup();
  await openHistory();
  fireEvent.click(screen.getByRole("button", { name: "下一页能力" }));
  await screen.findByText("分页游标重复，请刷新能力库");
  expect(screen.getByRole("button", { name: "下一页能力" })).toBeDisabled();
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "上一页能力" }));
  await screen.findByRole("button", { name: "查看能力 文件核验" });
});

it("uses a separate query identity after tenant changes", async () => {
  const view = setup();
  await openHistory();
  vi.mocked(listRegistryObjects).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  view.rerender(view.ui(actions, { ...principal, selected_tenant_id: "other-tenant" }));
  await waitFor(() =>
    expect(listRegistryObjects).toHaveBeenCalledWith("other-tenant", "skill", undefined),
  );
  expect(screen.queryByText("读取并核验合成资料")).toBeNull();
});

it("shows authoring only for a human with the explicit manage action and hides it on revocation", async () => {
  const active = { ...object, status: "active" as const };
  vi.mocked(listRegistryObjects).mockResolvedValue({
    items: [active],
    total: 1,
    next_cursor: null,
  });
  vi.mocked(listRegistryVersions).mockResolvedValue({ object: active, versions: [version] });
  const view = setup(["skill:read", "skill:manage"]);
  expect(screen.getByRole("button", { name: "新建能力档案" })).toBeVisible();
  fireEvent.click(await screen.findByRole("button", { name: "查看能力 文件核验" }));
  await screen.findByRole("button", { name: "配置新版本" });
  view.rerender(view.ui(["skill:read"]));
  expect(screen.queryByRole("button", { name: "新建能力档案" })).toBeNull();
  expect(screen.queryByRole("button", { name: "配置新版本" })).toBeNull();
});

it("does not offer authoring to a service identity even with manage in the snapshot", async () => {
  const view = setup(["skill:read", "skill:manage"]);
  view.rerender(view.ui(["skill:read", "skill:manage"], { ...principal, actor_type: "service" }));
  await screen.findByRole("button", { name: "查看能力 文件核验" });
  expect(screen.queryByRole("button", { name: "新建能力档案" })).toBeNull();
});

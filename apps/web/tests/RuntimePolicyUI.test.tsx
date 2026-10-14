import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { RuntimePolicyEditor } from "../src/RuntimePolicyEditor";
import { RuntimePolicyLibrary } from "../src/RuntimePolicyLibrary";
import { listAuthoringOrganizations, listAuthoringWorkspaces } from "../src/authoringScopeApi";
import type * as RuntimeApi from "../src/runtimePolicyApi";
import {
  appendRuntimePolicy,
  createRuntimePolicy,
  dataScopePermissionChoices,
  listRuntimePolicies,
  runtimePolicyHistory,
  runtimePolicyVersion,
  type PolicyKind,
} from "../src/runtimePolicyApi";
import { newPolicyDefinition } from "../src/runtimePolicyForm";
import {
  permissionChoice,
  policyObject,
  policyVersion,
  principal,
} from "./fixtures/runtime-policies";

vi.mock("../src/runtimePolicyApi", async (importOriginal) => ({
  ...(await importOriginal<typeof RuntimeApi>()),
  appendRuntimePolicy: vi.fn(),
  createRuntimePolicy: vi.fn(),
  dataScopePermissionChoices: vi.fn(),
  listRuntimePolicies: vi.fn(),
  runtimePolicyHistory: vi.fn(),
  runtimePolicyVersion: vi.fn(),
}));
vi.mock("../src/authoringScopeApi", () => ({
  listAuthoringOrganizations: vi.fn(),
  listAuthoringWorkspaces: vi.fn(),
}));

const client = () =>
  new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } } });
function library(actions = ["memory_policy:read"]) {
  const queryClient = client();
  const ui = (grants = actions, actor = principal) => (
    <QueryClientProvider client={queryClient}>
      <RuntimePolicyLibrary principal={actor} actions={grants} />
    </QueryClientProvider>
  );
  return { ui, ...render(ui()) };
}
async function openFixed() {
  fireEvent.click(await screen.findByRole("button", { name: "查看策略 任务记忆规则" }));
  await screen.findByRole("combobox", { name: "策略历史版本" });
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "策略历史版本" }));
  fireEvent.click(await screen.findByText("版本 2 · 仅任务记忆 · 当前"));
  await screen.findByText("仅任务记忆 · 固定版本 2");
}
beforeEach(() => {
  vi.mocked(listAuthoringOrganizations).mockResolvedValue({
    items: [],
    total: 0,
    next_cursor: null,
  });
  vi.mocked(listAuthoringWorkspaces).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  vi.mocked(dataScopePermissionChoices).mockResolvedValue([permissionChoice]);
  vi.mocked(listRuntimePolicies).mockImplementation((_tenant, kind) =>
    Promise.resolve({ items: [policyObject(kind)], total: 1, next_cursor: null }),
  );
  vi.mocked(runtimePolicyHistory).mockImplementation((_tenant, kind) =>
    Promise.resolve({ object: policyObject(kind), versions: [policyVersion(policyObject(kind))] }),
  );
  vi.mocked(runtimePolicyVersion).mockImplementation((_object, selected) =>
    Promise.resolve(selected),
  );
  vi.mocked(appendRuntimePolicy).mockImplementation((object, definition) =>
    Promise.resolve({
      ...policyVersion(object, definition),
      snapshot: {
        ...policyVersion(object, definition).snapshot,
        version: (object.current_version ?? 0) + 1,
      },
    }),
  );
  vi.mocked(createRuntimePolicy).mockResolvedValue({
    ...policyObject(),
    id: "new-policy",
    current_version: null,
    revision: 1,
  });
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it.each([
  "model_policy",
  "autonomy_policy",
  "memory_policy",
  "data_scope_policy",
  "prompt",
] as PolicyKind[])("saves a typed %s definition without granting execution", async (kind) => {
  const saved = vi.fn().mockResolvedValue(undefined),
    object = policyObject(kind);
  render(
    <QueryClientProvider client={client()}>
      <RuntimePolicyEditor
        object={object}
        principal={principal}
        actions={["policy:read"]}
        onSaved={saved}
      />
    </QueryClientProvider>,
  );
  if (kind === "data_scope_policy") {
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "策略权限规则固定版本" }));
    fireEvent.click(await screen.findByText(permissionChoice.label));
  }
  if (kind === "prompt") {
    fireEvent.change(screen.getByLabelText("策略职责指令"), {
      target: { value: "只核验合成文件；缺少资料时请求补充。" },
    });
    fireEvent.change(screen.getByLabelText("策略输入变量"), {
      target: { value: "task_goal\nartifact_ref" },
    });
  }
  fireEvent.change(screen.getByLabelText("策略版本修改说明"), {
    target: { value: "合成验收规则" },
  });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "保存策略固定版本" })).toBeEnabled(),
  );
  fireEvent.click(screen.getByRole("button", { name: "保存策略固定版本" }));
  await screen.findByText("策略版本 3 已保存");
  expect(saved).toHaveBeenCalledTimes(1);
  expect(appendRuntimePolicy).toHaveBeenCalledWith(
    object,
    expect.objectContaining({ kind, schema_version: 1 }),
    "合成验收规则",
    principal.csrf_token,
    expect.any(String),
  );
});

it("refuses over-cap budget text before attempting a save", async () => {
  render(
    <QueryClientProvider client={client()}>
      <RuntimePolicyEditor
        object={policyObject("model_policy")}
        principal={principal}
        actions={[]}
        onSaved={vi.fn()}
      />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("策略total预算"), { target: { value: "500.000001" } });
  fireEvent.change(screen.getByLabelText("策略版本修改说明"), { target: { value: "预算检查" } });
  fireEvent.click(screen.getByRole("button", { name: "保存策略固定版本" }));
  await screen.findByText("策略版本尚未确认保存");
  expect(appendRuntimePolicy).not.toHaveBeenCalled();
});

it("keeps the original revision, body and operation when a save response is unknown", async () => {
  vi.mocked(appendRuntimePolicy).mockRejectedValueOnce(new Error("响应丢失"));
  const queryClient = client(),
    object = policyObject();
  const ui = (revision: number) => (
    <QueryClientProvider client={queryClient}>
      <RuntimePolicyEditor
        object={{ ...object, revision }}
        principal={principal}
        actions={[]}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />
    </QueryClientProvider>
  );
  const view = render(ui(4));
  fireEvent.change(screen.getByLabelText("策略版本修改说明"), { target: { value: "记忆边界" } });
  fireEvent.click(screen.getByRole("button", { name: "保存策略固定版本" }));
  await screen.findByText("策略版本尚未确认保存");
  view.rerender(ui(99));
  expect(screen.getByLabelText("策略版本名称")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试保存同一策略版本" }));
  await screen.findByText("策略版本 3 已保存");
  expect(vi.mocked(appendRuntimePolicy).mock.calls[1]).toEqual(
    vi.mocked(appendRuntimePolicy).mock.calls[0],
  );
});

it("disables data-scope save and hides stale references when permission lookup fails", async () => {
  const initial = newPolicyDefinition("data_scope_policy", "Data");
  if (initial.kind !== "data_scope_policy") throw new Error("fixture");
  render(
    <QueryClientProvider client={client()}>
      <RuntimePolicyEditor
        object={policyObject("data_scope_policy")}
        principal={principal}
        actions={["policy:read"]}
        initial={{ ...initial, permission_policies: [permissionChoice.reference] }}
        onSaved={vi.fn()}
      />
    </QueryClientProvider>,
  );
  await screen.findByText(permissionChoice.label);
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "策略权限规则固定版本" }));
  vi.mocked(dataScopePermissionChoices).mockRejectedValue(new Error("权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "重新查询策略范围选项" }));
  await screen.findByText("权限规则读取失败");
  expect(screen.queryByText(permissionChoice.label)).toBeNull();
  expect(screen.getByRole("button", { name: "保存策略固定版本" })).toBeDisabled();
  expect(appendRuntimePolicy).not.toHaveBeenCalled();
});

it("reads a historical policy and offers no authoring without its explicit action", async () => {
  library();
  await openFixed();
  expect(runtimePolicyVersion).toHaveBeenCalled();
  expect(screen.getByText("跨任务长期写入")).toBeVisible();
  expect(screen.queryByRole("button", { name: "新建策略档案" })).toBeNull();
  expect(screen.queryByRole("button", { name: "以此版本为基础编辑" })).toBeNull();
});

it("creates metadata then independently reads the confirmed object even outside the list page", async () => {
  const object = { ...policyObject(), id: "new-policy", current_version: null, revision: 1 };
  vi.mocked(runtimePolicyHistory).mockResolvedValue({ object, versions: [] });
  library(["memory_policy:read", "memory_policy:manage"]);
  fireEvent.click(screen.getByRole("button", { name: "新建策略档案" }));
  fireEvent.change(screen.getByLabelText("新策略标识"), { target: { value: "memory.rules" } });
  fireEvent.change(screen.getByLabelText("新策略名称"), { target: { value: "记忆规则" } });
  fireEvent.change(screen.getByLabelText("策略创建说明"), { target: { value: "合成验收" } });
  fireEvent.click(screen.getByRole("button", { name: "保存策略档案" }));
  await screen.findByText("当前没有可读取的策略版本");
  expect(runtimePolicyHistory).toHaveBeenCalledWith(
    "software-tenant",
    "memory_policy",
    "new-policy",
  );
  expect(screen.getByRole("button", { name: "新建策略版本" })).toBeVisible();
});

it("hides cached detail on refresh denial and hides editing when manage is revoked", async () => {
  const view = library(["memory_policy:read", "memory_policy:manage"]);
  await openFixed();
  expect(screen.getByRole("button", { name: "以此版本为基础编辑" })).toBeVisible();
  view.rerender(view.ui(["memory_policy:read"]));
  expect(screen.queryByRole("button", { name: "以此版本为基础编辑" })).toBeNull();
  vi.mocked(listRuntimePolicies).mockRejectedValue(new Error("读取权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "刷新策略库" }));
  await screen.findByText("策略列表读取失败");
  expect(screen.queryByText("仅任务记忆 · 固定版本 2")).toBeNull();
});

it("requires permission-rule read access before showing data-scope versions", async () => {
  library(["data_scope_policy:read"]);
  fireEvent.click(await screen.findByRole("button", { name: "查看策略 任务记忆规则" }));
  await screen.findByText("读取该策略版本需要关联权限规则的读取权限");
  expect(runtimePolicyHistory).not.toHaveBeenCalled();
});

it("uses separate tenant identity and removes cached details on tenant switch", async () => {
  const view = library();
  await openFixed();
  vi.mocked(listRuntimePolicies).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  view.rerender(
    view.ui(["memory_policy:read"], { ...principal, selected_tenant_id: "other-tenant" }),
  );
  await waitFor(() =>
    expect(listRuntimePolicies).toHaveBeenCalledWith("other-tenant", "memory_policy", undefined),
  );
  expect(screen.queryByText("仅任务记忆 · 固定版本 2")).toBeNull();
});

it("does not show policy authoring for service identities", async () => {
  const view = library(["memory_policy:read", "memory_policy:manage"]);
  view.rerender(
    view.ui(["memory_policy:read", "memory_policy:manage"], {
      ...principal,
      actor_type: "service",
    }),
  );
  await screen.findByRole("button", { name: "查看策略 任务记忆规则" });
  expect(screen.queryByRole("button", { name: "新建策略档案" })).toBeNull();
});

it("preserves exact decimal budgets through the model policy form", async () => {
  const object = policyObject("model_policy");
  render(
    <QueryClientProvider client={client()}>
      <RuntimePolicyEditor
        object={object}
        principal={principal}
        actions={[]}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("策略task预算"), { target: { value: "0.000001" } });
  fireEvent.change(screen.getByLabelText("策略版本修改说明"), { target: { value: "精确预算" } });
  fireEvent.click(screen.getByRole("button", { name: "保存策略固定版本" }));
  await screen.findByText("策略版本 3 已保存");
  expect(appendRuntimePolicy).toHaveBeenCalledWith(
    object,
    expect.objectContaining({
      budgets: {
        currency: "CNY",
        scale: 1000000,
        total: 500000000,
        daily: 100000000,
        round: 30000000,
        task: 1,
      },
    }),
    "精确预算",
    principal.csrf_token,
    expect.any(String),
  );
});

it("uses server cursors and removes the selected policy on paging", async () => {
  vi.mocked(listRuntimePolicies).mockImplementation((_tenant, kind, cursor) =>
    Promise.resolve({
      items: cursor ? [] : [policyObject(kind)],
      total: 51,
      next_cursor: "next-page",
    }),
  );
  library();
  await openFixed();
  fireEvent.click(screen.getByRole("button", { name: "下一页策略" }));
  await screen.findByText("策略分页游标重复，请重新查询");
  expect(screen.getByRole("button", { name: "下一页策略" })).toBeDisabled();
  expect(screen.queryByText("仅任务记忆 · 固定版本 2")).toBeNull();
});

it("immediately hides cached data-scope versions when permission-rule action is removed", async () => {
  const object = policyObject("data_scope_policy"),
    definition = newPolicyDefinition("data_scope_policy", "仅任务记忆");
  if (definition.kind !== "data_scope_policy") throw new Error("fixture kind");
  vi.mocked(runtimePolicyHistory).mockResolvedValue({
    object,
    versions: [
      policyVersion(object, { ...definition, permission_policies: [permissionChoice.reference] }),
    ],
  });
  const view = library(["data_scope_policy:read", "policy:read"]);
  await openFixed();
  view.rerender(view.ui(["data_scope_policy:read"]));
  expect(screen.getByText("读取该策略版本需要关联权限规则的读取权限")).toBeVisible();
  expect(screen.queryByText("仅任务记忆 · 固定版本 2")).toBeNull();
});

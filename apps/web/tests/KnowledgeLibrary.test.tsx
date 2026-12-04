import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { CreateKnowledgeForm, KnowledgeLibrary } from "../src/KnowledgeLibrary";
import { listAuthoringOrganizations, listAuthoringWorkspaces } from "../src/authoringScopeApi";
import type * as KnowledgeApi from "../src/knowledgeApi";
import {
  createKnowledge,
  getKnowledge,
  knowledgeSourceChoices,
  listKnowledge,
} from "../src/knowledgeApi";
import { choice, payload, principal, snapshot } from "./fixtures/knowledge";

vi.mock("../src/knowledgeApi", async (importOriginal) => ({
  ...(await importOriginal<typeof KnowledgeApi>()),
  createKnowledge: vi.fn(),
  getKnowledge: vi.fn(),
  knowledgeSourceChoices: vi.fn(),
  listKnowledge: vi.fn(),
}));
vi.mock("../src/authoringScopeApi", () => ({
  listAuthoringOrganizations: vi.fn(),
  listAuthoringWorkspaces: vi.fn(),
}));
const client = () =>
  new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } } });
const actions = ["knowledge_snapshot:read", "knowledge_snapshot:manage", "evidence:read"];
function library() {
  const queryClient = client();
  const ui = (grants = actions, actor = principal) => (
    <QueryClientProvider client={queryClient}>
      <KnowledgeLibrary principal={actor} actions={grants} />
    </QueryClientProvider>
  );
  return { ui, ...render(ui()) };
}
async function fillCreate() {
  fireEvent.change(screen.getByLabelText("新知识标识"), {
    target: { value: payload.metadata.business_key },
  });
  fireEvent.change(screen.getByLabelText("新知识名称"), {
    target: { value: payload.metadata.name },
  });
  fireEvent.change(screen.getByLabelText("知识创建说明"), {
    target: { value: payload.metadata.reason },
  });
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "固定知识来源 1" }));
  fireEvent.click(await screen.findByText(choice.label));
}
async function openDetail() {
  fireEvent.click(await screen.findByRole("button", { name: "查看知识 合成资料快照" }));
  await screen.findByText("合成资料快照 · 固定版本 1");
}
beforeEach(() => {
  vi.mocked(listAuthoringOrganizations).mockResolvedValue({
    items: [],
    total: 0,
    next_cursor: null,
  });
  vi.mocked(listAuthoringWorkspaces).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  vi.mocked(knowledgeSourceChoices).mockResolvedValue([choice]);
  vi.mocked(listKnowledge).mockResolvedValue({ items: [snapshot], total: 1, next_cursor: null });
  vi.mocked(getKnowledge).mockResolvedValue(snapshot);
  vi.mocked(createKnowledge).mockResolvedValue(snapshot);
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("creates one snapshot with real selected references, then independently reads its receipt", async () => {
  const view = library();
  fireEvent.click(screen.getByRole("button", { name: "新建知识快照" }));
  await fillCreate();
  fireEvent.click(screen.getByRole("button", { name: "保存知识快照" }));
  await screen.findByText("知识快照 合成资料快照 已保存");
  await screen.findByText("合成资料快照 · 固定版本 1");
  expect(createKnowledge).toHaveBeenCalledWith(
    principal.selected_tenant_id,
    payload,
    principal.csrf_token,
    expect.any(String),
  );
  expect(getKnowledge).toHaveBeenCalledWith(snapshot.tenant_id, snapshot.id, {
    checksum: snapshot.checksum,
    version: 1,
  });
  view.rerender(view.ui(["knowledge_snapshot:read", "knowledge_snapshot:manage"]));
  expect(screen.queryByText("知识快照 合成资料快照 已保存")).toBeNull();
  expect(screen.queryByText("合成资料快照 · 固定版本 1")).toBeNull();
});

it("keeps the full original source body while retrying after options refresh", async () => {
  vi.mocked(createKnowledge).mockRejectedValueOnce(new Error("响应丢失"));
  render(
    <QueryClientProvider client={client()}>
      <CreateKnowledgeForm principal={principal} actions={actions} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  await fillCreate();
  fireEvent.click(screen.getByRole("button", { name: "保存知识快照" }));
  await screen.findByText("知识档案尚未确认保存");
  vi.mocked(knowledgeSourceChoices).mockResolvedValue([
    { ...choice, reference: { ...choice.reference, checksum: "f".repeat(64) } },
  ]);
  fireEvent.click(screen.getByRole("button", { name: "刷新知识来源" }));
  await waitFor(() => expect(knowledgeSourceChoices).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("来源标识 1")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试保存同一档案" }));
  await waitFor(() => expect(createKnowledge).toHaveBeenCalledTimes(2));
  expect(vi.mocked(createKnowledge).mock.calls[1]).toEqual(
    vi.mocked(createKnowledge).mock.calls[0],
  );
});

it("rejects duplicate sources before metadata is frozen or a write is attempted", async () => {
  render(
    <QueryClientProvider client={client()}>
      <CreateKnowledgeForm principal={principal} actions={actions} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  await fillCreate();
  fireEvent.click(screen.getByRole("button", { name: "增加知识来源" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "固定知识来源 2" }));
  fireEvent.click((await screen.findAllByText(choice.label)).at(-1)!);
  fireEvent.click(screen.getByRole("button", { name: "保存知识快照" }));
  await screen.findByText("知识档案尚未确认保存");
  expect(createKnowledge).not.toHaveBeenCalled();
  expect(screen.getByLabelText("新知识名称")).toBeEnabled();
});

it("binds an artifact version to its exact workspace instead of widening the snapshot", async () => {
  const org = {
    id: "org",
    tenant_id: snapshot.tenant_id,
    business_key: "org",
    name: "验收组织",
    parent_id: null,
    status: "active" as const,
    version: 1,
  };
  const workspace = {
    id: "space",
    tenant_id: snapshot.tenant_id,
    organization_id: org.id,
    business_key: "space",
    name: "验收空间",
    status: "active" as const,
    version: 1,
  };
  const source = {
    ...choice,
    key: "artifact:source-artifact:3",
    label: "成果 · 合成原件 · 版本 3",
    scope: { tenant_id: snapshot.tenant_id, organization_id: org.id, workspace_id: workspace.id },
    reference: {
      ...choice.reference,
      kind: "artifact" as const,
      artifact_id: "source-artifact",
      artifact_version: 3,
      evidence_id: null,
    },
  };
  vi.mocked(listAuthoringOrganizations).mockResolvedValue({
    items: [org],
    total: 1,
    next_cursor: null,
  });
  vi.mocked(listAuthoringWorkspaces).mockResolvedValue({
    items: [workspace],
    total: 1,
    next_cursor: null,
  });
  vi.mocked(knowledgeSourceChoices).mockResolvedValue([source]);
  render(
    <QueryClientProvider client={client()}>
      <CreateKnowledgeForm principal={principal} actions={["artifact:read"]} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("新知识标识"), {
    target: { value: payload.metadata.business_key },
  });
  fireEvent.change(screen.getByLabelText("新知识名称"), {
    target: { value: payload.metadata.name },
  });
  fireEvent.change(screen.getByLabelText("知识创建说明"), {
    target: { value: payload.metadata.reason },
  });
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "新知识所属组织" }));
  fireEvent.click(await screen.findByText(org.name));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "新知识所属空间" }));
  fireEvent.click(await screen.findByText(workspace.name));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "固定知识来源 1" }));
  fireEvent.click(await screen.findByText(source.label));
  fireEvent.click(screen.getByRole("button", { name: "保存知识快照" }));
  await waitFor(() => expect(createKnowledge).toHaveBeenCalledTimes(1));
  expect(createKnowledge).toHaveBeenCalledWith(
    snapshot.tenant_id,
    {
      metadata: { ...payload.metadata, organization_id: org.id, workspace_id: workspace.id },
      sources: [source.reference],
    },
    principal.csrf_token,
    expect.any(String),
  );
});

it("hides stale source choices and rejects a new save after source lookup denial", async () => {
  render(
    <QueryClientProvider client={client()}>
      <CreateKnowledgeForm principal={principal} actions={actions} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  await fillCreate();
  vi.mocked(knowledgeSourceChoices).mockRejectedValue(new Error("来源权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "刷新知识来源" }));
  await screen.findByText("知识来源读取失败");
  expect(screen.queryByText(choice.label)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "保存知识快照" }));
  await screen.findByText("知识档案尚未确认保存");
  expect(createKnowledge).not.toHaveBeenCalled();
});

it("shows actual source time and separates evidence from artifact references", async () => {
  library();
  await openDetail();
  expect(screen.getByText("审计证据")).toBeVisible();
  expect(screen.getByText("2026-10-14T01:00:00Z")).toBeVisible();
  expect(screen.getByText("装配引用")).toBeVisible();
  expect(screen.queryByText("检索验证通过")).toBeNull();
});

it("hides cached details on refresh denial", async () => {
  library();
  await openDetail();
  vi.mocked(listKnowledge).mockRejectedValue(new Error("快照读取权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "刷新知识快照库" }));
  await screen.findByText("知识快照列表读取失败");
  expect(screen.queryByText("合成资料快照 · 固定版本 1")).toBeNull();
});

it("hides cached knowledge immediately when a referenced source action is removed", async () => {
  const view = library();
  await openDetail();
  view.rerender(view.ui(["knowledge_snapshot:read"]));
  expect(screen.queryByText("合成资料快照 · 固定版本 1")).toBeNull();
  expect(screen.queryByRole("button", { name: "查看知识 合成资料快照" })).toBeNull();
});

it("uses server cursors and clears selection when paging", async () => {
  vi.mocked(listKnowledge).mockImplementation((_tenant, cursor) =>
    Promise.resolve({ items: cursor ? [] : [snapshot], total: 51, next_cursor: "next" }),
  );
  library();
  await openDetail();
  fireEvent.click(screen.getByRole("button", { name: "下一页知识" }));
  await screen.findByText("知识分页游标重复，请重新查询");
  expect(screen.getByRole("button", { name: "下一页知识" })).toBeDisabled();
  expect(screen.queryByText("合成资料快照 · 固定版本 1")).toBeNull();
});

it("separates tenant caches and excludes service identities from authoring", async () => {
  const view = library();
  await openDetail();
  vi.mocked(listKnowledge).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  view.rerender(
    view.ui(actions, { ...principal, actor_type: "service", selected_tenant_id: "other-tenant" }),
  );
  await waitFor(() => expect(listKnowledge).toHaveBeenCalledWith("other-tenant", undefined));
  expect(screen.queryByRole("button", { name: "新建知识快照" })).toBeNull();
  expect(screen.queryByText("合成资料快照 · 固定版本 1")).toBeNull();
});

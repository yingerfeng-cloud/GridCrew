import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import {
  ConnectorEnvironmentLibrary,
  CreateEnvironmentForm,
  ReviseEnvironmentForm,
} from "../src/ConnectorEnvironmentLibrary";
import { listAuthoringOrganizations, listAuthoringWorkspaces } from "../src/authoringScopeApi";
import type * as EnvironmentApi from "../src/connectorEnvironmentApi";
import {
  connectorTargetChoices,
  createConnectorEnvironment,
  environmentConnectorChoices,
  getConnectorEnvironment,
  listConnectorEnvironments,
  reviseConnectorEnvironment,
} from "../src/connectorEnvironmentApi";
import {
  connector,
  environment,
  payload,
  principal,
  target,
  publicationConnector,
  publicationTarget,
  publicationEnvironment,
} from "./fixtures/connector-environments";

vi.mock("../src/connectorEnvironmentApi", async (importOriginal) => ({
  ...(await importOriginal<typeof EnvironmentApi>()),
  connectorTargetChoices: vi.fn(),
  createConnectorEnvironment: vi.fn(),
  environmentConnectorChoices: vi.fn(),
  getConnectorEnvironment: vi.fn(),
  listConnectorEnvironments: vi.fn(),
  reviseConnectorEnvironment: vi.fn(),
}));
vi.mock("../src/authoringScopeApi", () => ({
  listAuthoringOrganizations: vi.fn(),
  listAuthoringWorkspaces: vi.fn(),
}));
const client = () =>
  new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } } });
const actions = ["connector:read", "connector:manage"];
function library(grants = actions) {
  const queryClient = client();
  const ui = (value = grants, actor = principal) => (
    <QueryClientProvider client={queryClient}>
      <ConnectorEnvironmentLibrary principal={actor} actions={value} />
    </QueryClientProvider>
  );
  return { ui, ...render(ui()) };
}
beforeEach(() => {
  vi.mocked(listAuthoringOrganizations).mockResolvedValue({
    items: [],
    total: 0,
    next_cursor: null,
  });
  vi.mocked(listAuthoringWorkspaces).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  vi.mocked(connectorTargetChoices).mockResolvedValue([target]);
  vi.mocked(environmentConnectorChoices).mockResolvedValue([connector]);
  vi.mocked(listConnectorEnvironments).mockResolvedValue({
    items: [environment],
    total: 1,
    next_cursor: null,
  });
  vi.mocked(getConnectorEnvironment).mockImplementation((_tenant, _id, version) =>
    Promise.resolve({
      ...environment,
      reference: { ...environment.reference, version: version ?? environment.current_version },
    }),
  );
  vi.mocked(createConnectorEnvironment).mockResolvedValue({
    ...environment,
    current_version: 1,
    reference: { ...environment.reference, version: 1 },
  });
  vi.mocked(reviseConnectorEnvironment).mockResolvedValue({
    ...environment,
    current_version: 3,
    reference: { ...environment.reference, version: 3 },
  });
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
async function choose() {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "环境受控目标" }));
  fireEvent.click(
    await screen.findByText(`${target.target_key} · 只读资料`, {
      selector: ".ant-select-item-option-content",
    }),
  );
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "环境连接器固定版本" }));
  fireEvent.click(await screen.findByText(connector.label));
}
async function fillCreate() {
  fireEvent.change(screen.getByLabelText("新环境标识"), {
    target: { value: payload.metadata.business_key },
  });
  fireEvent.change(screen.getByLabelText("新环境名称"), {
    target: { value: payload.metadata.name },
  });
  fireEvent.change(screen.getByLabelText("环境创建说明"), {
    target: { value: payload.metadata.reason },
  });
  await choose();
}
async function openDetail() {
  fireEvent.click(await screen.findByRole("button", { name: "查看环境 合成资料环境" }));
  await screen.findByText("合成资料环境 · 固定环境版本 2");
}

it("shows the isolated publication purpose and saves only environment metadata", async () => {
  vi.mocked(connectorTargetChoices).mockResolvedValue([publicationTarget]);
  vi.mocked(environmentConnectorChoices).mockResolvedValue([publicationConnector]);
  vi.mocked(reviseConnectorEnvironment).mockResolvedValue({
    ...publicationEnvironment,
    current_version: 3,
    reference: { ...publicationEnvironment.reference, version: 3 },
  });
  render(
    <QueryClientProvider client={client()}>
      <ReviseEnvironmentForm
        object={publicationEnvironment}
        principal={principal}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />
    </QueryClientProvider>,
  );
  await screen.findByText("登记环境不会执行发布");
  expect(screen.getByText("隔离文档发布")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("环境修订说明"), { target: { value: "登记隔离目标" } });
  fireEvent.click(screen.getByRole("button", { name: "保存环境新版本" }));
  await waitFor(() =>
    expect(reviseConnectorEnvironment).toHaveBeenCalledWith(
      publicationEnvironment,
      publicationConnector.dependency,
      publicationTarget,
      "登记隔离目标",
      principal.csrf_token,
      expect.any(String),
    ),
  );
  expect(screen.queryByRole("button", { name: "执行发布" })).toBeNull();
});

it("creates reviewed references and independently reads the saved environment", async () => {
  library();
  fireEvent.click(screen.getByRole("button", { name: "新建连接环境" }));
  await fillCreate();
  fireEvent.click(screen.getByRole("button", { name: "保存连接环境" }));
  await screen.findByText("连接环境 合成资料环境 已保存");
  expect(createConnectorEnvironment).toHaveBeenCalledWith(
    environment.tenant_id,
    payload,
    target,
    principal.csrf_token,
    expect.any(String),
  );
  await waitFor(() =>
    expect(getConnectorEnvironment).toHaveBeenCalledWith(environment.tenant_id, environment.id),
  );
  expect(screen.queryByLabelText("API Key")).toBeNull();
});
it("uses the exact chosen scope to load target enrollment", async () => {
  const org = {
    id: "org",
    tenant_id: environment.tenant_id,
    business_key: "org",
    name: "验收组织",
    parent_id: null,
    status: "active" as const,
    version: 1,
  };
  vi.mocked(listAuthoringOrganizations).mockResolvedValue({
    items: [org],
    total: 1,
    next_cursor: null,
  });
  render(
    <QueryClientProvider client={client()}>
      <CreateEnvironmentForm principal={principal} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "新环境所属组织" }));
  fireEvent.click(await screen.findByText(org.name));
  await waitFor(() =>
    expect(connectorTargetChoices).toHaveBeenCalledWith({
      tenant_id: environment.tenant_id,
      organization_id: org.id,
      workspace_id: null,
    }),
  );
});

it("clears an opened target popup after target authorization fails", async () => {
  render(
    <QueryClientProvider client={client()}>
      <CreateEnvironmentForm principal={principal} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "环境受控目标" }));
  await screen.findByText(`${target.target_key} · 只读资料`, {
    selector: ".ant-select-item-option-content",
  });
  vi.mocked(connectorTargetChoices).mockRejectedValue(new Error("目标权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "刷新环境配置选项" }));
  await screen.findByText("受控目标读取失败");
  expect(screen.queryByText(`${target.target_key} · 只读资料`)).toBeNull();
  expect(createConnectorEnvironment).not.toHaveBeenCalled();
});
it("refuses creation when no target is enrolled instead of inventing a default", async () => {
  vi.mocked(connectorTargetChoices).mockResolvedValue([]);
  render(
    <QueryClientProvider client={client()}>
      <CreateEnvironmentForm principal={principal} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  await screen.findByText("当前范围尚无已登记目标，需由管理员在服务端登记");
  fireEvent.change(screen.getByLabelText("新环境标识"), { target: { value: "environment" } });
  fireEvent.change(screen.getByLabelText("新环境名称"), { target: { value: "环境" } });
  fireEvent.change(screen.getByLabelText("环境创建说明"), { target: { value: "配置" } });
  fireEvent.click(screen.getByRole("button", { name: "保存连接环境" }));
  await screen.findByText("环境档案尚未确认保存");
  expect(createConnectorEnvironment).not.toHaveBeenCalled();
});
it("preserves the full create payload through an unknown response and refreshed target metadata", async () => {
  vi.mocked(createConnectorEnvironment).mockRejectedValueOnce(new Error("响应丢失"));
  render(
    <QueryClientProvider client={client()}>
      <CreateEnvironmentForm principal={principal} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  await fillCreate();
  fireEvent.click(screen.getByRole("button", { name: "保存连接环境" }));
  await screen.findByText("环境档案尚未确认保存");
  vi.mocked(connectorTargetChoices).mockResolvedValue([
    { ...target, target_checksum: "9".repeat(64) },
  ]);
  fireEvent.click(screen.getByRole("button", { name: "刷新环境配置选项" }));
  await waitFor(() => expect(connectorTargetChoices).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole("button", { name: "重试保存同一档案" }));
  await waitFor(() => expect(createConnectorEnvironment).toHaveBeenCalledTimes(2));
  expect(vi.mocked(createConnectorEnvironment).mock.calls[1]).toEqual(
    vi.mocked(createConnectorEnvironment).mock.calls[0],
  );
});
it("pins the original object revision when retrying a failed revision response", async () => {
  vi.mocked(reviseConnectorEnvironment).mockRejectedValueOnce(new Error("响应丢失"));
  const queryClient = client();
  const ui = (revision: number) => (
    <QueryClientProvider client={queryClient}>
      <ReviseEnvironmentForm
        object={{ ...environment, revision }}
        principal={principal}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />
    </QueryClientProvider>
  );
  const view = render(ui(3));
  await screen.findByText(target.target_checksum);
  fireEvent.change(screen.getByLabelText("环境修订说明"), { target: { value: "修订配置" } });
  fireEvent.click(screen.getByRole("button", { name: "保存环境新版本" }));
  await screen.findByText("环境修订尚未确认保存");
  view.rerender(ui(99));
  fireEvent.click(screen.getByRole("button", { name: "重试保存同一环境版本" }));
  await screen.findByText("连接环境版本 3 已保存");
  expect(vi.mocked(reviseConnectorEnvironment).mock.calls[1]).toEqual(
    vi.mocked(reviseConnectorEnvironment).mock.calls[0],
  );
});
it("reads one exact historical version and never falls back after a missing version", async () => {
  library(["connector:read"]);
  await openDetail();
  fireEvent.change(screen.getByRole("spinbutton", { name: "指定环境版本号" }), {
    target: { value: "1" },
  });
  fireEvent.click(screen.getByRole("button", { name: "读取指定环境版本" }));
  await screen.findByText("合成资料环境 · 固定环境版本 1");
  vi.mocked(getConnectorEnvironment).mockImplementation((_tenant, _id, version) =>
    version === 9 ? Promise.reject(new Error("版本不存在")) : Promise.resolve(environment),
  );
  fireEvent.change(screen.getByRole("spinbutton", { name: "指定环境版本号" }), {
    target: { value: "9" },
  });
  fireEvent.click(screen.getByRole("button", { name: "读取指定环境版本" }));
  await screen.findByText("指定环境版本读取失败");
  expect(screen.queryByText("合成资料环境 · 固定环境版本 1")).toBeNull();
  expect(screen.queryByRole("button", { name: "修订当前环境" })).toBeNull();
});
it("removes cached detail on current list denial", async () => {
  library();
  await openDetail();
  vi.mocked(listConnectorEnvironments).mockRejectedValue(new Error("权限已撤销"));
  fireEvent.click(screen.getByRole("button", { name: "刷新连接环境" }));
  await screen.findByText("连接环境列表读取失败");
  expect(screen.queryByText("合成资料环境 · 固定环境版本 2")).toBeNull();
});
it("hides authoring as soon as manage is removed and isolates service identities", async () => {
  const view = library();
  await openDetail();
  view.rerender(view.ui(["connector:read"]));
  expect(screen.queryByRole("button", { name: "修订当前环境" })).toBeNull();
  view.rerender(view.ui(actions, { ...principal, actor_type: "service" }));
  expect(screen.queryByRole("button", { name: "新建连接环境" })).toBeNull();
});
it("resets selected detail across tenant switches and page cursors", async () => {
  vi.mocked(listConnectorEnvironments).mockImplementation((_tenant, cursor) =>
    Promise.resolve({ items: cursor ? [] : [environment], total: 51, next_cursor: "next" }),
  );
  const view = library();
  await openDetail();
  fireEvent.click(screen.getByRole("button", { name: "下一页环境" }));
  await screen.findByText("环境分页游标重复，请重新查询");
  expect(screen.queryByText("合成资料环境 · 固定环境版本 2")).toBeNull();
  vi.mocked(listConnectorEnvironments).mockResolvedValue({
    items: [],
    total: 0,
    next_cursor: null,
  });
  view.rerender(view.ui(actions, { ...principal, selected_tenant_id: "other-tenant" }));
  await waitFor(() =>
    expect(listConnectorEnvironments).toHaveBeenCalledWith("other-tenant", undefined),
  );
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { NewRegistryObjectForm, RegistryVersionEditor } from "../src/RegistryAuthoring";
import {
  listAuthoringOrganizations as listOrganizations,
  listAuthoringWorkspaces as listWorkspaces,
} from "../src/authoringScopeApi";
import {
  createRegistryObject,
  createRegistryVersion,
  registryDependencyChoices,
  registryImplementations,
} from "../src/registryAuthoringApi";
import { implementation, object, principal, version } from "./fixtures/registry-authoring";

vi.mock("../src/authoringScopeApi", () => ({
  listAuthoringOrganizations: vi.fn(),
  listAuthoringWorkspaces: vi.fn(),
}));
vi.mock("../src/registryAuthoringApi", () => ({
  createRegistryObject: vi.fn(),
  createRegistryVersion: vi.fn(),
  registryDependencyChoices: vi.fn(),
  registryImplementations: vi.fn(),
}));

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
}
beforeEach(() => {
  vi.mocked(listOrganizations).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  vi.mocked(listWorkspaces).mockResolvedValue({ items: [], total: 0, next_cursor: null });
  vi.mocked(registryImplementations).mockResolvedValue([implementation]);
  vi.mocked(registryDependencyChoices).mockResolvedValue({});
  vi.mocked(createRegistryObject).mockResolvedValue(object);
  vi.mocked(createRegistryVersion).mockResolvedValue(version);
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("creates a self-owned capability object and opens only the confirmed receipt", async () => {
  const created = vi.fn();
  render(
    <QueryClientProvider client={client()}>
      <NewRegistryObjectForm principal={principal} kind="tool" onCreated={created} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("新能力标识"), { target: { value: "software.inspect" } });
  fireEvent.change(screen.getByLabelText("新能力名称"), { target: { value: "文件读取工具" } });
  fireEvent.change(screen.getByLabelText("能力创建说明"), { target: { value: "合成资料核验" } });
  fireEvent.click(screen.getByRole("button", { name: "保存能力档案" }));
  await waitFor(() => expect(created).toHaveBeenCalledWith(object));
  expect(createRegistryObject).toHaveBeenCalledWith(
    "tool",
    object.tenant_id,
    expect.objectContaining({
      owner_principal_id: principal.principal_id,
      organization_id: null,
      workspace_id: null,
    }),
    principal.csrf_token,
    expect.any(String),
  );
});

it("retains exact create parameters and operation after an unconfirmed response", async () => {
  vi.mocked(createRegistryObject).mockRejectedValueOnce(new Error("响应丢失"));
  render(
    <QueryClientProvider client={client()}>
      <NewRegistryObjectForm principal={principal} kind="tool" onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("新能力标识"), { target: { value: object.business_key } });
  fireEvent.change(screen.getByLabelText("新能力名称"), { target: { value: object.name } });
  fireEvent.change(screen.getByLabelText("能力创建说明"), { target: { value: "合成资料核验" } });
  fireEvent.click(screen.getByRole("button", { name: "保存能力档案" }));
  await screen.findByText("能力档案尚未确认保存");
  expect(screen.getByLabelText("新能力名称")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试保存同一档案" }));
  await waitFor(() => expect(createRegistryObject).toHaveBeenCalledTimes(2));
  expect(vi.mocked(createRegistryObject).mock.calls[1]).toEqual(
    vi.mocked(createRegistryObject).mock.calls[0],
  );
});

async function chooseImplementation() {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "选择受控实现" }));
  fireEvent.click(await screen.findByText(implementation.name));
  await waitFor(() => expect(registryDependencyChoices).toHaveBeenCalled());
  fireEvent.change(screen.getByLabelText("能力版本用途"), { target: { value: "核验合成资料" } });
  fireEvent.change(screen.getByLabelText("能力版本修改说明"), { target: { value: "收紧边界" } });
}
it("appends a fixed version and displays only the actual save receipt", async () => {
  const saved = vi.fn().mockResolvedValue(undefined);
  render(
    <QueryClientProvider client={client()}>
      <RegistryVersionEditor object={object} principal={principal} onSaved={saved} />
    </QueryClientProvider>,
  );
  await chooseImplementation();
  fireEvent.change(screen.getByLabelText("能力禁止动作"), {
    target: { value: "改写原件\n外发客户资料" },
  });
  fireEvent.click(screen.getByRole("button", { name: "保存固定版本" }));
  await screen.findByText("固定版本 3 已保存");
  expect(saved).toHaveBeenCalledTimes(1);
  expect(createRegistryVersion).toHaveBeenCalledWith(
    object,
    implementation,
    object.name,
    expect.objectContaining({ forbidden_actions: ["改写原件", "外发客户资料"] }),
    [],
    "收紧边界",
    principal.csrf_token,
    expect.any(String),
  );
  expect(screen.queryByText("运行验证通过")).toBeNull();
});

it("does not silently submit changed revisions when retrying an unknown save", async () => {
  vi.mocked(createRegistryVersion).mockRejectedValueOnce(new Error("响应丢失"));
  const queryClient = client();
  const ui = (revision: number) => (
    <QueryClientProvider client={queryClient}>
      <RegistryVersionEditor
        object={{ ...object, revision }}
        principal={principal}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />
    </QueryClientProvider>
  );
  const view = render(ui(object.revision));
  await chooseImplementation();
  fireEvent.click(screen.getByRole("button", { name: "保存固定版本" }));
  await screen.findByText("新版本尚未确认保存");
  view.rerender(ui(99));
  expect(screen.getByLabelText("能力版本用途")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试保存同一版本" }));
  await screen.findByText("固定版本 3 已保存");
  expect(vi.mocked(createRegistryVersion).mock.calls[1]).toEqual(
    vi.mocked(createRegistryVersion).mock.calls[0],
  );
});

it("blocks a version without every required fixed dependency", async () => {
  vi.mocked(registryImplementations).mockResolvedValue([
    {
      ...implementation,
      required_bindings: [{ kind: "connector", binding_id: "software.connector.v1" }],
    },
  ]);
  vi.mocked(registryDependencyChoices).mockResolvedValue({ "connector:software.connector.v1": [] });
  render(
    <QueryClientProvider client={client()}>
      <RegistryVersionEditor object={object} principal={principal} onSaved={vi.fn()} />
    </QueryClientProvider>,
  );
  await chooseImplementation();
  fireEvent.click(screen.getByRole("button", { name: "保存固定版本" }));
  await screen.findByText("新版本尚未确认保存");
  expect(createRegistryVersion).not.toHaveBeenCalled();
});

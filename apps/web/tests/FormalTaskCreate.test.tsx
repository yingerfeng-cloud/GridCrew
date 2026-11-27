import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  isInaccessible,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { FormalTaskCreate } from "../src/FormalTaskCreate";
import { fixture as f, response, url, type Fetch } from "./formalTaskTestFixture";
const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  clients.forEach((c) => c.clear());
  clients.length = 0;
  vi.unstubAllGlobals();
});

function server(options: { lost?: boolean; postStatus?: number; readDenied?: boolean } = {}) {
  let lose = options.lost,
    gray = false,
    denied = false;
  const fetch = vi.fn<Fetch>((input, init) => {
    const path = url(input).pathname;
    const reject = () =>
      Promise.resolve(
        response({ error: { code: "GC-AUTHZ-DENIED", message: "当前权限已撤销" } }, 403),
      );
    if (init?.method === "POST") {
      if (lose) {
        lose = false;
        return Promise.reject(new TypeError("提交后连接丢失"));
      }
      if (options.postStatus)
        return Promise.resolve(
          response({ error: { code: "GC-INVALID", message: "输入未被受理" } }, options.postStatus),
        );
      return Promise.resolve(response(f.task, 202, { Location: f.location }));
    }
    if (denied) return reject();
    if (path === "/api/v1/me/authorization-scope") return Promise.resolve(response(f.authority));
    if (path === "/api/v1/workspaces") return Promise.resolve(response(f.workspaces));
    if (path === "/api/v1/artifacts") return Promise.resolve(response(f.artifacts));
    if (path.endsWith("/formal-task-targets"))
      return Promise.resolve(response(gray ? f.gray_targets : f.targets));
    if (path.endsWith("/versions"))
      return Promise.resolve(response(f.versions[path.split("/").at(-2)!]));
    if (path === f.location)
      return options.readDenied ? reject() : Promise.resolve(response(f.task));
    return Promise.resolve(response({ items: [], total: 0, next_cursor: null }));
  });
  vi.stubGlobal("fetch", fetch);
  return {
    fetch,
    gray: () => {
      gray = true;
    },
    deny: () => {
      denied = true;
    },
  };
}

function view(onCreated = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  render(
    <QueryClientProvider client={client}>
      <FormalTaskCreate principal={f.principal} onCreated={onCreated} />
    </QueryClientProvider>,
  );
  return { client, onCreated };
}

async function select(name: string, label: string) {
  const input = screen.getByRole("combobox", { name });
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.mouseDown(input);
  let selected: HTMLElement | undefined;
  await waitFor(() => {
    const visible = screen
      .getAllByText(label, { selector: ".ant-select-item-option-content" })
      .filter(
        (node) =>
          !isInaccessible(node) &&
          node.closest<HTMLElement>(".ant-select-dropdown")?.style.pointerEvents !== "none",
      );
    expect(visible).toHaveLength(1);
    selected = visible[0];
  });
  fireEvent.click(selected!);
  fireEvent.keyDown(input, { key: "Escape" });
}

async function reference(label: string, ref: typeof f.request.goal_input) {
  const artifact = f.artifacts.items.find((a) => a.id === ref.artifact_id)!;
  await select(label + "成果", `${artifact.title} · ${artifact.business_key}`);
  await select(label + "版本", `版本 ${ref.artifact_version} · ${ref.checksum.slice(0, 12)}`);
}

async function prepare() {
  await screen.findByRole("textbox", { name: "员工任务标识" });
  const space = f.workspaces.items.find((w) => w.id === f.request.workspace_id)!;
  await select("员工任务业务空间", space.name);
  const target = f.targets.items[0]!;
  await select(
    "任务数字员工版本",
    `${target.employee_name} · v${target.release_version} · 空间修订 ${target.activation_revision}`,
  );
  for (const [name, value] of [
    ["员工任务标识", f.request.business_key],
    ["员工任务目标", f.request.goal],
    ["员工任务验收批次", f.request.budget_round_key],
    ["员工任务发起理由", f.request.reason],
  ])
    fireEvent.change(screen.getByRole("textbox", { name }), { target: { value } });
  await reference("目标原件", f.request.goal_input);
  fireEvent.click(screen.getByRole("button", { name: "添加来源" }));
  await reference("来源 1", f.request.sources[0]!);
  await waitFor(() => expect(screen.getByRole("button", { name: "提交员工任务" })).toBeEnabled());
}

it("reads targets under the selected space and only creates after explicit complete input", async () => {
  const api = server();
  const { onCreated } = view();
  await screen.findByRole("combobox", { name: "员工任务业务空间" });
  const artifactQueries = () =>
    api.fetch.mock.calls
      .map(([input]) => url(input))
      .filter((u) => u.pathname === "/api/v1/artifacts");
  expect(artifactQueries()).toHaveLength(0);
  await prepare();
  expect(artifactQueries().map((u) => u.searchParams.get("workspace_id"))).toEqual([
    f.request.workspace_id,
  ]);
  expect(api.fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "提交员工任务" }));
  await screen.findByText("员工任务已创建并回读确认");
  expect(onCreated).toHaveBeenCalledWith(f.task);
  const writes = api.fetch.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(writes).toHaveLength(1);
  expect(JSON.parse(writes[0]![1]!.body as string)).toEqual(f.request);
  expect(
    api.fetch.mock.calls.some(([input]) =>
      url(input).pathname.startsWith("/api/v1/digital-employees"),
    ),
  ).toBe(false);
});

it("retries the original committed attempt after loss and gray without selecting the new version", async () => {
  const api = server({ lost: true });
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "提交员工任务" }));
  await screen.findByText("提交后连接丢失");
  expect(screen.queryByRole("button", { name: "修改后重新建单" })).toBeNull();
  expect(screen.getByRole("textbox", { name: "员工任务目标" })).toBeDisabled();
  api.gray();
  fireEvent.click(screen.getByRole("button", { name: "刷新当前建单资料" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "重试原员工任务请求" })).toBeEnabled(),
  );
  fireEvent.click(screen.getByRole("button", { name: "重试原员工任务请求" }));
  await screen.findByText("员工任务已创建并回读确认");
  const writes = api.fetch.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(writes).toHaveLength(2);
  expect(writes[0]![1]!.body).toBe(writes[1]![1]!.body);
  expect(writes[0]![1]!.headers).toEqual(writes[1]![1]!.headers);
});

it("allows editing only after a definite initial rejection", async () => {
  server({ postStatus: 422 });
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "提交员工任务" }));
  await screen.findByText("输入未被受理");
  fireEvent.click(screen.getByRole("button", { name: "修改后重新建单" }));
  expect(screen.getByRole("textbox", { name: "员工任务目标" })).toBeEnabled();
});

it("keeps a successful POST with denied readback in the original unknown attempt", async () => {
  server({ readDenied: true });
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "提交员工任务" }));
  await screen.findByText("当前权限已撤销");
  expect(screen.queryByText("员工任务已创建并回读确认")).toBeNull();
  expect(screen.queryByRole("button", { name: "修改后重新建单" })).toBeNull();
  expect(screen.getByRole("button", { name: "重试原员工任务请求" })).toBeEnabled();
});

it("clears a formerly successful result and form when current permission is revoked on focus", async () => {
  const api = server();
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "提交员工任务" }));
  await screen.findByText("员工任务已创建并回读确认");
  api.deny();
  fireEvent(window, new Event("focus"));
  await screen.findByText("当前权限已撤销");
  expect(screen.queryByText("员工任务已创建并回读确认")).toBeNull();
  expect(screen.queryByRole("textbox", { name: "员工任务目标" })).toBeNull();
});

it("requires independent approval at high risk and refuses duplicate immutable inputs", async () => {
  server();
  view();
  await prepare();
  await select("员工任务风险级别", "高");
  expect(screen.getByRole("checkbox", { name: "指派独立审批人" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "指派独立审批人" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "提交员工任务" })).toBeDisabled();
  await select("员工任务风险级别", "低");
  fireEvent.click(screen.getByRole("checkbox", { name: "指派独立审批人" }));
  await reference("来源 1", f.request.goal_input);
  await screen.findByText("目标与来源必须选择不同的成果版本");
  expect(screen.getByRole("button", { name: "提交员工任务" })).toBeDisabled();
});

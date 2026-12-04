import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  isInaccessible,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { FormalScheduleEditor, scheduleSpecError } from "../src/FormalScheduleEditor";
import { ScheduleManagement } from "../src/ScheduleManagement";
import type { AcceptedSchedule } from "../src/formalScheduleApi";
import type { CreateFormalScheduleRequest } from "@gridcrew/contracts";
import { fixture as f, response, url, type Fetch } from "./formalScheduleTestFixture";
const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  clients.forEach((c) => c.clear());
  clients.length = 0;
  vi.unstubAllGlobals();
});
function server(
  options: {
    lost?: boolean;
    readDenied?: boolean;
    postStatus?: number;
    revision?: boolean;
    fallbackService?: boolean;
  } = {},
) {
  let lost = options.lost,
    gray = !!options.revision,
    denied = false,
    readDenied = options.readDenied,
    rejection = options.postStatus;
  const authority = structuredClone(f.authority);
  if (options.fallbackService)
    authority.action_candidates = authority.action_candidates.filter(
      (a) => a !== "service_identity:read",
    );
  const fetch = vi.fn<Fetch>((input, init) => {
    const path = url(input).pathname;
    const reject = () =>
      Promise.resolve(
        response({ error: { code: "GC-AUTHZ-DENIED", message: "当前权限已撤销" } }, 403),
      );
    if (init?.method === "POST") {
      if (lost) {
        lost = false;
        return Promise.reject(new TypeError("计划已提交但连接丢失"));
      }
      if (rejection)
        return Promise.resolve(
          response({ error: { code: "GC-INVALID", message: "输入明确未受理" } }, rejection),
        );
      return Promise.resolve(
        response(
          options.revision ? f.revision_receipt : f.created_receipt,
          options.revision ? 202 : 201,
          { Location: f.location },
        ),
      );
    }
    if (denied) return reject();
    if (path === "/api/v1/me/authorization-scope") return Promise.resolve(response(authority));
    if (path === "/api/v1/workspaces") return Promise.resolve(response(f.workspaces));
    if (path === "/api/v1/artifacts") return Promise.resolve(response(f.artifacts));
    if (path === "/api/v1/service-identities") return Promise.resolve(response(f.services));
    if (path === "/api/v1/schedules")
      return Promise.resolve(response({ items: [f.created], total: 1, next_cursor: null }));
    if (path.endsWith("/sync"))
      return Promise.resolve(
        response({
          schedule_id: f.created.id,
          binding_revision: 1,
          binding_status: "paused",
          status: "pending",
          temporal_revision: null,
          temporal_status: null,
          differences: [],
          observed_at: "2026-10-21T00:00:00Z",
        }),
      );
    if (path.endsWith("/formal-schedule-targets"))
      return Promise.resolve(response(gray ? f.gray_targets : f.targets));
    if (path.endsWith("/versions"))
      return Promise.resolve(response(f.versions[path.split("/").at(-2)!]));
    if (path.includes("/control-receipts/"))
      return readDenied
        ? reject()
        : Promise.resolve(response(options.revision ? f.revision_receipt : f.created_receipt));
    if (path === f.location) return readDenied ? reject() : Promise.resolve(response(f.created));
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
    denyReads: () => {
      readDenied = true;
    },
    reject: (status?: number) => {
      rejection = status;
    },
  };
}
function view(revision = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  const onAccepted = vi.fn<(value: AcceptedSchedule) => void>();
  const rendered = render(
    <QueryClientProvider client={client}>
      <FormalScheduleEditor
        principal={f.principal}
        schedule={revision ? f.created : undefined}
        onAccepted={onAccepted}
      />
    </QueryClientProvider>,
  );
  return { client, onAccepted, rendered };
}
async function select(name: string, label: string) {
  const input = screen.getByRole("combobox", { name });
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.mouseDown(input);
  let item: HTMLElement | undefined;
  await waitFor(() => {
    const items = screen
      .getAllByText(label, { selector: ".ant-select-item-option-content" })
      .filter(
        (node) =>
          !isInaccessible(node) &&
          node.closest<HTMLElement>(".ant-select-dropdown")?.style.pointerEvents !== "none",
      );
    expect(items).toHaveLength(1);
    item = items[0];
  });
  fireEvent.click(item!);
  fireEvent.keyDown(input, { key: "Escape" });
}
async function reference(label: string, ref: typeof f.request.task.goal_input) {
  const a = f.artifacts.items.find((v) => v.id === ref.artifact_id)!;
  await select(label + "成果", `${a.title} · ${a.business_key}`);
  await select(label + "版本", `版本 ${ref.artifact_version} · ${ref.checksum.slice(0, 12)}`);
}
async function prepare(fallback = false) {
  await screen.findByRole("textbox", { name: "正式计划标识" });
  const w = f.workspaces.items.find((v) => v.id === f.request.task.workspace_id)!;
  await select("正式计划业务空间", w.name);
  const t = f.targets.items[0]!;
  await select(
    "正式计划员工版本",
    `${t.employee_name} · v${t.release_version} · 空间修订 ${t.activation_revision}`,
  );
  if (fallback)
    fireEvent.change(screen.getByRole("textbox", { name: "正式计划服务身份" }), {
      target: { value: f.request.service_principal_id },
    });
  else {
    const s = f.services.items[0]!;
    await select("正式计划服务身份", `${s.display_name} · ${s.business_key}`);
  }
  for (const [name, value] of [
    ["正式计划标识", f.request.task.business_key],
    ["正式计划任务目标", f.request.task.goal],
    ["正式计划验收批次", f.request.task.budget_round_key],
    ["正式计划操作原因", f.request.task.reason],
  ])
    fireEvent.change(screen.getByRole("textbox", { name }), { target: { value } });
  await reference("计划目标原件", f.request.task.goal_input);
  fireEvent.click(screen.getByRole("button", { name: "添加计划来源" }));
  await reference("计划来源 1", f.request.task.sources[0]!);
  await select("正式计划节奏", "固定间隔");
  if (f.request.spec.timing.kind !== "interval") throw new Error("fixture interval");
  fireEvent.change(screen.getByRole("spinbutton", { name: "正式计划间隔秒数" }), {
    target: { value: String(f.request.spec.timing.every_seconds) },
  });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "创建员工定时计划" })).toBeEnabled(),
  );
}
const posts = (fetch: ReturnType<typeof server>["fetch"]) =>
  fetch.mock.calls.filter(([, init]) => init?.method === "POST");

it("creates from current space versions under Schedule management without Task create permission", async () => {
  const api = server();
  const v = view();
  await prepare();
  expect(f.authority.action_candidates).not.toContain("task:create");
  expect(posts(api.fetch)).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  await screen.findByText("原计划配置请求已回读：pending");
  expect(JSON.parse(posts(api.fetch)[0]![1]!.body as string)).toEqual(f.request);
  expect(v.onAccepted).toHaveBeenCalledWith({ receipt: f.created_receipt, binding: f.created });
  expect(screen.queryByRole("button", { name: "创建另一项员工计划" })).toBeNull();
});
it("mounts formal creation and explicit revision in the actual Schedule page without the legacy goal-only editor", async () => {
  const api = server();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  render(
    <QueryClientProvider client={client}>
      <ScheduleManagement
        principal={f.principal}
        actionCandidates={f.authority.action_candidates}
      />
    </QueryClientProvider>,
  );
  await screen.findByRole("region", { name: "正式计划创建表单" });
  fireEvent.click(await screen.findByRole("button", { name: f.created.business_key }));
  const revision = await screen.findByRole("region", { name: "正式计划修订表单" });
  expect(await within(revision).findByRole("button", { name: "提交正式计划修订" })).toBeDisabled();
  expect(screen.queryByRole("textbox", { name: "修订任务目标" })).toBeNull();
  expect(posts(api.fetch)).toHaveLength(0);
});
it("keeps the original payload/key on retry across a gray change and later rejection", async () => {
  const api = server({ lost: true });
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  await screen.findByRole("button", { name: "重试原正式计划请求" });
  api.gray();
  fireEvent.click(screen.getByRole("button", { name: "刷新计划装配资料" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "重试原正式计划请求" })).toBeEnabled(),
  );
  fireEvent.click(screen.getByRole("button", { name: "重试原正式计划请求" }));
  await screen.findByText("原计划配置请求已回读：pending");
  const calls = posts(api.fetch);
  expect(calls).toHaveLength(2);
  expect(calls[1]![1]!.body).toBe(calls[0]![1]!.body);
  expect(calls[1]![1]!.headers).toEqual(calls[0]![1]!.headers);
  expect(
    (JSON.parse(calls[1]![1]!.body as string) as CreateFormalScheduleRequest).task
      .employee_release_id,
  ).toBe(f.request.task.employee_release_id);
});
it("does not unlock editing after a successful POST followed by denied reads", async () => {
  const api = server({ readDenied: true });
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  await screen.findByRole("button", { name: "重试原正式计划请求" });
  expect(screen.queryByRole("button", { name: "修改未受理的计划请求" })).toBeNull();
  api.reject(403);
  fireEvent.click(screen.getByRole("button", { name: "重试原正式计划请求" }));
  await screen.findByText("输入明确未受理");
  expect(screen.queryByRole("button", { name: "修改未受理的计划请求" })).toBeNull();
  expect(posts(api.fetch)[0]![1]!.body).toEqual(posts(api.fetch)[1]![1]!.body);
});
it("allows a fresh key only after a definite initial refusal", async () => {
  const api = server({ postStatus: 422 });
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  fireEvent.click(await screen.findByRole("button", { name: "修改未受理的计划请求" }));
  api.reject(undefined);
  const submit = await screen.findByRole("button", { name: "创建员工定时计划" });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await waitFor(() => expect(posts(api.fetch)).toHaveLength(2));
  expect(posts(api.fetch)[0]![1]!.headers).not.toEqual(posts(api.fetch)[1]![1]!.headers);
});
it("never reclassifies an already accepted configuration as uncommitted after later read/retry denial", async () => {
  const api = server();
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  await screen.findByText("原计划配置请求已回读：pending");
  api.denyReads();
  fireEvent.click(screen.getByRole("button", { name: "核对原计划控制状态" }));
  const retry = await screen.findByRole("button", { name: "重试原正式计划请求" });
  await waitFor(() => expect(retry).toBeEnabled());
  api.reject(403);
  fireEvent.click(retry);
  await screen.findByText("输入明确未受理");
  expect(screen.queryByRole("button", { name: "修改未受理的计划请求" })).toBeNull();
});
it("revises the same employee/scope with explicit current version while native revision is pending", async () => {
  const api = server({ revision: true });
  const v = view(true);
  await screen.findByRole("textbox", { name: "正式计划标识" });
  expect(screen.getByRole("textbox", { name: "正式计划标识" })).toBeDisabled();
  expect(screen.getByRole("textbox", { name: "正式计划服务身份" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "提交正式计划修订" })).toBeDisabled();
  const t = f.gray_targets.items[0]!;
  await select(
    "正式计划员工版本",
    `${t.employee_name} · v${t.release_version} · 空间修订 ${t.activation_revision}`,
  );
  fireEvent.change(screen.getByRole("textbox", { name: "正式计划操作原因" }), {
    target: { value: f.revision_request.task.reason },
  });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "提交正式计划修订" })).toBeEnabled(),
  );
  fireEvent.click(screen.getByRole("button", { name: "提交正式计划修订" }));
  await screen.findByText("原计划配置请求已回读：pending");
  expect(JSON.parse(posts(api.fetch)[0]![1]!.body as string)).toEqual(f.revision_request);
  expect(v.onAccepted.mock.calls[0]![0].binding.current_revision.revision).toBe(1);
});
it("hides the prior confirmation and form when current read authority is withdrawn on focus", async () => {
  const api = server();
  view();
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  await screen.findByText("原计划配置请求已回读：pending");
  api.deny();
  fireEvent.focus(window);
  await screen.findByText("当前权限已撤销");
  expect(screen.queryByText("原计划配置请求已回读：pending")).toBeNull();
  expect(screen.queryByRole("textbox", { name: "正式计划任务目标" })).toBeNull();
});
it("requires an explicit reload when the current plan changes during editing", async () => {
  const api = server({ revision: true });
  const v = view(true);
  await screen.findByRole("textbox", { name: "正式计划标识" });
  v.rendered.rerender(
    <QueryClientProvider client={v.client}>
      <FormalScheduleEditor
        principal={f.principal}
        schedule={f.revised}
        onAccepted={v.onAccepted}
      />
    </QueryClientProvider>,
  );
  await screen.findByText("计划已更新，请重新载入后修订");
  expect(screen.getByRole("button", { name: "提交正式计划修订" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "载入当前计划配置" }));
  expect(screen.getByRole("button", { name: "提交正式计划修订" })).toBeDisabled();
  expect(screen.getByRole("textbox", { name: "正式计划操作原因" })).toHaveValue("");
  expect(posts(api.fetch)).toHaveLength(0);
});
it("accepts an explicitly known service without granting global service-directory read permission", async () => {
  const api = server({ fallbackService: true });
  view();
  await prepare(true);
  expect(api.fetch.mock.calls.some(([i]) => url(i).pathname === "/api/v1/service-identities")).toBe(
    false,
  );
  fireEvent.click(screen.getByRole("button", { name: "创建员工定时计划" }));
  await screen.findByText("原计划配置请求已回读：pending");
});
it("blocks high risk self-approval, duplicate inputs and invalid timing before any POST", async () => {
  const api = server();
  view();
  await prepare();
  await select("正式计划风险级别", "高");
  expect(screen.getByRole("checkbox", { name: "计划任务指派独立审批人" })).toBeChecked();
  expect(screen.getByRole("button", { name: "创建员工定时计划" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox", { name: "正式计划审批人标识" }), {
    target: { value: f.principal.principal_id },
  });
  expect(screen.getByRole("button", { name: "创建员工定时计划" })).toBeDisabled();
  await reference("计划来源 1", f.request.task.goal_input);
  await screen.findByText("计划目标与来源必须使用不同的成果版本");
  fireEvent.change(screen.getByRole("textbox", { name: "正式计划时区" }), {
    target: { value: "Invalid/Zone" },
  });
  await screen.findByText("请填写有效时区");
  expect(posts(api.fetch)).toHaveLength(0);
});
it.each([
  { time_zone: "Not/AZone" },
  { timing: { kind: "interval" as const, every_seconds: 1 } },
  { max_backfill_occurrences: 101 },
  { start_at: "2026-11-01T00:00:00" },
  { start_at: "2026-11-02T00:00:00Z", end_at: "2026-11-01T00:00:00Z" },
])("rejects invalid schedule timing: %j", (value) =>
  expect(scheduleSpecError({ ...f.request.spec, ...value })).toBeTruthy(),
);

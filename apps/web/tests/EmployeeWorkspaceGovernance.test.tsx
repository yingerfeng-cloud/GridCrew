import type { CurrentPrincipal } from "@gridcrew/contracts";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { EmployeeWorkspaceGovernance } from "../src/EmployeeWorkspaceGovernance";
import type { CandidateHistoryView } from "../src/assemblyApi";
import type { ActivationReceipt, GovernanceContext } from "../src/employeeActivationApi";
import raw from "./fixtures/employee-activations.json";

type Step = { request: { reason: string }; receipt: ActivationReceipt; context: GovernanceContext };
const fixture = raw as unknown as {
  principal: CurrentPrincipal;
  histories: CandidateHistoryView[];
  initial: GovernanceContext;
  activate: Step;
};
const principal = fixture.principal;
const actions = [
  "digital_employee:read",
  "digital_employee:manage",
  "workspace:read",
  "workspace:update",
  "workspace_membership:manage",
  "employee_release:activate",
  "employee_release:rollback",
  "employee_release:revoke",
];
const response = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
const url = (v: RequestInfo | URL) =>
  new URL(typeof v === "string" ? v : v instanceof URL ? v.href : v.url);
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function api(lost = false) {
  let context = fixture.initial;
  let denied = false;
  let lose = lost;
  const body = (input: RequestInfo | URL) =>
    url(input).pathname === "/api/v1/workspaces"
      ? { items: context.workspaces, total: context.workspaces.length, next_cursor: null }
      : url(input).pathname.endsWith("workspace-activations")
        ? context.inventory
        : context.employee;
  const fetch = vi.fn<Fetch>((input, init) => {
    if (denied)
      return Promise.resolve(
        response({ error: { code: "GC-AUTHZ-DENIED", message: "当前权限已撤销" } }, 403),
      );
    if (init?.method === "POST") {
      context = fixture.activate.context;
      if (lose) {
        lose = false;
        return Promise.reject(new TypeError("connection lost after commit"));
      }
      return Promise.resolve(response(fixture.activate.receipt));
    }
    return Promise.resolve(response(body(input)));
  });
  vi.stubGlobal("fetch", fetch);
  return {
    fetch,
    deny: () => {
      denied = true;
    },
  };
}

function view(grants = actions) {
  const c = fixture.initial.employee;
  return (
    <EmployeeWorkspaceGovernance
      employeeId={c.id}
      organizationId={c.organization_id}
      principal={principal}
      actions={grants}
      selected={fixture.histories[0]}
      versions={fixture.histories}
    />
  );
}

async function prepare() {
  await screen.findByText(/当前修订 1/);
  for (const workspace of fixture.initial.workspaces) {
    const select = screen.getByRole("combobox", { name: "目标业务空间" });
    fireEvent.mouseDown(select);
    fireEvent.change(select, { target: { value: workspace.name } });
    fireEvent.click(
      await screen.findByText(workspace.name, { selector: ".ant-select-item-option-content" }),
    );
    fireEvent.keyDown(select, { key: "Escape" });
  }
  fireEvent.click(screen.getByRole("checkbox", { name: "同时设为员工默认建议版本" }));
  fireEvent.change(screen.getByRole("textbox", { name: "操作理由" }), {
    target: { value: fixture.activate.request.reason },
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "激活到所选空间" })).toBeEnabled());
}

it("reads actual state without performing an automatic configuration write", async () => {
  const server = api();
  render(view());
  await screen.findByText(/当前修订 1/);
  expect(screen.getByText("当前可读范围内尚无空间版本映射")).toBeVisible();
  expect(server.fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
});

it("shows committed receipt and refreshed state after explicitly selecting spaces and default", async () => {
  const server = api();
  render(view());
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "激活到所选空间" }));
  await screen.findByText("操作已提交并核对实际回执");
  await screen.findByText(/当前修订 2/);
  const writes = server.fetch.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(writes).toHaveLength(1);
  expect(JSON.parse(writes[0]?.[1]?.body as string)).toEqual(fixture.activate.request);
});

it("keeps an unknown original operation and retries its exact payload and headers", async () => {
  const server = api(true);
  render(view());
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "激活到所选空间" }));
  await screen.findByText("connection lost after commit");
  expect(screen.queryByText("操作已提交并核对实际回执")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "重试原操作" }));
  await screen.findByText("操作已提交并核对实际回执");
  const writes = server.fetch.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(writes).toHaveLength(2);
  expect(writes[0]?.[1]?.body).toBe(writes[1]?.[1]?.body);
  expect(writes[0]?.[1]?.headers).toEqual(writes[1]?.[1]?.headers);
});

it("clears the prior successful view on focus and shows a current permission denial", async () => {
  const server = api();
  render(view());
  await prepare();
  fireEvent.click(screen.getByRole("button", { name: "激活到所选空间" }));
  await screen.findByText(/当前修订 2/);
  server.deny();
  fireEvent(window, new Event("focus"));
  await screen.findByText("当前权限已撤销");
  expect(screen.queryByText("操作已提交并核对实际回执")).toBeNull();
  expect(screen.queryByText(/当前修订 2/)).toBeNull();
});

it("discards late read results after the current actor loses read actions", async () => {
  const pending: (() => void)[] = [];
  const c = fixture.initial;
  const fetch = vi.fn<Fetch>(
    (input) =>
      new Promise((resolve) =>
        pending.push(() =>
          resolve(
            response(
              url(input).pathname === "/api/v1/workspaces"
                ? { items: c.workspaces, total: 2, next_cursor: null }
                : url(input).pathname.endsWith("workspace-activations")
                  ? c.inventory
                  : c.employee,
            ),
          ),
        ),
      ),
  );
  vi.stubGlobal("fetch", fetch);
  const mounted = render(view());
  await waitFor(() => expect(pending).toHaveLength(3));
  mounted.rerender(view([]));
  pending.forEach((finish) => finish());
  await screen.findByText("当前身份缺少员工或空间读取权限");
  expect(screen.queryByText(/当前修订 1/)).toBeNull();
  expect(screen.queryByRole("button", { name: "激活到所选空间" })).toBeNull();
});

it("offers only state viewing when configuration actions are absent", async () => {
  api();
  render(view(["digital_employee:read", "workspace:read"]));
  await screen.findByText(/当前修订 1/);
  expect(screen.getByText("当前身份仅可查看空间版本。")).toBeVisible();
  expect(screen.queryByRole("textbox", { name: "操作理由" })).toBeNull();
  expect(screen.queryByRole("button", { name: "停用员工" })).toBeNull();
});

import type { CurrentPrincipal } from "@gridcrew/contracts";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { EmployeePublication } from "../src/EmployeePublication";
import type { PublicationSelection } from "../src/employeePublicationApi";
import type { EvaluationCandidate, EvaluationRun } from "../src/evaluationRunApi";
import fixture from "./fixtures/employee-publication.json";

const data = fixture.passed;
const selection: PublicationSelection = {
  candidate: data.candidate as EvaluationCandidate,
  result: { run: data.run as EvaluationRun, resultId: data.result_id },
};
const principal: CurrentPrincipal = {
  principal_id: data.operation.requested_by,
  selected_tenant_id: data.operation.reference.tenant_id,
  actor_type: "human",
  display_name: "软件测试发布者",
  csrf_token: "fixture",
  tenants: [],
};
const actions = [
  "employee_release:publish",
  "employee_release:read",
  "employee_assembly:read",
  "evaluation:read",
  "task:read",
  "execution:read",
  "evidence:read",
];
const response = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
type FetchFunction = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function api(unknown = false) {
  const d = unknown ? fixture.unknown : data;
  let denied = false;
  const fetch = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    (_, init) =>
      Promise.resolve(
        denied
          ? response({ error: { code: "GC-FORBIDDEN", message: "当前权限已撤销" } }, 403)
          : response(
              init?.method === "POST" ? d.operation : d.view,
              init?.method === "POST" ? 202 : 200,
            ),
      ),
  );
  vi.stubGlobal("fetch", fetch);
  return {
    fetch,
    deny: () => {
      denied = true;
    },
  };
}
function mount(grants = actions) {
  return render(
    <EmployeePublication selection={selection} principal={principal} actions={grants} />,
  );
}
async function submit() {
  const button = screen.getByRole("button", { name: /提交发布核验/ });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  await screen.findByText("请求已登记，等待核对发布回执");
}
async function complete() {
  await submit();
  fireEvent.click(screen.getByRole("button", { name: "刷新发布回执" }));
  await screen.findByText("员工版本已发布");
}

it("sends nothing automatically and requires a business receipt before showing publication", async () => {
  const { fetch } = api();
  mount();
  expect(fetch).not.toHaveBeenCalled();
  await submit();
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "刷新发布回执" }));
  await screen.findByText("员工版本已发布");
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(screen.getByText(/空间激活完成后方可/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /提交发布核验/ })).toBeDisabled();
});

it("shows original unknown reasons after native completion and allows an explicit new check", async () => {
  const { fetch } = api(true);
  mount();
  await submit();
  fireEvent.click(screen.getByRole("button", { name: "刷新发布回执" }));
  await screen.findByText("尚未满足发布条件");
  expect(screen.getByText("所选评测尚未全部达标")).toBeInTheDocument();
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  const first = new Headers(fetch.mock.calls[0]?.[1]?.headers).get("Idempotency-Key");
  fetch.mockRejectedValueOnce(new Error("explicit test stops after sending a new request"));
  const button = screen.getByRole("button", { name: /重新提交发布核验/ });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  await screen.findByText("发布请求或回执当前不可确认");
  expect(fetch).toHaveBeenCalledTimes(3);
  expect(new Headers(fetch.mock.calls[2]?.[1]?.headers).get("Idempotency-Key")).not.toBe(first);
});

it("reuses its key when the request response is lost", async () => {
  const fetch = vi
    .fn<FetchFunction>()
    .mockRejectedValueOnce(new Error("explicit unknown request outcome"))
    .mockResolvedValue(response(data.operation, 202));
  vi.stubGlobal("fetch", fetch);
  mount();
  fireEvent.click(screen.getByRole("button", { name: "提交发布核验" }));
  await screen.findByText("发布请求或回执当前不可确认");
  await submit();
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(new Headers(fetch.mock.calls[0]?.[1]?.headers).get("Idempotency-Key")).toBe(
    new Headers(fetch.mock.calls[1]?.[1]?.headers).get("Idempotency-Key"),
  );
});

it("hides a previous success on denied refresh and window focus without making an automatic write", async () => {
  const { fetch, deny } = api();
  mount();
  await complete();
  fireEvent(window, new Event("focus"));
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(2);
  deny();
  fireEvent.click(screen.getByRole("button", { name: "刷新发布回执" }));
  await screen.findByText("发布请求或回执当前不可确认");
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
});

it("removes old receipts when the tenant or publication permission changes", async () => {
  api();
  const view = mount();
  await complete();
  view.rerender(
    <EmployeePublication
      selection={selection}
      principal={principal}
      actions={actions.filter((v) => v !== "employee_release:publish")}
    />,
  );
  expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "提交发布核验" })).not.toBeInTheDocument();
  view.rerender(
    <EmployeePublication
      selection={selection}
      principal={{ ...principal, selected_tenant_id: "another-tenant" }}
      actions={actions}
    />,
  );
  expect(screen.queryByText("发布版本")).not.toBeInTheDocument();
});

it("discards a late original response after the selected candidate changes", async () => {
  let resolve!: (value: Response) => void;
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(response(data.operation, 202))
    .mockImplementationOnce(
      () =>
        new Promise<Response>((r) => {
          resolve = r;
        }),
    );
  vi.stubGlobal("fetch", fetch);
  const view = mount();
  await submit();
  fireEvent.click(screen.getByRole("button", { name: "刷新发布回执" }));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  view.rerender(
    <EmployeePublication
      selection={{ ...selection, candidate: { ...selection.candidate, checksum: "f".repeat(64) } }}
      principal={principal}
      actions={actions}
    />,
  );
  resolve(response(data.view));
  await waitFor(() => expect(screen.queryByText("员工版本已发布")).not.toBeInTheDocument());
});

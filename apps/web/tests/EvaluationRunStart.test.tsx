// Actual JSDOM controls with declared synthetic HTTP; no running frontend or model calls.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { EvaluationRunStart } from "../src/EvaluationRunStart";
import type { EvaluationStartAttempt } from "../src/evaluationStartApi";
import { approvalDocumentBindings } from "../src/evaluationRuntimeBindings";
import {
  startResponse as json,
  startVectors as legacyStartVectors,
} from "./evaluationStartVectors";
import { installEvaluationBrowser } from "./fixtures/evaluationBrowser";

const actions = [
  "evaluation:run",
  "task:create",
  "evaluation:read",
  "employee_assembly:read",
  "employee_release:read",
];
let restoreBrowser: () => void;
beforeEach(() => {
  restoreBrowser = installEvaluationBrowser();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  restoreBrowser();
});
function startVectors() {
  const f = legacyStartVectors();
  f.run.runtime_bindings = approvalDocumentBindings();
  return f;
}
function mount(checked = true, grants = actions) {
  const f = startVectors();
  const original = { current: null as EvaluationStartAttempt | null };
  const onLockChange = vi.fn<(locked: boolean) => void>();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const renderValue = (plan = f.plan) => (
    <QueryClientProvider client={client}>
      <EvaluationRunStart
        principal={f.principal}
        candidate={f.candidate}
        plan={plan}
        checked={checked ? f.checked : undefined}
        actions={grants}
        original={original}
        onLockChange={onLockChange}
      />
    </QueryClientProvider>
  );
  const view = render(renderValue());
  return { ...f, original, onLockChange, view, renderValue };
}

function restoreView(f: ReturnType<typeof startVectors>, principal = f.principal) {
  const original = { current: null as EvaluationStartAttempt | null };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <EvaluationRunStart
        principal={principal}
        candidate={f.candidate}
        plan={undefined}
        checked={undefined}
        actions={actions}
        original={original}
        onLockChange={vi.fn()}
      />
    </QueryClientProvider>,
  );
  return { original, view };
}

it("requires explicit scope actions and a checked human assignment", () => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  vi.stubGlobal("fetch", fetch);
  mount(false);
  expect(
    screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" }),
  ).toBeChecked();
  expect(screen.getByRole("button", { name: "开始三轮评测" })).toBeDisabled();
  expect(fetch).not.toHaveBeenCalled();
  cleanup();
  mount(
    true,
    actions.filter((a) => a !== "evaluation:run"),
  );
  expect(screen.queryByRole("button", { name: "开始三轮评测" })).not.toBeInTheDocument();
});

it("registers once and shows the actual read-back run without a passing score", async () => {
  const f = startVectors();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  const mounted = mount();
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(screen.getByText(new RegExp(f.run.run_id))).toBeInTheDocument();
  expect(mounted.onLockChange).toHaveBeenCalledWith(true);
  expect(screen.getByRole("button", { name: "查询已登记评测" })).toBeDisabled();
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[0]![1]!.body as string)).toMatchObject({
    runtime_bindings: approvalDocumentBindings(),
  });
  expect(screen.queryByText("评测通过")).not.toBeInTheDocument();
});

it("only sends the fixed document choice on explicit start and shows no internal pin or source editor", async () => {
  const f = startVectors();
  f.run.runtime_bindings = approvalDocumentBindings();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  mount();
  const choice = screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" });
  expect(choice).toBeChecked();
  expect(screen.getByText(/审批仍须人工审阅，不代表批准发布/)).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.queryByText(approvalDocumentBindings().profile_key)).not.toBeInTheDocument();
  expect(screen.queryByText(approvalDocumentBindings().checksum)).not.toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(choice).toBeDisabled();
  expect(JSON.parse(fetch.mock.calls[0]![1]!.body as string)).toMatchObject({
    runtime_bindings: approvalDocumentBindings(),
  });
  expect(
    fetch.mock.calls.every(([url]) => typeof url === "string" && url.includes("/evaluation-runs")),
  ).toBe(true);
});

it("keeps the saved document choice locked across unmount and retries the original payload", async () => {
  const f = startVectors();
  f.run.runtime_bindings = approvalDocumentBindings();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software receipt loss"))
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  const first = mount();
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测创建结果尚未确认");
  first.view.unmount();
  restoreView(f);
  const choice = screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" });
  expect(choice).toBeChecked();
  expect(choice).toBeDisabled();
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "重试原评测请求" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(fetch.mock.calls[0]![1]!.body).toBe(fetch.mock.calls[1]![1]!.body);
  expect(JSON.parse(fetch.mock.calls[1]![1]!.body as string)).toMatchObject({
    runtime_bindings: approvalDocumentBindings(),
  });
});

it("keeps original references across lost receipts and only retries after another explicit click", async () => {
  const f = startVectors();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software receipt loss"))
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  const mounted = mount();
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测创建结果尚未确认");
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "重新选择评测配置" })).not.toBeInTheDocument();
  // A changed preview must not substitute new request parameters while the old outcome is unknown.
  mounted.view.rerender(
    mounted.renderValue({ ...f.plan, suite_version: f.plan.suite_version + 1 }),
  );
  fireEvent.click(screen.getByRole("button", { name: "重试原评测请求" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(fetch.mock.calls[0]?.[1]?.body).toBe(fetch.mock.calls[1]?.[1]?.body);
  expect(fetch.mock.calls[0]?.[1]?.headers).toEqual(fetch.mock.calls[1]?.[1]?.headers);
});

it("allows corrected selection after a definite server rejection", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValue(json({ error: { code: "GC-FORBIDDEN", message: "human revoked" } }, 403)),
  );
  const f = mount();
  fireEvent.click(screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" }));
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测请求被拒绝");
  fireEvent.click(screen.getByRole("button", { name: "重新选择评测配置" }));
  await waitFor(() => expect(f.original.current).toBeNull());
  expect(f.onLockChange).toHaveBeenLastCalledWith(false);
  expect(screen.getByRole("button", { name: "开始三轮评测" })).toBeEnabled();
  expect(
    screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" }),
  ).toBeChecked();
});

it("restores after unmount and re-login without rechecking or automatically sending", async () => {
  const f = startVectors();
  delete f.run.runtime_bindings;
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software lost receipt"))
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  const first = mount();
  fireEvent.click(screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" }));
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测创建结果尚未确认");
  first.view.unmount();
  restoreView(f, { ...f.principal, csrf_token: "new-session-csrf" });
  await screen.findByText("已找到本机保存的原评测请求");
  expect(
    screen.getByRole("checkbox", { name: "审批案例绑定真实文档，并补齐复核成果" }),
  ).not.toBeChecked();
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "重试原评测请求" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(fetch.mock.calls[0]![1]!.body).toBe(fetch.mock.calls[1]![1]!.body);
  expect(new Headers(fetch.mock.calls[0]![1]!.headers).get("Idempotency-Key")).toBe(
    new Headers(fetch.mock.calls[1]![1]!.headers).get("Idempotency-Key"),
  );
  expect(new Headers(fetch.mock.calls[1]![1]!.headers).get("X-CSRF-Token")).toBe(
    "new-session-csrf",
  );
});

it("uses read-only recovery after an accepted receipt even when its first read was denied", async () => {
  const f = startVectors();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json({ error: { code: "GC-FORBIDDEN", message: "revoked" } }, 403))
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  const first = mount();
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测创建结果尚未确认");
  first.view.unmount();
  restoreView(f);
  expect(fetch).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole("button", { name: "查询已登记评测" }));
  await screen.findByText("评测任务已登记，尚未评分");
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
});

it("does not expose a previous actor's saved request to a different logged-in actor", async () => {
  const f = startVectors();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValue(new TypeError("software lost receipt"));
  vi.stubGlobal("fetch", fetch);
  const first = mount();
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测创建结果尚未确认");
  const key = first.original.current!.key;
  first.view.unmount();
  restoreView(f, { ...f.principal, principal_id: crypto.randomUUID() });
  expect(screen.queryByText(key, { exact: false })).not.toBeInTheDocument();
  expect(screen.queryByText("已找到本机保存的原评测请求")).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(1);
});

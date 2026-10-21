// Actual JSDOM controls with declared synthetic HTTP; no running frontend or model calls.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { EvaluationRunStart } from "../src/EvaluationRunStart";
import type { EvaluationStartAttempt } from "../src/evaluationStartApi";
import { startResponse as json, startVectors } from "./evaluationStartVectors";

const actions = [
  "evaluation:run",
  "task:create",
  "evaluation:read",
  "employee_assembly:read",
  "employee_release:read",
];
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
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

it("requires explicit scope actions and a checked human assignment", () => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  vi.stubGlobal("fetch", fetch);
  mount(false);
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
  expect(screen.getByRole("button", { name: "开始三轮评测" })).toBeDisabled();
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("评测通过")).not.toBeInTheDocument();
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
  fireEvent.click(screen.getByRole("button", { name: "开始三轮评测" }));
  await screen.findByText("评测请求被拒绝");
  fireEvent.click(screen.getByRole("button", { name: "重新选择评测配置" }));
  await waitFor(() => expect(f.original.current).toBeNull());
  expect(f.onLockChange).toHaveBeenLastCalledWith(false);
  expect(screen.getByRole("button", { name: "开始三轮评测" })).toBeEnabled();
});

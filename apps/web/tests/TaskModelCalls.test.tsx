import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { TaskModelCalls } from "../src/TaskModelCalls";

const call = {
  id: "call-one",
  tenant_id: "tenant",
  task_id: "task",
  state: "received",
  attempt_count: 1,
  created_at: "2026-10-14T01:00:00Z",
  deadline: "2026-10-14T01:01:00Z",
};
const receipt = {
  id: "receipt-one",
  call_id: call.id,
  attempt: 1,
  recorded_at: "2026-10-14T01:00:10Z",
  outcome: "unknown",
  schema_validation: "not_checked",
  cancelled_late: false,
  usage: {
    input_tokens: 0,
    output_tokens: null,
    cached_input_tokens: null,
    reasoning_output_tokens: null,
  },
  cost_status: "unknown",
  currency: null,
  estimated_amount: null,
  actual_amount: null,
  sent_at: call.created_at,
  received_at: null,
  error_category: "outcome_unknown",
};
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
function mount(tenant = "tenant", task = "task") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const result = render(
    <QueryClientProvider client={client}>
      <TaskModelCalls key={`${tenant}:${task}`} tenantId={tenant} taskId={task} />
    </QueryClientProvider>,
  );
  return { ...result, client };
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("shows empty actual history without invented completion, cost, or a send action", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValue(
      json({ tenant_id: "tenant", task_id: "task", items: [], next_cursor: null }),
    );
  vi.stubGlobal("fetch", fetch);
  mount();
  await screen.findByText("此任务尚无已登记的模型调用");
  expect(screen.queryByRole("button", { name: /发送|重试/ })).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("distinguishes received from success and preserves unknown versus zero", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        json(
          url.includes("/receipts?")
            ? {
                tenant_id: "tenant",
                task_id: "task",
                call_id: call.id,
                items: [receipt],
                next_cursor: null,
              }
            : { tenant_id: "tenant", task_id: "task", items: [call], next_cursor: null },
        ),
      ),
    ),
  );
  mount();
  await screen.findByText("已收到回执");
  fireEvent.click(screen.getByRole("button", { name: `查看模型调用 ${call.id}` }));
  await screen.findByText("费用未知，待核验");
  expect(screen.getByText("第 1 次 · 结果未知")).toBeInTheDocument();
  expect(screen.getByText("尚未校验")).toBeInTheDocument();
  expect(screen.getByText("0")).toBeInTheDocument();
  expect(screen.getAllByText("未知")).toHaveLength(3);
  expect(screen.queryByText("CNY 0")).not.toBeInTheDocument();
});

it.each([
  ["validation", "not_checked", "回执未确认输出有效性"],
  ["validation", "invalid", "调用失败"],
  ["permanent_dependency", "not_checked", "调用失败"],
])("shows the receipt's validation facts for %s / %s", async (category, validation, label) => {
  const item = {
    ...receipt,
    outcome: "failed",
    received_at: receipt.recorded_at,
    error_category: category,
    schema_validation: validation,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        json(
          url.includes("/receipts?")
            ? {
                tenant_id: "tenant",
                task_id: "task",
                call_id: call.id,
                items: [item],
                next_cursor: null,
              }
            : { tenant_id: "tenant", task_id: "task", items: [call], next_cursor: null },
        ),
      ),
    ),
  );
  mount();
  fireEvent.click(await screen.findByRole("button", { name: `查看模型调用 ${call.id}` }));
  await screen.findByText(`第 1 次 · ${label}`);
  await screen.findByText(validation === "invalid" ? "未通过" : "尚未校验");
});

it.each(["actual", "estimated"])(
  "shows %s receipt amounts exactly without aggregating",
  async (status) => {
    const item = {
      ...receipt,
      cost_status: status,
      currency: "CNY",
      actual_amount: status === "actual" ? "0.00000001" : null,
      estimated_amount: status === "estimated" ? "0.01000000" : null,
      cancelled_late: true,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        Promise.resolve(
          json(
            url.includes("/receipts?")
              ? {
                  tenant_id: "tenant",
                  task_id: "task",
                  call_id: call.id,
                  items: [item],
                  next_cursor: null,
                }
              : { tenant_id: "tenant", task_id: "task", items: [call], next_cursor: null },
          ),
        ),
      ),
    );
    mount();
    fireEvent.click(await screen.findByRole("button", { name: `查看模型调用 ${call.id}` }));
    await screen.findByText(
      status === "actual" ? "回执记载费用：CNY 0.00000001" : "预估费用：CNY 0.01000000，待核验",
    );
    expect(screen.getByText("取消后迟到")).toBeInTheDocument();
  },
);

it("paginates calls and receipts independently using their server cursors", async () => {
  const fetch = vi.fn((url: string) => {
    if (url.includes("/receipts?"))
      return Promise.resolve(
        json({
          tenant_id: "tenant",
          task_id: "task",
          call_id: call.id,
          items: [{ ...receipt, id: url.includes("cursor=") ? "receipt-two" : "receipt-one" }],
          next_cursor: url.includes("cursor=") ? null : "receipt-cursor",
        }),
      );
    return Promise.resolve(
      json({
        tenant_id: "tenant",
        task_id: "task",
        items: [url.includes("cursor=") ? { ...call, id: "call-two" } : call],
        next_cursor: url.includes("cursor=") ? null : "call-cursor",
      }),
    );
  });
  vi.stubGlobal("fetch", fetch);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "加载更早调用" }));
  await screen.findByText("call-two");
  fireEvent.click(screen.getByRole("button", { name: `查看模型调用 ${call.id}` }));
  fireEvent.click(await screen.findByRole("button", { name: "加载更早回执" }));
  await screen.findByText("receipt-two");
  expect(fetch.mock.calls.some(([url]) => url.includes("cursor=call-cursor"))).toBe(true);
  expect(fetch.mock.calls.some(([url]) => url.includes("cursor=receipt-cursor"))).toBe(true);
});

it("hides cached calls and open receipts when current task history access is denied", async () => {
  let denied = false;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        denied
          ? json({ error: { code: "denied", message: "权限已撤销" } }, 403)
          : json(
              url.includes("/receipts?")
                ? {
                    tenant_id: "tenant",
                    task_id: "task",
                    call_id: call.id,
                    items: [receipt],
                    next_cursor: null,
                  }
                : { tenant_id: "tenant", task_id: "task", items: [call], next_cursor: null },
            ),
      ),
    ),
  );
  mount();
  fireEvent.click(await screen.findByRole("button", { name: `查看模型调用 ${call.id}` }));
  await screen.findByText("receipt-one");
  denied = true;
  fireEvent.click(screen.getByRole("button", { name: /刷新模型记录/ }));
  await screen.findByText("权限已撤销");
  await waitFor(() => expect(screen.queryByText("receipt-one")).not.toBeInTheDocument());
  expect(screen.queryByRole("button", { name: `查看模型调用 ${call.id}` })).not.toBeInTheDocument();
});

it("keeps a different call's receipts hidden while its request is pending", async () => {
  let release: (value: Response) => void = () => undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      url.includes("call-two/receipts")
        ? new Promise<Response>((resolve) => {
            release = resolve;
          })
        : Promise.resolve(
            json(
              url.includes("/receipts?")
                ? {
                    tenant_id: "tenant",
                    task_id: "task",
                    call_id: call.id,
                    items: [receipt],
                    next_cursor: null,
                  }
                : {
                    tenant_id: "tenant",
                    task_id: "task",
                    items: [call, { ...call, id: "call-two" }],
                    next_cursor: null,
                  },
            ),
          ),
    ),
  );
  mount();
  fireEvent.click(await screen.findByRole("button", { name: `查看模型调用 ${call.id}` }));
  await screen.findByText("receipt-one");
  fireEvent.click(screen.getByRole("button", { name: "查看模型调用 call-two" }));
  await waitFor(() => expect(screen.queryByText("receipt-one")).not.toBeInTheDocument());
  release(
    json({
      tenant_id: "tenant",
      task_id: "task",
      call_id: "call-two",
      items: [],
      next_cursor: null,
    }),
  );
  await screen.findByText("尚无已登记回执，调用结果和费用仍需核验");
});

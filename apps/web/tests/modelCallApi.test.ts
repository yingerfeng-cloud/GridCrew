import { afterEach, expect, it, vi } from "vitest";
import { listTaskModelCalls, listTaskModelReceipts } from "../src/modelCallApi";

const json = (value: unknown) => new Response(JSON.stringify(value));
afterEach(() => vi.unstubAllGlobals());

it("uses authenticated reads and encodes task, call and cursor components", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(
      json({ tenant_id: "tenant", task_id: "task/+", items: [], next_cursor: null }),
    )
    .mockResolvedValueOnce(
      json({
        tenant_id: "tenant",
        task_id: "task/+",
        call_id: "call/+",
        items: [],
        next_cursor: null,
      }),
    );
  vi.stubGlobal("fetch", fetch);
  await listTaskModelCalls("tenant", "task/+", "cursor/+");
  await listTaskModelReceipts("tenant", "task/+", "call/+", "cursor/+");
  expect(fetch.mock.calls[0]?.[0]).toContain(
    "/tasks/task%2F%2B/model-calls?limit=20&cursor=cursor%2F%2B",
  );
  expect(fetch.mock.calls[1]?.[0]).toContain("/call%2F%2B/receipts?limit=20&cursor=cursor%2F%2B");
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({ credentials: "include" });
  expect(fetch.mock.calls.every(([, init]) => !init?.method && !init?.body)).toBe(true);
});

it.each(["page", "item"])("rejects cross-task %s records", async (change) => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        tenant_id: "tenant",
        task_id: change === "page" ? "other" : "task",
        items: [{ tenant_id: "tenant", task_id: change === "item" ? "other" : "task" }],
      }),
    ),
  );
  await expect(listTaskModelCalls("tenant", "task")).rejects.toThrow("不一致");
});

it.each(["task", "call", "item"])("rejects mismatched receipt %s identities", async (change) => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        tenant_id: "tenant",
        task_id: change === "task" ? "other" : "task",
        call_id: change === "call" ? "other" : "call",
        items: [{ call_id: change === "item" ? "other" : "call" }],
      }),
    ),
  );
  await expect(listTaskModelReceipts("tenant", "task", "call")).rejects.toThrow("不一致");
});

it.each(["calls", "receipts"])(
  "rejects %s returned for a previous tenant session",
  async (kind) => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          json({ tenant_id: "previous", task_id: "task", call_id: "call", items: [] }),
        ),
    );
    await expect(
      kind === "calls"
        ? listTaskModelCalls("tenant", "task")
        : listTaskModelReceipts("tenant", "task", "call"),
    ).rejects.toThrow("不一致");
  },
);

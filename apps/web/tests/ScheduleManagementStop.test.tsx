// Explicit HTTP/software vectors around an actual ASGI-derived configuration fixture.
// These component checks do not represent native browser, IAM or Temporal acceptance.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ScheduleControlReceiptView } from "@gridcrew/contracts";
import { afterEach, expect, it, vi } from "vitest";
import { ScheduleManagement } from "../src/ScheduleManagement";
import { fixture as f, response, url, type Fetch } from "./formalScheduleTestFixture";

const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  clients.forEach((client) => client.clear());
  clients.length = 0;
  vi.unstubAllGlobals();
});
const oldId = "00000000-0000-4000-8000-000000000101";
const stopId = "00000000-0000-4000-8000-000000000102";
function receipt(operation: ScheduleControlReceiptView["operation"], id: string) {
  return {
    ...f.created_receipt,
    operation,
    command_id: id,
    temporal_request_id: id,
    status: "outcome_unknown" as const,
    requested_version: f.created.version,
  };
}
function server(options: { loseStop?: boolean; lateBackfill?: boolean; badStop?: boolean } = {}) {
  let stopPosts = 0;
  const stop = receipt("pause", stopId);
  const trigger = receipt("trigger", oldId);
  let late: ((value: Response) => void) | undefined;
  const fetch = vi.fn<Fetch>((input, init) => {
    const path = url(input).pathname;
    if (path === "/api/v1/me/authorization-scope") return Promise.resolve(response(f.authority));
    if (path === "/api/v1/workspaces") return Promise.resolve(response(f.workspaces));
    if (path === "/api/v1/artifacts") return Promise.resolve(response(f.artifacts));
    if (path === "/api/v1/service-identities") return Promise.resolve(response(f.services));
    if (path.endsWith("/formal-schedule-targets")) return Promise.resolve(response(f.targets));
    if (path.endsWith("/versions"))
      return Promise.resolve(response(f.versions[path.split("/").at(-2)!]));
    if (init?.method === "POST" || init?.method === "DELETE") {
      if (path.endsWith("/trigger")) return Promise.resolve(response(trigger, 202));
      if (path.endsWith("/backfills") && options.lateBackfill)
        return new Promise<Response>((resolve) => {
          late = resolve;
        });
      stopPosts += 1;
      if (options.loseStop && stopPosts === 1)
        return Promise.reject(new TypeError("Explicit lost stop response"));
      if (options.loseStop)
        return Promise.resolve(
          response({ error: { code: "denied", message: "当前停止权限已撤销" } }, 403),
        );
      const value = { ...stop, operation: init?.method === "DELETE" ? "delete" : "pause" };
      return Promise.resolve(
        response(options.badStop ? { ...value, schedule_id: oldId } : value, 202),
      );
    }
    if (path === "/api/v1/schedules")
      return Promise.resolve(response({ items: [f.created], total: 1, next_cursor: null }));
    if (path === f.location) return Promise.resolve(response(f.created));
    if (path.endsWith("/sync"))
      return Promise.resolve(
        response({
          schedule_id: f.created.id,
          status: "unknown",
          binding_status: "paused",
          temporal_status: null,
          binding_revision: 1,
          temporal_revision: null,
          differences: [],
          observed_at: "2026-10-21T00:00:00Z",
        }),
      );
    if (path.includes("/control-receipts/"))
      return Promise.resolve(response(path.endsWith(oldId) ? trigger : stop));
    return Promise.resolve(response({ items: [], total: 0, next_cursor: null }));
  });
  vi.stubGlobal("fetch", fetch);
  return {
    fetch,
    release: () => {
      late?.(response(receipt("backfill", oldId), 202));
    },
    posts: () =>
      fetch.mock.calls.filter(([, init]) => init?.method === "POST" || init?.method === "DELETE"),
  };
}
async function view() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  render(
    <QueryClientProvider client={client}>
      <ScheduleManagement
        principal={f.principal}
        actionCandidates={[
          "schedule:read",
          "schedule:manage",
          "schedule:enable",
          "schedule:trigger",
          "schedule:backfill",
        ]}
      />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: f.created.business_key }));
  fireEvent.change(await screen.findByRole("textbox", { name: "控制操作原因" }), {
    target: { value: "合成安全停止" },
  });
  return client;
}
it.each(["暂停后续触发", "删除计划"])(
  "allows %s while the original trigger remains unknown",
  async (label) => {
    const api = server();
    await view();
    fireEvent.click(screen.getByRole("button", { name: "手动运行一次" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "手动运行一次" })).toBeDisabled(),
    );
    const button = screen.getByRole("button", { name: label });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    await waitFor(() => expect(api.posts()).toHaveLength(2));
    const [, init] = api.posts()[1]!;
    const body = init?.body;
    if (typeof body !== "string") throw new Error("Expected original JSON request body");
    expect(JSON.parse(body)).toMatchObject({
      expected_version: f.created.version,
      reason: "合成安全停止",
    });
    expect(screen.getByRole("button", { name: "启用／恢复" })).toBeDisabled();
  },
);
it("does not replace a newer stop receipt with an older delayed backfill response", async () => {
  const api = server({ lateBackfill: true });
  const client = await view();
  fireEvent.change(screen.getByLabelText("补跑开始时间"), {
    target: { value: "2026-01-01T00:00" },
  });
  fireEvent.change(screen.getByLabelText("补跑结束时间"), {
    target: { value: "2026-01-01T00:05" },
  });
  fireEvent.click(screen.getByRole("button", { name: "提交补跑" }));
  await waitFor(() => expect(api.posts()).toHaveLength(1));
  fireEvent.click(screen.getByRole("button", { name: "暂停后续触发" }));
  await waitFor(() =>
    expect(api.fetch.mock.calls.some(([input]) => url(input).pathname.endsWith(stopId))).toBe(true),
  );
  const before = api.fetch.mock.calls.filter(([input]) =>
    url(input).pathname.endsWith(oldId),
  ).length;
  api.release();
  await waitFor(() => expect(client.isMutating()).toBe(0));
  expect(screen.getByRole("button", { name: /提交补跑/ })).toBeDisabled();
  expect(screen.getByText(new RegExp(`控制回执 ${stopId}`))).toBeInTheDocument();
  expect(
    api.fetch.mock.calls.filter(([input]) => url(input).pathname.endsWith(oldId)),
  ).toHaveLength(before);
});
it("keeps the original stop key after loss followed by a later denial", async () => {
  const api = server({ loseStop: true });
  await view();
  fireEvent.click(screen.getByRole("button", { name: "暂停后续触发" }));
  const retry = await screen.findByRole("button", { name: "用原请求标识重试控制" });
  fireEvent.click(retry);
  await screen.findByText("当前停止权限已撤销");
  const posts = api.posts();
  expect(posts).toHaveLength(2);
  expect(posts[0]![1]?.headers).toEqual(posts[1]![1]?.headers);
  expect(posts[0]![1]?.body).toEqual(posts[1]![1]?.body);
});
it("does not query or confirm a mismatched stop receipt", async () => {
  const api = server({ badStop: true });
  await view();
  fireEvent.click(screen.getByRole("button", { name: "暂停后续触发" }));
  await screen.findByText("控制回执与原请求不符，请保留原请求标识核对。");
  expect(
    api.fetch.mock.calls.some(([input]) => url(input).pathname.includes("/control-receipts/")),
  ).toBe(false);
});

import { afterEach, expect, it, vi } from "vitest";
import { GridCrewApiError } from "../src/api";
import { loadFormalScheduleTargets } from "../src/formalTaskApi";
import {
  loadScheduleServices,
  submitFormalSchedule,
  type FormalScheduleAttempt,
} from "../src/formalScheduleApi";
import { fixture as f, response, url, type Fetch } from "./formalScheduleTestFixture";
const attempt: FormalScheduleAttempt = {
  actorId: f.principal.principal_id,
  tenantId: f.principal.selected_tenant_id!,
  key: "original-schedule-key",
  operation: "create",
  payload: f.request,
};
const revision: FormalScheduleAttempt = {
  ...attempt,
  operation: "revise",
  base: f.created,
  payload: f.revision_request,
};
afterEach(() => vi.unstubAllGlobals());
function server(
  overrides: {
    receipt?: typeof f.created_receipt;
    binding?: typeof f.created;
    location?: string;
    readStatus?: number;
    postStatus?: number;
    revised?: boolean;
  } = {},
) {
  const fetch = vi.fn<Fetch>((input, init) => {
    const path = url(input).pathname;
    if (init?.method === "POST")
      return Promise.resolve(
        overrides.postStatus
          ? response({ error: { code: "GC-INVALID", message: "未受理" } }, overrides.postStatus)
          : response(
              overrides.receipt ?? (overrides.revised ? f.revision_receipt : f.created_receipt),
              overrides.revised ? 202 : 201,
              { Location: overrides.location ?? f.location },
            ),
      );
    if (overrides.readStatus)
      return Promise.resolve(
        response({ error: { code: "GC-AUTHZ-DENIED", message: "读取撤权" } }, overrides.readStatus),
      );
    return Promise.resolve(
      response(
        path.includes("control-receipts")
          ? (overrides.receipt ?? (overrides.revised ? f.revision_receipt : f.created_receipt))
          : (overrides.binding ?? f.created),
      ),
    );
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

it("uses space Schedule permission targets without Task creation or employee administration", async () => {
  const fetch = vi.fn<Fetch>().mockResolvedValue(response(f.targets));
  vi.stubGlobal("fetch", fetch);
  const space = f.workspaces.items.find((s) => s.id === f.request.task.workspace_id)!;
  expect(f.authority.action_candidates).not.toContain("task:create");
  expect(await loadFormalScheduleTargets(f.principal, space)).toEqual(f.targets);
  expect(url(fetch.mock.calls[0]![0]).pathname).toBe(
    `/api/v1/workspaces/${space.id}/formal-schedule-targets`,
  );
});
it("posts the exact frozen input/key and checks the original receipt and actual binding", async () => {
  const fetch = server();
  expect(await submitFormalSchedule(attempt, f.principal)).toEqual({
    receipt: f.created_receipt,
    binding: f.created,
  });
  expect(fetch).toHaveBeenCalledTimes(3);
  expect(JSON.parse(fetch.mock.calls[0]![1]!.body as string)).toEqual(f.request);
  expect(fetch.mock.calls[0]![1]!.headers).toMatchObject({
    "Idempotency-Key": attempt.key,
    "X-CSRF-Token": f.principal.csrf_token,
  });
  expect(
    fetch.mock.calls
      .slice(1)
      .map(([input]) => url(input).pathname)
      .sort(),
  ).toEqual([f.location, `${f.location}/control-receipts/${f.created_receipt.command_id}`].sort());
});
it("accepts a pending explicit revision while the current binding still uses the old release", async () => {
  const fetch = server({ revised: true });
  const value = await submitFormalSchedule(revision, f.principal);
  expect(value.receipt.operation).toBe("revise");
  expect(value.binding.employee_release_id).toBe(f.request.task.employee_release_id);
  expect(url(fetch.mock.calls[0]![0]).pathname).toBe(f.location + "/revisions");
  expect(JSON.parse(fetch.mock.calls[0]![1]!.body as string)).toEqual(f.revision_request);
});
it("recovers an original create command even after a later explicit revision became current", async () => {
  server({ binding: f.revised, receipt: f.created_ack });
  expect((await submitFormalSchedule(attempt, f.principal)).binding).toEqual(f.revised);
});
it.each(["tenant_id", "workspace_id", "business_key", "service_principal_id"] as const)(
  "rejects binding scope drift: %s",
  async (field) => {
    server({ binding: { ...f.created, [field]: "ffffffff-ffff-4fff-8fff-ffffffffffff" } });
    await expect(submitFormalSchedule(attempt, f.principal)).rejects.toThrow("业务范围");
  },
);
it("rejects a modified first-revision input instead of showing confirmation", async () => {
  const binding = structuredClone(f.created);
  if (!("task" in binding.current_revision.task_template)) throw new Error("fixture");
  binding.current_revision.task_template.task.budget_round_key = "another-round";
  server({ binding });
  await expect(submitFormalSchedule(attempt, f.principal)).rejects.toThrow("首修订");
});
it.each(["operation", "requested_version", "command_id", "temporal_request_id", "status"] as const)(
  "rejects an invalid original receipt: %s",
  async (field) => {
    const receipt = {
      ...f.created_receipt,
      [field]: field === "requested_version" ? 99 : "invalid",
    } as typeof f.created_receipt;
    server({ receipt });
    await expect(submitFormalSchedule(attempt, f.principal)).rejects.toThrow("原请求不一致");
  },
);
it("rejects an unexpected create Location without following it", async () => {
  const fetch = server({ location: "https://foreign.invalid/api/v1/schedules/id" });
  await expect(submitFormalSchedule(attempt, f.principal)).rejects.toThrow("读取位置");
  expect(fetch).toHaveBeenCalledTimes(1);
});
it.each(["principal_id", "selected_tenant_id"] as const)(
  "refuses to resend across current identity changes: %s",
  async (field) => {
    const fetch = server();
    await expect(
      submitFormalSchedule(attempt, {
        ...f.principal,
        [field]: "ffffffff-ffff-4fff-8fff-ffffffffffff",
      }),
    ).rejects.toThrow("身份或租户");
    expect(fetch).not.toHaveBeenCalled();
  },
);
it("keeps a read denial after successful POST unknown instead of an initial rejection", async () => {
  server({ readStatus: 403 });
  const error = await submitFormalSchedule(attempt, f.principal).catch((e: unknown) => e);
  expect(error).toBeInstanceOf(Error);
  expect(error).not.toBeInstanceOf(GridCrewApiError);
});
it("retains an actual initial rejection for editable-input handling", async () => {
  server({ postStatus: 422 });
  await expect(submitFormalSchedule(attempt, f.principal)).rejects.toBeInstanceOf(GridCrewApiError);
});
it("reads every authorized service page and rejects duplicate/cross-tenant choices", async () => {
  const page = structuredClone(f.services),
    next = "ffffffff-ffff-4fff-8fff-ffffffffffff";
  page.next_cursor = next;
  const fetch = vi
    .fn<Fetch>()
    .mockResolvedValueOnce(response(page))
    .mockResolvedValueOnce(response({ items: [], total: 1, next_cursor: null }));
  vi.stubGlobal("fetch", fetch);
  expect(await loadScheduleServices(f.principal)).toEqual(f.services.items);
  expect(url(fetch.mock.calls[1]![0]).searchParams.get("cursor")).toBe(next);
  fetch
    .mockReset()
    .mockResolvedValueOnce(response(page))
    .mockResolvedValueOnce(response(f.services));
  await expect(loadScheduleServices(f.principal)).rejects.toThrow("重复");
  const foreign = structuredClone(f.services);
  foreign.items[0]!.tenant_id = next;
  fetch.mockReset().mockResolvedValue(response(foreign));
  await expect(loadScheduleServices(f.principal)).rejects.toThrow("当前租户");
});

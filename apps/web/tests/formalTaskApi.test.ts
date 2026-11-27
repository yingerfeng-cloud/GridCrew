import { afterEach, expect, it, vi } from "vitest";
import { GridCrewApiError } from "../src/api";
import {
  loadFormalArtifacts,
  loadFormalWorkspaces,
  loadFormalTargets,
  submitFormalTask,
  type FormalAttempt,
} from "../src/formalTaskApi";
import { fixture as f, response, url, type Fetch } from "./formalTaskTestFixture";
const workspace = f.workspaces.items.find((w) => w.id === f.request.workspace_id)!;
const attempt: FormalAttempt = {
  actorId: f.principal.principal_id,
  tenantId: f.principal.selected_tenant_id!,
  key: "original-key",
  payload: f.request,
};
afterEach(() => vi.unstubAllGlobals());

it("reads the actual target vector under the selected scope without employee administration requests", async () => {
  const fetch = vi.fn<Fetch>().mockResolvedValue(response(f.targets));
  vi.stubGlobal("fetch", fetch);
  expect(await loadFormalTargets(f.principal, workspace)).toEqual(f.targets);
  expect(url(fetch.mock.calls[0]![0]).href).toContain(
    `/workspaces/${workspace.id}/formal-task-targets?limit=25`,
  );
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  [
    "tenant",
    (v: typeof f.targets) => {
      v.scope.tenant_id = "ffffffff-ffff-4fff-8fff-ffffffffffff";
    },
  ],
  [
    "organization",
    (v: typeof f.targets) => {
      v.scope.organization_id = "ffffffff-ffff-4fff-8fff-ffffffffffff";
    },
  ],
  [
    "workspace",
    (v: typeof f.targets) => {
      v.scope.workspace_id = "ffffffff-ffff-4fff-8fff-ffffffffffff";
    },
  ],
  [
    "duplicates",
    (v: typeof f.targets) => {
      v.items.push(v.items[0]!);
    },
  ],
  [
    "revision",
    (v: typeof f.targets) => {
      v.items[0]!.activation_revision = 0;
    },
  ],
  [
    "checksum",
    (v: typeof f.targets) => {
      v.items[0]!.release_checksum = "bad";
    },
  ],
  [
    "identity",
    (v: typeof f.targets) => {
      v.items[0]!.employee_id = "00000000-0000-0000-0000-000000000000";
    },
  ],
] as const)("rejects an inconsistent target response: %s", async (_name, mutate) => {
  const v = structuredClone(f.targets);
  mutate(v);
  vi.stubGlobal("fetch", vi.fn<Fetch>().mockResolvedValue(response(v)));
  await expect(loadFormalTargets(f.principal, workspace)).rejects.toThrow("响应不一致");
});

it("retains the original payload/key and verifies the committed Task through its exact read location", async () => {
  const fetch = vi
    .fn<Fetch>()
    .mockImplementation((_input, init) =>
      Promise.resolve(
        init?.method === "POST"
          ? response(f.task, 202, { Location: f.location })
          : response(f.task),
      ),
    );
  vi.stubGlobal("fetch", fetch);
  expect(await submitFormalTask(attempt, f.principal)).toEqual(f.task);
  expect(JSON.parse(fetch.mock.calls[0]![1]!.body as string)).toEqual(f.request);
  expect(fetch.mock.calls[0]![1]!.headers).toMatchObject({
    "Idempotency-Key": "original-key",
    "X-CSRF-Token": f.principal.csrf_token,
  });
  expect(url(fetch.mock.calls[1]![0]).href).toContain(f.location);
});

it.each(["tenant_id", "employee_release_id", "requester_principal_id"] as const)(
  "rejects a Task receipt with another %s",
  async (field) => {
    const task = { ...f.task, [field]: "ffffffff-ffff-4fff-8fff-ffffffffffff" };
    vi.stubGlobal(
      "fetch",
      vi.fn<Fetch>().mockResolvedValue(response(task, 202, { Location: f.location })),
    );
    await expect(submitFormalTask(attempt, f.principal)).rejects.toThrow("原提交不一致");
  },
);

it("does not classify a read denial after a committed POST as a rejected creation", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn<Fetch>()
      .mockImplementation((_input, init) =>
        Promise.resolve(
          init?.method === "POST"
            ? response(f.task, 202, { Location: f.location })
            : response({ error: { code: "GC-AUTHZ-DENIED", message: "任务读权已撤销" } }, 403),
        ),
      ),
  );
  const error = await submitFormalTask(attempt, f.principal).catch((e: unknown) => e);
  expect(error).toBeInstanceOf(Error);
  expect(error).not.toBeInstanceOf(GridCrewApiError);
  expect((error as Error).message).toBe("任务读权已撤销");
});

it("keeps an actual HTTP rejection status for the initial POST", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn<Fetch>()
      .mockResolvedValue(response({ error: { code: "GC-INVALID", message: "输入无效" } }, 422)),
  );
  const error = await submitFormalTask(attempt, f.principal).catch((e: unknown) => e);
  expect(error).toBeInstanceOf(GridCrewApiError);
  expect((error as GridCrewApiError).httpStatus).toBe(422);
});

it("does not send an old actor's or tenant's attempt", async () => {
  const fetch = vi.fn<Fetch>();
  vi.stubGlobal("fetch", fetch);
  await expect(submitFormalTask({ ...attempt, actorId: "another" }, f.principal)).rejects.toThrow(
    "身份或租户已变化",
  );
  expect(fetch).not.toHaveBeenCalled();
});

it("keeps the selected workspace on every artifact page", async () => {
  const fetch = vi.fn<Fetch>().mockImplementation((input) => {
    const path = url(input);
    return Promise.resolve(
      response(
        path.searchParams.has("cursor") ? f.artifacts : { items: [], next_cursor: "next-page" },
      ),
    );
  });
  vi.stubGlobal("fetch", fetch);
  expect(await loadFormalArtifacts(f.principal, workspace)).toEqual(f.artifacts.items);
  const pages = fetch.mock.calls
    .map(([input]) => url(input))
    .filter((p) => p.pathname === "/api/v1/artifacts");
  expect(
    pages.map((p) => [p.searchParams.get("workspace_id"), p.searchParams.get("cursor")]),
  ).toEqual([
    [workspace.id, null],
    [workspace.id, "next-page"],
  ]);
});

it.each(["tenant_id", "organization_id", "workspace_id"])(
  "rejects artifacts carrying a different %s",
  async (key) => {
    const items = [{ ...f.artifacts.items[0], [key]: "ffffffff-ffff-4fff-8fff-ffffffffffff" }];
    vi.stubGlobal("fetch", vi.fn<Fetch>().mockResolvedValueOnce(response({ items })));
    await expect(loadFormalArtifacts(f.principal, workspace)).rejects.toThrow("当前业务空间");
  },
);

it("rejects a repeated resource cursor", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn<Fetch>()
      .mockImplementation(() => Promise.resolve(response({ items: [], next_cursor: "same" }))),
  );
  await expect(loadFormalWorkspaces(f.principal)).rejects.toThrow("分页游标重复");
});

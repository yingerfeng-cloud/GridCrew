import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { checkSandboxTask, sandboxAttempt, submitSandboxTask } from "../src/sandboxTaskApi";
import {
  archiveSandboxTask,
  readSandboxRecovery,
  recoverSandboxTask,
  sandboxRecoveryKey,
  sandboxScope,
  type SandboxRecovery,
} from "../src/sandboxTaskRecovery";
import { installEvaluationBrowser } from "./fixtures/evaluationBrowser";
import { sandboxJson as json, sandboxVectors } from "./sandboxTestVectors";

let restore: () => void;
function clearSandbox() {
  for (let i = localStorage.length - 1; i >= 0; i--) {
    const key = localStorage.key(i);
    if (key?.startsWith("gridcrew.m3.sandbox-start.v1:")) localStorage.removeItem(key);
  }
}
beforeEach(() => {
  restore = installEvaluationBrowser();
  clearSandbox();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  clearSandbox();
  restore();
});
function fixture() {
  const f = sandboxVectors();
  const onRecord = vi.fn<(v: SandboxRecovery) => void>();
  const create = vi.fn(() => sandboxAttempt(f.principal, f.candidate, f.payload));
  const options = {
    principal: f.principal,
    candidate: f.candidate,
    fallback: null,
    onRecord,
    create,
  };
  return { ...f, onRecord, create, options, scope: sandboxScope(f.principal, f.candidate) };
}
const accepted = (f: ReturnType<typeof sandboxVectors>) =>
  json(f.receipt, 202, { Location: `/api/v1/tasks/${f.task.id}` });

it("posts only the pinned request, then explicitly reads the same sandbox Task", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json(f.task));
  vi.stubGlobal("fetch", fetch);
  expect(await recoverSandboxTask(f.options)).toEqual(f.task);
  expect(JSON.parse(fetch.mock.calls[0]![1]!.body as string)).toEqual(f.payload);
  expect(fetch.mock.calls[0]![0]).toContain(
    `/employee-releases/${f.candidate.release_id}/sandbox-tasks`,
  );
  expect(fetch.mock.calls[1]![0]).toContain(`/tasks/${f.task.id}`);
  expect(fetch.mock.calls[1]![1]?.method).toBeUndefined();
  const raw = localStorage.getItem(sandboxRecoveryKey(f.scope))!;
  expect(raw).not.toContain(f.principal.csrf_token);
  expect(raw).not.toContain('"snapshot"');
});

it("persists before sending and restores the same key/body after login with the current CSRF", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockImplementationOnce((_url, init) => {
      expect(readSandboxRecovery(f.scope)?.attempt.mayHaveCommitted).toBe(true);
      expect(readSandboxRecovery(f.scope)?.attempt.key).toBe(
        new Headers(init?.headers).get("Idempotency-Key"),
      );
      return Promise.reject(new TypeError("software receipt lost"));
    })
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json(f.task));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverSandboxTask(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  const create = vi.fn(() => {
    throw new Error("Must restore original selection");
  });
  await recoverSandboxTask({
    ...f.options,
    principal: { ...f.principal, csrf_token: "new-csrf" },
    create,
  });
  expect(create).not.toHaveBeenCalled();
  expect(fetch.mock.calls[0]![1]!.body).toBe(fetch.mock.calls[1]![1]!.body);
  expect(new Headers(fetch.mock.calls[0]![1]!.headers).get("Idempotency-Key")).toBe(
    new Headers(fetch.mock.calls[1]![1]!.headers).get("Idempotency-Key"),
  );
  expect(new Headers(fetch.mock.calls[1]![1]!.headers).get("X-CSRF-Token")).toBe("new-csrf");
});

it("saves a known task before a denied read and recovers by GET only", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json({ error: { message: "software revoked" } }, 403))
    .mockResolvedValueOnce(json(f.task));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverSandboxTask(f.options)).rejects.toThrow("software revoked");
  expect(readSandboxRecovery(f.scope)?.taskId).toBe(f.task.id);
  await recoverSandboxTask(f.options);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
});

it.each(["purpose", "scope", "executionPrincipal", "evaluationContext", "id"])(
  "rejects a mismatched sandbox Task %s",
  (field) => {
    const f = fixture();
    if (field === "purpose") f.task.input_manifest.purpose = "formal";
    if (field === "scope") f.task.workspace_id = f.dataset.workspace_id;
    if (field === "executionPrincipal")
      f.task.input_manifest.execution_principal_id = f.principal.principal_id;
    if (field === "evaluationContext") f.task.input_manifest.evaluation_context_id = null;
    if (field === "id") f.task.id = "not-a-task";
    expect(() => checkSandboxTask(f.task, f.attempt)).toThrow("不一致");
  },
);

it("rejects an evaluation-counting receipt and preserves uncertainty", async () => {
  const f = fixture();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(json({ ...f.receipt, counts_toward_evaluation: true }, 202)),
  );
  await expect(recoverSandboxTask(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  expect(readSandboxRecovery(f.scope)?.attempt.mayHaveCommitted).toBe(true);
});

it("retains uncertainty across a later denial and blocks replacement", async () => {
  const f = fixture();
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockRejectedValueOnce(new TypeError("lost"))
      .mockResolvedValueOnce(json({ error: { message: "denied" } }, 403)),
  );
  await expect(recoverSandboxTask(f.options)).rejects.toThrow();
  await expect(recoverSandboxTask(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  const saved = readSandboxRecovery(f.scope)!;
  await expect(
    archiveSandboxTask(f.principal, f.candidate, saved.attempt.key, f.onRecord),
  ).rejects.toThrow("结果尚未确认");
});

it("allows correcting a definite initial rejection but cannot silently start a new request", async () => {
  const f = fixture();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(json({ error: { message: "bad selection" } }, 422)),
  );
  await expect(recoverSandboxTask(f.options)).rejects.toMatchObject({ outcomeUnknown: false });
  const saved = readSandboxRecovery(f.scope)!;
  await archiveSandboxTask(f.principal, f.candidate, saved.attempt.key, f.onRecord);
  expect(readSandboxRecovery(f.scope)?.archived).toBe(true);
});

it("fails before sending when storage cannot preserve the original request", async () => {
  const f = fixture();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("software full");
  });
  await expect(recoverSandboxTask(f.options)).rejects.toThrow("保存");
  expect(fetch).not.toHaveBeenCalled();
});

it("rejects corrupt recovery data and prevents concurrent duplicate requests across pages", async () => {
  const f = fixture();
  localStorage.setItem(sandboxRecoveryKey(f.scope), "{}");
  expect(() => readSandboxRecovery(f.scope)).toThrow("无法读取");
  localStorage.removeItem(sandboxRecoveryKey(f.scope));
  let finish!: (v: Response) => void;
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValueOnce(json(f.task));
  vi.stubGlobal("fetch", fetch);
  const first = recoverSandboxTask(f.options);
  await expect(recoverSandboxTask(f.options)).rejects.toThrow("另一页面");
  finish(accepted(f));
  await first;
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
});

it("rejects another login before any send and independent-human violations", async () => {
  const f = fixture();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  await expect(
    submitSandboxTask(
      f.attempt,
      { ...f.principal, principal_id: f.dataset.organization_id },
      () => {},
    ),
  ).rejects.toThrow("身份或租户");
  expect(() =>
    sandboxAttempt(f.principal, f.candidate, {
      ...f.payload,
      human_approval: { approver_principal_id: f.candidate.snapshot.employee.principal_id },
    }),
  ).toThrow("独立人工");
  expect(fetch).not.toHaveBeenCalled();
});

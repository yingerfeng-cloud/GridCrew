// Actual journal, API helpers and JSDOM storage; Web Locks and HTTP are explicit ports.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { evaluationStartAttempt } from "../src/evaluationStartApi";
import { approvalDocumentBindings } from "../src/evaluationRuntimeBindings";
import {
  evaluationRecoveryKey,
  readEvaluationRecovery,
  withEvaluationRecovery,
  type EvaluationRecoveryRecord,
} from "../src/evaluationStartJournal";
import {
  archiveEvaluationStart,
  evaluationRecoveryScope,
  recoverEvaluationStart,
} from "../src/evaluationStartRecovery";
import { startResponse as json, startVectors } from "./evaluationStartVectors";
import { installEvaluationBrowser } from "./fixtures/evaluationBrowser";

let restoreBrowser: () => void;
beforeEach(() => {
  restoreBrowser = installEvaluationBrowser();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  restoreBrowser();
});

function fixture(bindApprovalDocument = false) {
  const f = startVectors();
  const scope = evaluationRecoveryScope(f.principal, f.candidate);
  const create = vi.fn(() =>
    evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked, bindApprovalDocument),
  );
  const onRecord = vi.fn<(record: EvaluationRecoveryRecord) => void>();
  return {
    ...f,
    scope,
    create,
    onRecord,
    options: { principal: f.principal, candidate: f.candidate, create, onRecord, fallback: null },
  };
}
function accepted(f: ReturnType<typeof startVectors>) {
  return json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` });
}

it("persists the original key before I/O and excludes source text, names and CSRF", async () => {
  const f = fixture();
  f.principal.csrf_token = "synthetic-private-csrf-marker";
  f.candidate.snapshot.content.responsibilities = ["synthetic-private-source-marker"];
  const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation((_url, init) => {
    const saved = readEvaluationRecovery(f.scope)!;
    expect(saved.attempt.mayHaveCommitted).toBe(true);
    expect(saved.attempt.key).toBe(new Headers(init?.headers).get("Idempotency-Key"));
    return Promise.reject(new TypeError("software receipt lost"));
  });
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  expect(fetch).toHaveBeenCalledTimes(1);
  const raw = localStorage.getItem(evaluationRecoveryKey(f.scope))!;
  expect(raw).not.toContain("synthetic-private");
  expect(raw).not.toContain(f.principal.display_name);
  expect(raw).not.toContain('"snapshot"');
  expect(raw).not.toContain('"status":"eligible_at_check"');
});

it("resumes after a fresh page with the same key/body and the current session CSRF", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software receipt lost"))
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  const principal = { ...f.principal, csrf_token: "new-session-csrf" };
  const create = vi.fn(() => {
    throw new Error("A restored request must not use current selection");
  });
  expect(await recoverEvaluationStart({ ...f.options, principal, create })).toEqual(f.run);
  expect(create).not.toHaveBeenCalled();
  expect(fetch.mock.calls[0]![1]!.body).toBe(fetch.mock.calls[1]![1]!.body);
  const originalHeaders = new Headers(fetch.mock.calls[0]![1]!.headers);
  const restoredHeaders = new Headers(fetch.mock.calls[1]![1]!.headers);
  expect(restoredHeaders.get("Idempotency-Key")).toBe(originalHeaders.get("Idempotency-Key"));
  expect(restoredHeaders.get("X-CSRF-Token")).toBe("new-session-csrf");
});

it("saves an accepted receipt before a denied read and subsequently uses GET only", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json({ error: { code: "GC-FORBIDDEN", message: "revoked" } }, 403))
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  expect(readEvaluationRecovery(f.scope)!.receipt?.run_id).toBe(f.run.run_id);
  const create = vi.fn(() => {
    throw new Error("No new creation while reading original receipt");
  });
  expect(await recoverEvaluationStart({ ...f.options, create })).toEqual(f.run);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  expect(create).not.toHaveBeenCalled();
});

it("restores the exact document binding after reload instead of adopting new selection", async () => {
  const f = fixture(true);
  f.run.runtime_bindings = approvalDocumentBindings();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software receipt lost"))
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  expect(readEvaluationRecovery(f.scope)!.attempt.payload.runtime_bindings).toEqual(
    approvalDocumentBindings(),
  );
  const create = vi.fn(() =>
    evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked, false),
  );
  await recoverEvaluationStart({ ...f.options, create });
  expect(create).not.toHaveBeenCalled();
  expect(fetch.mock.calls[0]![1]!.body).toBe(fetch.mock.calls[1]![1]!.body);
  expect(JSON.parse(fetch.mock.calls[1]![1]!.body as string)).toMatchObject({
    runtime_bindings: approvalDocumentBindings(),
  });
});

it("a later rejection after reload cannot erase earlier uncertainty or archive it", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software receipt lost"))
    .mockResolvedValueOnce(json({ error: { code: "GC-FORBIDDEN", message: "revoked" } }, 403));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  const saved = readEvaluationRecovery(f.scope)!;
  await expect(
    archiveEvaluationStart({ ...f.options, key: saved.attempt.key }),
  ).rejects.toMatchObject({ outcomeUnknown: true });
  expect(readEvaluationRecovery(f.scope)!.archived).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("archives a definite first rejection without deleting its marker or reviving stale memory", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValue(json({ error: { code: "GC-FORBIDDEN", message: "denied" } }, 403));
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: false });
  const saved = readEvaluationRecovery(f.scope)!;
  await archiveEvaluationStart({ ...f.options, key: saved.attempt.key });
  expect(readEvaluationRecovery(f.scope)!.archived).toBe(true);
  const create = vi.fn(() => {
    throw new Error("New request needs a new explicit configuration");
  });
  await expect(
    recoverEvaluationStart({ ...f.options, create, fallback: saved.attempt }),
  ).rejects.toThrow("New request");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("requires a current original-run read before offering a separate new evaluation", async () => {
  const f = fixture();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(accepted(f))
    .mockResolvedValueOnce(json(f.run))
    .mockResolvedValueOnce(json({ error: { code: "GC-FORBIDDEN", message: "revoked" } }, 403))
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  await recoverEvaluationStart(f.options);
  const key = readEvaluationRecovery(f.scope)!.attempt.key;
  await expect(archiveEvaluationStart({ ...f.options, key })).rejects.toMatchObject({
    outcomeUnknown: true,
  });
  expect(readEvaluationRecovery(f.scope)!.archived).toBe(false);
  await archiveEvaluationStart({ ...f.options, key });
  expect(readEvaluationRecovery(f.scope)!.archived).toBe(true);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
});

it("coordinates concurrent pages and does not start a second request while the first owns the lock", async () => {
  const f = fixture();
  const record: EvaluationRecoveryRecord = {
    profile: "gridcrew.evaluation.start-recovery.v1",
    attempt: { ...f.create(), mayHaveCommitted: true },
    archived: false,
  };
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let entered!: () => void;
  const ready = new Promise<void>((resolve) => {
    entered = resolve;
  });
  const held = withEvaluationRecovery(f.scope, async (journal) => {
    journal.write(record);
    entered();
    await gate;
  });
  await ready;
  const fetch = vi.fn<typeof globalThis.fetch>();
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toThrow("另一页面");
  expect(fetch).not.toHaveBeenCalled();
  release();
  await held;
  expect(readEvaluationRecovery(f.scope)!.attempt.key).toBe(record.attempt.key);
});

it("does not send when storage refuses the before-send record", async () => {
  const f = fixture();
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("synthetic storage quota", "QuotaExceededError");
  });
  const fetch = vi.fn<typeof globalThis.fetch>();
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: false });
  expect(fetch).not.toHaveBeenCalled();
});

it("requires actual browser coordination instead of silently falling back to an unsafe send", async () => {
  const f = fixture();
  Object.defineProperty(navigator, "locks", { configurable: true, value: undefined });
  const fetch = vi.fn<typeof globalThis.fetch>();
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toThrow("浏览器不支持");
  expect(fetch).not.toHaveBeenCalled();
});

it.each(["checksum", "organization", "workspace", "version"])(
  "refuses a changed current candidate %s without replacing original metadata",
  async (change) => {
    const f = fixture();
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof globalThis.fetch>().mockRejectedValue(new TypeError("software receipt lost")),
    );
    await expect(recoverEvaluationStart(f.options)).rejects.toThrow();
    const raw = localStorage.getItem(evaluationRecoveryKey(f.scope));
    const candidate = structuredClone(f.candidate);
    if (change === "checksum") candidate.checksum = "b".repeat(64);
    else if (change === "organization")
      candidate.snapshot.scope.organization_id = crypto.randomUUID();
    else if (change === "workspace") candidate.evaluation_workspace_id = crypto.randomUUID();
    else candidate.snapshot.release_version += 1;
    const fetch = vi.fn<typeof globalThis.fetch>();
    vi.stubGlobal("fetch", fetch);
    await expect(recoverEvaluationStart({ ...f.options, candidate })).rejects.toMatchObject({
      outcomeUnknown: true,
    });
    expect(fetch).not.toHaveBeenCalled();
    expect(localStorage.getItem(evaluationRecoveryKey(f.scope))).toBe(raw);
  },
);

it.each([
  "json",
  "duplicate",
  "oversize",
  "extra",
  "case-set",
  "truthy",
  "binding-profile",
  "binding-checksum",
  "binding-extra",
  "binding-null",
])("blocks %s recovery corruption without overwriting it or sending", async (change) => {
  const f = fixture();
  const record: EvaluationRecoveryRecord = {
    profile: "gridcrew.evaluation.start-recovery.v1",
    attempt: f.create(),
    archived: false,
  };
  if (change === "extra") Object.assign(record, { untrusted_extra: "synthetic-private-source" });
  if (change === "case-set") record.attempt.expected.case_ids.pop();
  if (change === "truthy") Object.assign(record.attempt, { mayHaveCommitted: "false" });
  if (change.startsWith("binding-")) {
    const binding = approvalDocumentBindings();
    if (change === "binding-profile") Object.assign(binding, { profile_key: "untrusted" });
    else if (change === "binding-checksum") binding.checksum = "b".repeat(64);
    else if (change === "binding-extra")
      Object.assign(binding, { artifact_id: crypto.randomUUID() });
    Object.assign(record.attempt.payload, {
      runtime_bindings: change === "binding-null" ? null : binding,
    });
  }
  let raw = JSON.stringify(record);
  if (change === "json") raw = "{";
  if (change === "duplicate")
    raw = raw.replace('"archived":false', '"archived":true,"archived":false');
  if (change === "oversize") raw = "x".repeat(17000);
  localStorage.setItem(evaluationRecoveryKey(f.scope), raw);
  const fetch = vi.fn<typeof globalThis.fetch>();
  vi.stubGlobal("fetch", fetch);
  await expect(recoverEvaluationStart(f.options)).rejects.toMatchObject({ outcomeUnknown: true });
  expect(fetch).not.toHaveBeenCalled();
  expect(localStorage.getItem(evaluationRecoveryKey(f.scope))).toBe(raw);
});

it("isolates actor, tenant and candidate namespaces and refuses same-key body substitution", async () => {
  const f = fixture();
  const record: EvaluationRecoveryRecord = {
    profile: "gridcrew.evaluation.start-recovery.v1",
    attempt: f.create(),
    archived: false,
  };
  await withEvaluationRecovery(f.scope, (journal) => Promise.resolve(journal.write(record)));
  for (const key of ["actor", "tenant", "release"] as const) {
    expect(readEvaluationRecovery({ ...f.scope, [key]: crypto.randomUUID() })).toBeNull();
  }
  const changed = structuredClone(record);
  changed.attempt.payload.suite_version += 1;
  await expect(
    withEvaluationRecovery(f.scope, (journal) => Promise.resolve(journal.write(changed))),
  ).rejects.toThrow("不能被替换");
  expect(readEvaluationRecovery(f.scope)!.attempt.payload).toEqual(record.attempt.payload);
  const bound = structuredClone(record);
  bound.attempt.payload.runtime_bindings = approvalDocumentBindings();
  await expect(
    withEvaluationRecovery(f.scope, (journal) => Promise.resolve(journal.write(bound))),
  ).rejects.toThrow("不能被替换");
  expect(readEvaluationRecovery(f.scope)!.attempt.payload).not.toHaveProperty("runtime_bindings");
});

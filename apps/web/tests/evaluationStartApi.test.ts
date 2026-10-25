// Actual helpers, with explicit synthetic HTTP responses; no live model or acceptance run.
import { afterEach, expect, it, vi } from "vitest";
import { approvalDocumentBindings } from "../src/evaluationRuntimeBindings";
import {
  evaluationStartAttempt,
  EvaluationStartError,
  submitEvaluationStart,
} from "../src/evaluationStartApi";
import { startResponse as json, startVectors } from "./evaluationStartVectors";

afterEach(() => vi.unstubAllGlobals());
it("posts the fixed original references, CSRF and stable key then reads the accepted run", async () => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked);
  expect(attempt.payload).not.toHaveProperty("runtime_bindings");
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  expect(await submitEvaluationStart(attempt, f.principal)).toEqual(f.run);
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: "POST",
    cache: "no-store",
    credentials: "include",
    headers: { "Idempotency-Key": attempt.key, "X-CSRF-Token": f.principal.csrf_token },
  });
  const body = fetch.mock.calls[0]?.[1]?.body as string;
  expect(JSON.parse(body)).toEqual(attempt.payload);
  expect(fetch.mock.calls[1]?.[0]).toMatch(`/api/v1/evaluation-runs/${f.run.run_id}`);
  expect(f.run.assessment).toBe("not_scored");
});

it("opts into only the fixed approval document binding and verifies its returned pin", async () => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked, true);
  f.run.runtime_bindings = approvalDocumentBindings();
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  expect(await submitEvaluationStart(attempt, f.principal)).toEqual(f.run);
  const body: unknown = JSON.parse(fetch.mock.calls[0]![1]!.body as string);
  expect(body).toMatchObject({ runtime_bindings: approvalDocumentBindings() });
  expect(Object.keys(body as Record<string, unknown>).sort()).toEqual(
    [
      "release_id",
      "candidate_checksum",
      "suite_id",
      "suite_version",
      "suite_checksum",
      "human_approval",
      "runtime_bindings",
    ].sort(),
  );
});

it.each(["profile", "checksum", "extra", "null"])(
  "blocks an unsupported %s binding before sending",
  async (change) => {
    const f = startVectors();
    const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked, true);
    const binding = approvalDocumentBindings();
    if (change === "profile") Object.assign(binding, { profile_key: "untrusted.profile" });
    else if (change === "checksum") binding.checksum = "b".repeat(64);
    else if (change === "extra") Object.assign(binding, { artifact_id: crypto.randomUUID() });
    Object.assign(attempt.payload, { runtime_bindings: change === "null" ? null : binding });
    const fetch = vi.fn<typeof globalThis.fetch>();
    vi.stubGlobal("fetch", fetch);
    await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
      outcomeUnknown: false,
    });
    expect(fetch).not.toHaveBeenCalled();
  },
);

it.each(["missing", "profile", "checksum", "extra"])(
  "keeps an accepted request unknown when the returned document binding is %s",
  async (change) => {
    const f = startVectors();
    const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked, true);
    const binding = approvalDocumentBindings();
    if (change === "profile") Object.assign(binding, { profile_key: "untrusted.profile" });
    else if (change === "checksum") binding.checksum = "b".repeat(64);
    else if (change === "extra") Object.assign(binding, { sources: [] });
    if (change !== "missing") f.run.runtime_bindings = binding;
    vi.stubGlobal(
      "fetch",
      vi
        .fn<typeof globalThis.fetch>()
        .mockResolvedValueOnce(
          json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
        )
        .mockResolvedValueOnce(json(f.run)),
    );
    await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
      outcomeUnknown: true,
    });
    expect(attempt.payload.runtime_bindings).toEqual(approvalDocumentBindings());
  },
);

it("rejects an unexpected binding on a legacy request and keeps a null legacy read compatible", async () => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked);
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json({ ...f.run, runtime_bindings: approvalDocumentBindings() }))
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json({ ...f.run, runtime_bindings: null }));
  vi.stubGlobal("fetch", fetch);
  await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
    outcomeUnknown: true,
  });
  expect(await submitEvaluationStart(attempt, f.principal)).toEqual({
    ...f.run,
    runtime_bindings: null,
  });
  expect(attempt.payload).not.toHaveProperty("runtime_bindings");
});

it.each(["tenant", "candidate", "configuration", "human", "case-set"])(
  "rejects a mismatched %s before sending",
  (change) => {
    const f = startVectors();
    if (change === "tenant") f.checked.tenant_id = "foreign";
    else if (change === "candidate") f.plan.candidate_checksum = "b".repeat(64);
    else if (change === "configuration") f.plan.configuration_status = "requires_changes";
    else if (change === "human")
      f.checked.human_approval.approver_principal_id = f.principal.principal_id;
    else f.plan.cases.pop();
    const fetch = vi.fn<typeof globalThis.fetch>();
    vi.stubGlobal("fetch", fetch);
    expect(() => evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked)).toThrow(
      EvaluationStartError,
    );
    expect(fetch).not.toHaveBeenCalled();
  },
);

it.each([
  "receipt-tasks",
  "receipt-round",
  "location",
  "read-candidate",
  "read-suite",
  "read-human",
  "read-scope",
  "read-checksum",
  "read-denied",
])("preserves unknown outcome after a successful POST with %s", async (change) => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked);
  if (change === "receipt-tasks") f.receipt.tasks.pop();
  else if (change === "receipt-round") f.receipt.tasks[0]!.round = 4;
  else if (change === "read-candidate") f.run.candidate.checksum = "b".repeat(64);
  else if (change === "read-suite") f.run.suite_version += 1;
  else if (change === "read-human")
    f.run.human_approval = { approver_principal_id: f.principal.principal_id };
  else if (change === "read-scope") f.run.scope.workspace_id = "foreign";
  else if (change === "read-checksum") f.run.checksum = "c".repeat(64);
  vi.stubGlobal(
    "fetch",
    vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(
        json(f.receipt, 202, {
          Location:
            change === "location" ? "/wrong" : `/api/v1/evaluation-runs/${f.receipt.run_id}`,
        }),
      )
      .mockResolvedValueOnce(
        change === "read-denied"
          ? json({ error: { code: "GC-FORBIDDEN", message: "scope revoked" } }, 403)
          : json(f.run),
      ),
  );
  await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
    outcomeUnknown: true,
  });
});

it("does not retry automatically and reuses the exact original key after a network loss", async () => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked);
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software lost receipt"))
    .mockResolvedValueOnce(
      json(f.receipt, 202, { Location: `/api/v1/evaluation-runs/${f.run.run_id}` }),
    )
    .mockResolvedValueOnce(json(f.run));
  vi.stubGlobal("fetch", fetch);
  await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
    outcomeUnknown: true,
  });
  expect(fetch).toHaveBeenCalledTimes(1);
  await submitEvaluationStart(attempt, f.principal);
  expect(fetch.mock.calls[0]?.[1]?.headers).toEqual(fetch.mock.calls[1]?.[1]?.headers);
  expect(fetch.mock.calls[0]?.[1]?.body).toEqual(fetch.mock.calls[1]?.[1]?.body);
});

it("distinguishes a definite POST rejection and blocks a different principal before network I/O", async () => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked);
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValue(json({ error: { code: "GC-FORBIDDEN", message: "denied" } }, 403));
  vi.stubGlobal("fetch", fetch);
  await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
    outcomeUnknown: false,
  });
  await expect(
    submitEvaluationStart(attempt, { ...f.principal, principal_id: "different" }),
  ).rejects.toThrow("身份或租户");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("a later rejection cannot erase uncertainty from an earlier lost creation receipt", async () => {
  const f = startVectors();
  const attempt = evaluationStartAttempt(f.principal, f.candidate, f.plan, f.checked);
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockRejectedValueOnce(new TypeError("software lost commit receipt"))
    .mockResolvedValueOnce(
      json({ error: { code: "GC-FORBIDDEN", message: "permission revoked" } }, 403),
    );
  vi.stubGlobal("fetch", fetch);
  await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
    outcomeUnknown: true,
  });
  await expect(submitEvaluationStart(attempt, f.principal)).rejects.toMatchObject({
    outcomeUnknown: true,
  });
  expect(attempt.mayHaveCommitted).toBe(true);
  expect(fetch.mock.calls[0]?.[1]?.body).toEqual(fetch.mock.calls[1]?.[1]?.body);
});

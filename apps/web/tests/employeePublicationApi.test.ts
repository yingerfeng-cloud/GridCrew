import type { CurrentPrincipal } from "@gridcrew/contracts";
import { afterEach, expect, it, vi } from "vitest";
import {
  readEmployeePublication,
  requestEmployeePublication,
  type PublicationOperation,
  type PublicationSelection,
} from "../src/employeePublicationApi";
import type { EvaluationCandidate, EvaluationRun } from "../src/evaluationRunApi";
import fixture from "./fixtures/employee-publication.json";

const data = fixture.passed;
const selection: PublicationSelection = {
  candidate: data.candidate as EvaluationCandidate,
  result: { run: data.run as EvaluationRun, resultId: data.result_id },
};
const principal: CurrentPrincipal = {
  principal_id: data.operation.requested_by,
  selected_tenant_id: data.operation.reference.tenant_id,
  actor_type: "human",
  display_name: "软件测试发布者",
  csrf_token: "fixture",
  tenants: [],
};
const response = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
type FetchFunction = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
afterEach(() => vi.unstubAllGlobals());

it("posts only frozen references with session CSRF and a reusable idempotency key", async () => {
  const fetch = vi.fn<FetchFunction>().mockResolvedValue(response(data.operation, 202));
  vi.stubGlobal("fetch", fetch);
  const op = await requestEmployeePublication(selection, principal, "stable-key");
  expect(op.reference.operation_id).toBe(data.operation.reference.operation_id);
  const [url, init] = fetch.mock.calls[0]!;
  if (!init || typeof init.body !== "string") throw new Error("Expected actual JSON request");
  const requestUrl = typeof url === "string" ? url : url instanceof URL ? url.href : url.url;
  expect(new URL(requestUrl).pathname).toBe(
    `/api/v1/employee-releases/${selection.candidate.release_id}/publication-requests`,
  );
  expect(new Headers(init.headers).get("X-CSRF-Token")).toBe("fixture");
  expect(new Headers(init.headers).get("Idempotency-Key")).toBe("stable-key");
  expect(JSON.parse(init.body)).toEqual(data.operation.request);
  expect(init.credentials).toBe("include");
  expect(init.cache).toBe("no-store");
  expect(init.body).not.toContain('"passed"');
});

it("includes both original baseline references for a version upgrade", async () => {
  const c = fixture.comparison;
  const chosen: PublicationSelection = {
    candidate: c.candidate as EvaluationCandidate,
    result: { run: c.run as EvaluationRun, resultId: c.result_id },
    baseline: { run: c.baseline_run as EvaluationRun, resultId: c.baseline_result_id },
  };
  const fetch = vi.fn<FetchFunction>().mockResolvedValue(response(c.operation, 202));
  vi.stubGlobal("fetch", fetch);
  await requestEmployeePublication(chosen, principal, "upgrade");
  const init = fetch.mock.calls[0]?.[1];
  if (typeof init?.body !== "string") throw new Error("Expected actual JSON request");
  const body = JSON.parse(init.body) as Record<string, unknown>;
  expect(body.baseline_run_id).toBe(c.baseline_run.run_id);
  expect(body.baseline_result_id).toBe(c.baseline_result_id);
});

it("does not confuse a completed unknown gate with a published version", async () => {
  const u = fixture.unknown;
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(u.view)));
  const value = await readEmployeePublication(
    u.operation as PublicationOperation,
    selection,
    principal,
  );
  expect(value.native_status).toBe("completed");
  expect(value.receipt?.decision).toBe("unknown");
  expect(value.receipt?.publication_id).toBeNull();
});

it.each(["tenant", "operation", "receipt", "gate", "published", "reason", "proof", "state"])(
  "rejects a %s mismatch in the original publication response",
  async (field) => {
    const value = structuredClone(data.view);
    if (field === "tenant")
      value.operation.reference.tenant_id = "00000000-0000-0000-0000-000000000099";
    if (field === "operation")
      value.operation.reference.operation_id = "00000000-0000-0000-0000-000000000099";
    if (field === "receipt") Object.assign(value, { receipt: null });
    if (field === "gate") value.receipt.gate_id = "00000000-0000-0000-0000-000000000000";
    if (field === "published") Object.assign(value.receipt, { publication_id: null });
    if (field === "reason") Object.assign(value.receipt, { reasons: ["client_passed"] });
    if (field === "proof") value.receipt.proof_checksum = "invalid";
    if (field === "state") value.native_status = "client_passed";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(value)));
    await expect(
      readEmployeePublication(data.operation as PublicationOperation, selection, principal),
    ).rejects.toThrow(/发布/);
  },
);

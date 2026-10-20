import type { components } from "@gridcrew/contracts";
import { afterEach, expect, it, vi } from "vitest";

import { comparisonMoneyDelta, readEvaluationComparison } from "../src/evaluationComparisonApi";
import fixture from "./fixtures/evaluation-comparison.json";

type Schemas = components["schemas"];
const baseline = fixture.baseline_candidate as Schemas["AssemblyCandidateView"];
const candidate = fixture.candidate as Schemas["AssemblyCandidateView"];
const before = {
  run: fixture.baseline_run as Schemas["EvaluationRunView"],
  resultId: fixture.comparison.baseline.receipt.document.result_id,
};
const after = {
  run: fixture.run as Schemas["EvaluationRunView"],
  resultId: fixture.comparison.candidate.receipt.document.result_id,
};
afterEach(() => vi.unstubAllGlobals());

it("reads the exact chosen result pair through a private GET and retains all three rounds", async () => {
  const fetch = vi.fn(() => Promise.resolve(new Response(JSON.stringify(fixture.comparison))));
  vi.stubGlobal("fetch", fetch);
  const signal = new AbortController().signal;
  const result = await readEvaluationComparison(baseline, candidate, before, after, signal);
  expect(result.comparison_status).toBe("hard_regression");
  expect(result.cases).toHaveLength(180);
  const [path, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
  expect(path).toContain(`/evaluation-runs/${after.run.run_id}/comparison?`);
  const query = new URL(path, "http://software-only").searchParams;
  expect(query.get("baseline_result_id")).toBe(before.resultId);
  expect(query.get("result_id")).toBe(after.resultId);
  expect(init.cache).toBe("no-store");
  expect(init.signal).toBe(signal);
});

it("rejects a run belonging to a different candidate before making any request", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  await expect(
    readEvaluationComparison(baseline, candidate, { ...before, run: after.run }, after),
  ).rejects.toThrow("不属于");
  expect(fetch).not.toHaveBeenCalled();
});

it.each(["employee", "tenant", "result", "candidate", "partial", "duplicate_task"])(
  "rejects a %s response without substituting another pair",
  async (field) => {
    const value = structuredClone(fixture.comparison);
    if (field === "employee") value.employee_id = "foreign";
    if (field === "tenant") value.candidate.receipt.document.scope.tenant_id = "foreign";
    if (field === "result") value.baseline.receipt.document.result_id = after.resultId;
    if (field === "candidate")
      value.baseline.receipt.document.candidate.object_id = candidate.release_id;
    if (field === "partial") value.cases.pop();
    if (field === "duplicate_task")
      value.cases[0]!.baseline_task_id = value.cases[1]!.baseline_task_id;
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify(value)))),
    );
    await expect(readEvaluationComparison(baseline, candidate, before, after)).rejects.toThrow(
      "不一致",
    );
  },
);

it("preserves signed exact monetary strings, known zero and unknown amounts", () => {
  expect(comparisonMoneyDelta("-1.00000001")).toBe("-1.00000001 元");
  expect(comparisonMoneyDelta("0.01000001")).toBe("+0.01000001 元");
  expect(comparisonMoneyDelta("0.00000000")).toBe("0.00000000 元");
  expect(comparisonMoneyDelta(null)).toBe("未知");
});

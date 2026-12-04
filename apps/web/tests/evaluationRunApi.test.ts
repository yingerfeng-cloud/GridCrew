import { afterEach, expect, it, vi } from "vitest";

import {
  evaluationMoney,
  listEvaluationResults,
  listEvaluationRuns,
  readEvaluationCaseProgress,
  readEvaluationCollection,
  readEvaluationResult,
  type EvaluationResult,
} from "../src/evaluationRunApi";
import fixture from "./fixtures/evaluation-read.json";
import type { components } from "@gridcrew/contracts";

type Schemas = components["schemas"];
const candidate = fixture.candidate as Schemas["AssemblyCandidateView"];
const run = fixture.run as Schemas["EvaluationRunView"];
const resultId = fixture.result.receipt.document.result_id;
afterEach(() => vi.unstubAllGlobals());
function response(value: unknown) {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

it("reads fixed run/result/progress references without writing or reusing the browser cache", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(response({ items: [run], next_offset: null }))
    .mockResolvedValueOnce(response(fixture.locators))
    .mockResolvedValueOnce(response(fixture.collection))
    .mockResolvedValueOnce(response(fixture.progress))
    .mockResolvedValueOnce(response(fixture.result));
  vi.stubGlobal("fetch", fetch);
  expect((await listEvaluationRuns(candidate)).items[0]?.run_id).toBe(run.run_id);
  expect((await listEvaluationResults(run)).items[0]?.result_id).toBe(resultId);
  expect((await readEvaluationCollection(run)).publication_qualification).toBe("not_issued");
  expect((await readEvaluationCaseProgress(run)).assessment).toBe("not_scored");
  expect((await readEvaluationResult(run, resultId)).judgment.status).toBe("unknown");
  for (const [, init] of fetch.mock.calls)
    expect(init).toMatchObject({ cache: "no-store", credentials: "include" });
  expect(
    fetch.mock.calls.every(([, init]) => {
      const options = init as RequestInit | undefined;
      return !options?.method || options.method === "GET";
    }),
  ).toBe(true);
});

it.each([
  [
    "tenant",
    (v: EvaluationResult) => {
      v.receipt.document.scope.tenant_id = "foreign";
    },
  ],
  [
    "candidate",
    (v: EvaluationResult) => {
      v.receipt.document.candidate.checksum = "f".repeat(64);
    },
  ],
  [
    "suite",
    (v: EvaluationResult) => {
      v.receipt.document.suite_version += 1;
    },
  ],
  [
    "incomplete cohort",
    (v: EvaluationResult) => {
      v.judgment.cases.pop();
    },
  ],
  [
    "duplicate assignment",
    (v: EvaluationResult) => {
      v.judgment.cases[1] = v.judgment.cases[0]!;
    },
  ],
] as const)("rejects a %s response before rendering any score", async (_, change) => {
  const value = structuredClone(fixture.result) as EvaluationResult;
  change(value);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(value)));
  await expect(readEvaluationResult(run, resultId)).rejects.toThrow("完整结果与所选候选");
});

it("rejects mixed candidate discovery and invalid progress pagination", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(
        response({
          items: [{ ...run, candidate: { ...run.candidate, object_id: "foreign" } }],
          next_offset: null,
        }),
      )
      .mockResolvedValueOnce(response({ ...fixture.progress, next_offset: 179 })),
  );
  await expect(listEvaluationRuns(candidate)).rejects.toThrow("当前候选");
  await expect(readEvaluationCaseProgress(run)).rejects.toThrow("分页");
});

it("keeps unknown cost distinct from known zero and preserves small exact amounts", () => {
  expect(evaluationMoney(null)).toBe("未知");
  expect(evaluationMoney(undefined)).toBe("未知");
  expect(evaluationMoney(0)).toBe("¥0");
  expect(evaluationMoney("0.00001")).toBe("¥0.00001");
});

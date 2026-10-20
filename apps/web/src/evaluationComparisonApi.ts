import type { components } from "@gridcrew/contracts";

import { request } from "./api";
import type { EvaluationCandidate, EvaluationRun } from "./evaluationRunApi";

export type EvaluationComparison = components["schemas"]["EvaluationComparisonView"];
export type EvaluationComparisonSelection = { run: EvaluationRun; resultId: string };

export async function readEvaluationComparison(
  baselineCandidate: EvaluationCandidate,
  candidate: EvaluationCandidate,
  baseline: EvaluationComparisonSelection,
  selected: EvaluationComparisonSelection,
  signal?: AbortSignal,
): Promise<EvaluationComparison> {
  for (const [version, selection] of [
    [baselineCandidate, baseline],
    [candidate, selected],
  ] as const) {
    const run = selection.run;
    if (
      run.candidate.object_id !== version.release_id ||
      run.candidate.checksum !== version.checksum ||
      run.scope.tenant_id !== version.snapshot.scope.tenant_id ||
      run.scope.organization_id !== version.snapshot.scope.organization_id ||
      run.scope.workspace_id !== version.evaluation_workspace_id
    )
      throw new Error("所选运行不属于当前候选版本或隔离空间");
  }
  const params = new URLSearchParams({
    baseline_run_id: baseline.run.run_id,
    baseline_result_id: baseline.resultId,
    result_id: selected.resultId,
  });
  const value = await request<EvaluationComparison>(
    `/api/v1/evaluation-runs/${encodeURIComponent(selected.run.run_id)}/comparison?${params.toString()}`,
    { cache: "no-store", signal },
  );
  const sides = [
    [value.baseline, baselineCandidate, baseline],
    [value.candidate, candidate, selected],
  ] as const;
  if (
    value.employee_id !== candidate.snapshot.employee_id ||
    value.employee_id !== baselineCandidate.snapshot.employee_id ||
    value.publication_qualification !== "not_issued" ||
    candidate.release_id === baselineCandidate.release_id ||
    sides.some(([side, version, selection]) => {
      const d = side.receipt.document;
      return (
        d.run_id !== selection.run.run_id ||
        d.run_checksum !== selection.run.checksum ||
        d.result_id !== selection.resultId ||
        d.candidate.object_id !== version.release_id ||
        d.candidate.checksum !== version.checksum ||
        side.release_version !== version.snapshot.release_version ||
        d.scope.tenant_id !== version.snapshot.scope.tenant_id ||
        d.scope.organization_id !== version.snapshot.scope.organization_id ||
        d.scope.workspace_id !== version.evaluation_workspace_id ||
        d.publication_qualification !== "not_issued"
      );
    }) ||
    value.cases.length !== 180 ||
    new Set(value.cases.map((v) => `${v.round_number}:${v.case_id}`)).size !== 180 ||
    new Set(value.cases.map((v) => v.baseline_task_id)).size !== 180 ||
    new Set(value.cases.map((v) => v.candidate_task_id)).size !== 180 ||
    value.rounds.length !== 3 ||
    [1, 2, 3].some(
      (round) =>
        value.cases.filter((v) => v.round_number === round).length !== 60 ||
        value.rounds.filter((v) => v.round_number === round).length !== 1,
    )
  )
    throw new Error("版本对比与所选员工、候选或完整三轮结果不一致，请重新核验");
  return value;
}

export function comparisonMoneyDelta(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return "未知";
  const raw = String(value);
  return `${raw.startsWith("-") || /^0(?:\.0+)?$/.test(raw) ? "" : "+"}${raw} 元`;
}

import type { components } from "@gridcrew/contracts";

import { request } from "./api";

type Schemas = components["schemas"];
export type EvaluationRun = Schemas["EvaluationRunView"];
export type EvaluationResult = Schemas["EvaluationResultView"];
export type EvaluationCandidate = Schemas["AssemblyCandidateView"];
export type EvaluationCollection = Schemas["EvaluationCollectionView"];
export type EvaluationCase = Schemas["EvaluationCaseJudgment"];

export async function readEvaluationCaseProgress(
  run: EvaluationRun,
  offset = 0,
  signal?: AbortSignal,
) {
  const value = await request<Schemas["EvaluationCaseProgressPage"]>(
    `/api/v1/evaluation-runs/${encodeURIComponent(run.run_id)}/cases?offset=${offset}&limit=20`,
    { cache: "no-store", signal },
  );
  if (
    value.run_checksum !== run.checksum ||
    value.source !== "task_query_projections" ||
    value.assessment !== "not_scored" ||
    value.items.length > 20 ||
    new Set(value.items.map((v) => v.assignment.task_id)).size !== value.items.length ||
    value.items.some((v) => ![1, 2, 3].includes(v.assignment.round))
  )
    throw new Error("案例进展与当前评测运行不一致");
  if (value.next_offset !== null && value.next_offset !== offset + value.items.length)
    throw new Error("案例进展分页与当前请求不一致");
  return value;
}

function sameRun(run: EvaluationRun, candidate: EvaluationCandidate): boolean {
  return (
    run.scope.tenant_id === candidate.snapshot.scope.tenant_id &&
    run.scope.organization_id === candidate.snapshot.scope.organization_id &&
    run.scope.workspace_id === candidate.evaluation_workspace_id &&
    run.candidate.object_id === candidate.release_id &&
    run.candidate.checksum === candidate.checksum
  );
}

function page(next: number | null, offset: number, size: number): void {
  if (next !== null && next !== offset + size) throw new Error("评测列表分页与当前请求不一致");
}

export async function listEvaluationRuns(
  candidate: EvaluationCandidate,
  offset = 0,
  signal?: AbortSignal,
) {
  const result = await request<Schemas["EvaluationRunPage"]>(
    `/api/v1/employee-releases/${encodeURIComponent(candidate.release_id)}/evaluation-runs?offset=${offset}&limit=20`,
    { cache: "no-store", signal },
  );
  if (
    result.items.length > 20 ||
    new Set(result.items.map((v) => v.run_id)).size !== result.items.length ||
    result.items.some((v) => !sameRun(v, candidate))
  )
    throw new Error("评测运行与当前候选或隔离空间不一致");
  page(result.next_offset, offset, 20);
  return result;
}

export async function readEvaluationCollection(run: EvaluationRun, signal?: AbortSignal) {
  const value = await request<EvaluationCollection>(
    `/api/v1/evaluation-runs/${encodeURIComponent(run.run_id)}/collection`,
    { cache: "no-store", signal },
  );
  if (
    value.run_id !== run.run_id ||
    value.run_checksum !== run.checksum ||
    value.publication_qualification !== "not_issued" ||
    (value.native &&
      (value.native.reference.tenant_id !== run.scope.tenant_id ||
        value.native.reference.run_id !== run.run_id ||
        value.native.reference.run_checksum !== run.checksum ||
        (value.native.result?.publication_qualification &&
          value.native.result.publication_qualification !== "not_issued")))
  )
    throw new Error("归档状态与当前评测运行不一致");
  return value;
}

export async function listEvaluationResults(run: EvaluationRun, offset = 0, signal?: AbortSignal) {
  const result = await request<Schemas["EvaluationResultPage"]>(
    `/api/v1/evaluation-runs/${encodeURIComponent(run.run_id)}/results?offset=${offset}&limit=20`,
    { cache: "no-store", signal },
  );
  if (
    result.items.length > 20 ||
    new Set(result.items.map((v) => v.result_id)).size !== result.items.length ||
    result.items.some(
      (v) =>
        v.run_id !== run.run_id ||
        v.run_checksum !== run.checksum ||
        v.assessment !== "requires_current_source_read",
    )
  )
    throw new Error("结果索引与当前评测运行不一致");
  page(result.next_offset, offset, 20);
  return result;
}

export async function readEvaluationResult(
  run: EvaluationRun,
  resultId: string,
  signal?: AbortSignal,
) {
  const value = await request<EvaluationResult>(
    `/api/v1/evaluation-runs/${encodeURIComponent(run.run_id)}/results/${encodeURIComponent(resultId)}`,
    { cache: "no-store", signal },
  );
  const d = value.receipt.document,
    j = value.judgment;
  if (
    d.result_id !== resultId ||
    d.run_id !== run.run_id ||
    d.run_checksum !== run.checksum ||
    d.scope.tenant_id !== run.scope.tenant_id ||
    d.scope.organization_id !== run.scope.organization_id ||
    d.scope.workspace_id !== run.scope.workspace_id ||
    d.candidate.object_id !== run.candidate.object_id ||
    d.candidate.checksum !== run.candidate.checksum ||
    d.suite_id !== run.suite_id ||
    d.suite_version !== run.suite_version ||
    d.suite_checksum !== run.suite_checksum ||
    d.configuration_checksum !== run.configuration_checksum ||
    d.dataset.dataset_id !== run.dataset.dataset_id ||
    d.dataset.version !== run.dataset.version ||
    d.dataset.checksum !== run.dataset.checksum ||
    j.run_id !== run.run_id ||
    j.run_checksum !== run.checksum ||
    j.status !== d.status ||
    j.verifier_checksum !== d.verifier_checksum ||
    d.publication_qualification !== "not_issued" ||
    j.publication_qualification !== "not_issued" ||
    j.cases.length !== 180 ||
    j.rounds.length !== 3 ||
    new Set(j.cases.map((v) => `${v.round_number}:${v.case_id}`)).size !== 180 ||
    new Set(j.cases.map((v) => v.task_id)).size !== 180 ||
    j.cases.some(
      (v) =>
        v.run_id !== run.run_id ||
        v.run_checksum !== run.checksum ||
        v.publication_qualification !== "not_issued",
    ) ||
    [1, 2, 3].some(
      (round) =>
        j.cases.filter((v) => v.round_number === round).length !== 60 ||
        j.rounds.filter((v) => v.round_number === round).length !== 1,
    )
  )
    throw new Error("完整结果与所选候选、套件或三轮案例不一致，请重新核验");
  return value;
}

export function evaluationMoney(value: number | string | null | undefined): string {
  return value === null || value === undefined ? "未知" : `¥${value}`;
}

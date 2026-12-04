import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { request } from "./api";
import type { EvaluationComparisonSelection } from "./evaluationComparisonApi";
import type { EvaluationCandidate } from "./evaluationRunApi";

type S = components["schemas"];
export type PublicationOperation = S["EmployeePublicationOperation"];
export type PublicationView = S["EmployeePublicationOperationView"];
export type PublicationSelection = {
  candidate: EvaluationCandidate;
  result: EvaluationComparisonSelection;
  baseline?: EvaluationComparisonSelection;
};
const checksum = /^[0-9a-f]{64}$/;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const realId = (v: string) => uuid.test(v) && v !== "00000000-0000-0000-0000-000000000000";
const sameReference = (
  a: PublicationOperation["reference"],
  b: PublicationOperation["reference"],
) => (Object.keys(b) as (keyof typeof b)[]).every((k) => a[k] === b[k]);
const reasons = new Set([
  "evaluation_not_passed",
  "evaluation_sources_changed",
  "shared_funding_not_passed",
  "comparison_required",
  "comparison_not_clear",
]);

function body(selection: PublicationSelection): S["RequestEmployeePublication"] {
  const { candidate, result, baseline } = selection;
  if (
    result.run.candidate.object_id !== candidate.release_id ||
    result.run.candidate.checksum !== candidate.checksum ||
    result.run.scope.tenant_id !== candidate.snapshot.scope.tenant_id ||
    (baseline &&
      (baseline.run.run_id === result.run.run_id ||
        baseline.run.scope.tenant_id !== candidate.snapshot.scope.tenant_id ||
        baseline.run.scope.organization_id !== candidate.snapshot.scope.organization_id))
  )
    throw new Error("发布引用与当前候选或所选评测不一致");
  return {
    candidate_checksum: candidate.checksum,
    dependency_checksum: candidate.snapshot.dependency_checksum,
    evaluation_run_id: result.run.run_id,
    evaluation_result_id: result.resultId,
    baseline_run_id: baseline?.run.run_id ?? null,
    baseline_result_id: baseline?.resultId ?? null,
  };
}

function checkOperation(
  value: PublicationOperation,
  selection: PublicationSelection,
  principal: CurrentPrincipal,
): PublicationOperation {
  const expected = body(selection),
    c = selection.candidate;
  if (
    value.reference.tenant_id !== principal.selected_tenant_id ||
    value.reference.tenant_id !== c.snapshot.scope.tenant_id ||
    value.reference.release_id !== c.release_id ||
    value.employee_id !== c.snapshot.employee_id ||
    value.organization_id !== c.snapshot.scope.organization_id ||
    value.requested_by !== principal.principal_id ||
    !realId(value.reference.operation_id) ||
    !realId(value.reference.command_id) ||
    !checksum.test(value.reference.request_checksum) ||
    value.reference.schema_version !== 1 ||
    Object.entries(expected).some(([k, v]) => value.request[k as keyof typeof expected] !== v)
  )
    throw new Error("发布请求回执与当前候选、操作者或评测引用不一致");
  return value;
}

export async function requestEmployeePublication(
  selection: PublicationSelection,
  principal: CurrentPrincipal,
  key: string,
  signal?: AbortSignal,
): Promise<PublicationOperation> {
  return checkOperation(
    await request<PublicationOperation>(
      `/api/v1/employee-releases/${encodeURIComponent(selection.candidate.release_id)}/publication-requests`,
      {
        method: "POST",
        cache: "no-store",
        signal,
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": principal.csrf_token,
          "Idempotency-Key": key,
        },
        body: JSON.stringify(body(selection)),
      },
    ),
    selection,
    principal,
  );
}

export async function readEmployeePublication(
  operation: PublicationOperation,
  selection: PublicationSelection,
  principal: CurrentPrincipal,
  signal?: AbortSignal,
): Promise<PublicationView> {
  const value = await request<PublicationView>(
    `/api/v1/employee-publication-operations/${encodeURIComponent(operation.reference.operation_id)}`,
    { cache: "no-store", signal },
  );
  checkOperation(value.operation, selection, principal);
  if (
    !sameReference(value.operation.reference, operation.reference) ||
    value.operation.requested_at !== operation.requested_at ||
    !["pending", "leased", "acknowledged", "rejected", "outcome_unknown", "quarantined"].includes(
      value.dispatch_status,
    ) ||
    ![
      "not_started",
      "running",
      "completed",
      "failed",
      "canceled",
      "terminated",
      "timed_out",
      "unavailable",
    ].includes(value.native_status)
  )
    throw new Error("发布状态不属于当前原始请求");
  const r = value.receipt;
  if (
    (value.native_status === "completed" && !r) ||
    (r &&
      (!sameReference(r.reference, operation.reference) ||
        r.employee_id !== operation.employee_id ||
        !realId(r.gate_id) ||
        !checksum.test(r.proof_checksum) ||
        !["passed", "failed", "unknown"].includes(r.decision) ||
        r.reasons.length > 5 ||
        new Set(r.reasons).size !== r.reasons.length ||
        r.reasons.some((v) => !reasons.has(v)) ||
        (r.decision === "passed") !== (r.publication_id !== null) ||
        (r.decision === "passed") !== (r.reasons.length === 0) ||
        (r.publication_id !== null && !realId(r.publication_id))))
  )
    throw new Error("发布业务回执不完整，请重新核对");
  return value;
}

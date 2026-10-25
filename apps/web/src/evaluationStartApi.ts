import type { components, CurrentPrincipal } from "@gridcrew/contracts";

import { GridCrewApiError, request, requestWithHeaders } from "./api";
import {
  approvalDocumentBindings,
  isApprovalDocumentBindings,
  sameEvaluationRuntimeBindings,
} from "./evaluationRuntimeBindings";
import { realId } from "./formalTaskApi";

type S = components["schemas"];
type Candidate = S["AssemblyCandidateView"];
type Plan = S["CandidateEvaluationPlanView"];
export type CheckedAssignment = S["CheckedEvaluationHumanAssignment"];
export type EvaluationStartAttempt = {
  actor: string;
  tenant: string;
  key: string;
  payload: S["CreateEvaluationRunRequest"];
  expected: {
    organization_id: string | null;
    workspace_id: string;
    release_version: number;
    configuration_checksum: string;
    dataset: S["DatasetVersionReference"];
    case_ids: string[];
  };
  mayHaveCommitted: boolean;
};
export type EvaluationStartReference = Pick<
  S["EvaluationRunReceipt"],
  "run_id" | "checksum" | "created_at"
>;
export class EvaluationStartError extends Error {
  constructor(
    message: string,
    readonly outcomeUnknown: boolean,
  ) {
    super(message);
    this.name = "EvaluationStartError";
  }
}

export function evaluationStartAttempt(
  principal: CurrentPrincipal,
  candidate: Candidate,
  plan: Plan,
  checked: CheckedAssignment,
  bindApprovalDocument = false,
): EvaluationStartAttempt {
  const human = checked.human_approval;
  const excluded = [
    principal.principal_id,
    candidate.evaluation_principal_id,
    candidate.snapshot.employee.principal_id,
  ];
  if (
    candidate.snapshot.scope.tenant_id !== principal.selected_tenant_id ||
    plan.tenant_id !== principal.selected_tenant_id ||
    plan.release_id !== candidate.release_id ||
    plan.candidate_checksum !== candidate.checksum ||
    plan.configuration_status !== "matches" ||
    plan.checks.length !== 10 ||
    plan.checks.some((c) => c.status !== "matches") ||
    plan.cases.length !== 60 ||
    new Set(plan.cases.map((c) => c.case_id)).size !== 60 ||
    plan.evaluation_context_id !== candidate.evaluation_context_id ||
    plan.evaluation_principal_id !== candidate.evaluation_principal_id ||
    plan.evaluation_scope.tenant_id !== principal.selected_tenant_id ||
    plan.evaluation_scope.organization_id !== candidate.snapshot.scope.organization_id ||
    plan.evaluation_scope.workspace_id !== candidate.evaluation_workspace_id ||
    checked.tenant_id !== principal.selected_tenant_id ||
    checked.release_id !== candidate.release_id ||
    checked.candidate_checksum !== candidate.checksum ||
    checked.workspace_id !== candidate.evaluation_workspace_id ||
    checked.evaluation_context_id !== candidate.evaluation_context_id ||
    checked.execution_principal_id !== candidate.evaluation_principal_id ||
    checked.status !== "eligible_at_check" ||
    !realId(human.approver_principal_id) ||
    excluded.includes(human.approver_principal_id) ||
    (human.escalation_principal_id != null &&
      (!realId(human.escalation_principal_id) ||
        human.escalation_principal_id === human.approver_principal_id ||
        excluded.includes(human.escalation_principal_id)))
  )
    throw new EvaluationStartError("请核对当前候选、完整套件和独立人工指派", false);
  return structuredClone({
    actor: principal.principal_id,
    tenant: principal.selected_tenant_id,
    key: crypto.randomUUID(),
    mayHaveCommitted: false,
    expected: {
      organization_id: candidate.snapshot.scope.organization_id ?? null,
      workspace_id: candidate.evaluation_workspace_id,
      release_version: candidate.snapshot.release_version,
      configuration_checksum: plan.configuration_checksum,
      dataset: plan.dataset,
      case_ids: plan.cases.map((item) => item.case_id),
    },
    payload: {
      release_id: candidate.release_id,
      candidate_checksum: candidate.checksum,
      suite_id: plan.suite_id,
      suite_version: plan.suite_version,
      suite_checksum: plan.suite_checksum,
      human_approval: human,
      ...(bindApprovalDocument ? { runtime_bindings: approvalDocumentBindings() } : {}),
    },
  });
}

export async function submitEvaluationStart(
  attempt: EvaluationStartAttempt,
  principal: CurrentPrincipal,
  onAccepted?: (reference: EvaluationStartReference) => void,
): Promise<S["EvaluationRunView"]> {
  if (attempt.actor !== principal.principal_id || attempt.tenant !== principal.selected_tenant_id)
    throw new EvaluationStartError(
      "身份或租户已变化，不能提交原评测请求",
      attempt.mayHaveCommitted,
    );
  if (
    attempt.payload.runtime_bindings !== undefined &&
    !isApprovalDocumentBindings(attempt.payload.runtime_bindings)
  )
    throw new EvaluationStartError("评测文档绑定配置无效，请重新核对", attempt.mayHaveCommitted);
  let accepted: { data: S["EvaluationRunReceipt"]; headers: Headers };
  const previousUncertainty = attempt.mayHaveCommitted;
  attempt.mayHaveCommitted = true;
  try {
    accepted = await requestWithHeaders<S["EvaluationRunReceipt"]>(
      `/api/v1/employee-releases/${encodeURIComponent(attempt.payload.release_id)}/evaluation-runs`,
      {
        method: "POST",
        cache: "no-store",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": principal.csrf_token,
          "Idempotency-Key": attempt.key,
        },
        body: JSON.stringify(attempt.payload),
      },
    );
  } catch (error) {
    const rejected =
      error instanceof GridCrewApiError &&
      [400, 401, 403, 404, 409, 422].includes(error.httpStatus ?? 0);
    attempt.mayHaveCommitted = previousUncertainty || !rejected;
    throw new EvaluationStartError(
      error instanceof Error ? error.message : "评测请求回执尚未确认",
      attempt.mayHaveCommitted,
    );
  }
  try {
    const { data, headers } = accepted;
    const cases = new Set(attempt.expected.case_ids);
    if (
      !realId(data.run_id) ||
      !/^[0-9a-f]{64}$/.test(data.checksum) ||
      data.created_by !== attempt.actor ||
      data.tasks.length !== 180 ||
      new Set(data.tasks.map((t) => t.task_id)).size !== 180 ||
      new Set(data.tasks.map((t) => `${t.round}:${t.case_id}`)).size !== 180 ||
      data.tasks.some(
        (t) =>
          ![1, 2, 3].includes(t.round) ||
          !cases.has(t.case_id) ||
          !realId(t.task_id) ||
          !/^[0-9a-f]{64}$/.test(t.input_digest),
      ) ||
      headers.get("Location") !== `/api/v1/evaluation-runs/${data.run_id}`
    )
      throw new Error("评测创建回执与完整三轮任务不一致");
    const reference = { run_id: data.run_id, checksum: data.checksum, created_at: data.created_at };
    onAccepted?.(reference);
    return await readEvaluationStartRun(attempt, reference, principal);
  } catch (error) {
    // A successful creation can have committed even if its subsequent read is denied.
    throw new EvaluationStartError(
      error instanceof Error ? error.message : "评测运行尚未确认",
      true,
    );
  }
}

export async function readEvaluationStartRun(
  attempt: EvaluationStartAttempt,
  reference: EvaluationStartReference,
  principal: CurrentPrincipal,
): Promise<S["EvaluationRunView"]> {
  if (attempt.actor !== principal.principal_id || attempt.tenant !== principal.selected_tenant_id)
    throw new EvaluationStartError("身份或租户已变化，不能查询原评测请求", true);
  try {
    const run = await request<S["EvaluationRunView"]>(
      `/api/v1/evaluation-runs/${reference.run_id}`,
      {
        cache: "no-store",
      },
    );
    const { payload: p, expected } = attempt;
    if (
      run.run_id !== reference.run_id ||
      run.checksum !== reference.checksum ||
      run.created_by !== attempt.actor ||
      run.created_at !== reference.created_at ||
      run.scope.tenant_id !== attempt.tenant ||
      (run.scope.organization_id ?? null) !== expected.organization_id ||
      run.scope.workspace_id !== expected.workspace_id ||
      run.candidate.kind !== "employee_release" ||
      run.candidate.object_id !== p.release_id ||
      run.candidate.version !== expected.release_version ||
      run.candidate.checksum !== p.candidate_checksum ||
      run.suite_id !== p.suite_id ||
      run.suite_version !== p.suite_version ||
      run.suite_checksum !== p.suite_checksum ||
      run.configuration_checksum !== expected.configuration_checksum ||
      run.dataset.dataset_id !== expected.dataset.dataset_id ||
      run.dataset.version !== expected.dataset.version ||
      run.dataset.checksum !== expected.dataset.checksum ||
      !sameEvaluationRuntimeBindings(p.runtime_bindings, run.runtime_bindings) ||
      run.human_approval?.approver_principal_id !== p.human_approval.approver_principal_id ||
      (run.human_approval?.escalation_principal_id ?? null) !==
        (p.human_approval.escalation_principal_id ?? null) ||
      run.assigned_task_count !== 180 ||
      run.complete_rounds !== 3 ||
      run.rules.case_count !== 60 ||
      run.rules.complete_rounds !== 3 ||
      run.assessment !== "not_scored"
    )
      throw new Error("评测运行回读与原候选、套件、文档绑定或人工指派不一致");
    return run;
  } catch (error) {
    throw new EvaluationStartError(
      error instanceof Error ? error.message : "评测运行尚未确认",
      true,
    );
  }
}

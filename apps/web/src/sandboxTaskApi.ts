import type { components, CurrentPrincipal, TaskView } from "@gridcrew/contracts";

import { GridCrewApiError, request, requestWithHeaders } from "./api";
import { realId } from "./formalTaskApi";

type S = components["schemas"];
type Candidate = S["AssemblyCandidateView"];
export type SandboxTaskRequest = S["CreateSandboxTaskRequest"];
type SandboxTaskReceipt = S["SandboxTaskResult"];
export type SandboxAttempt = {
  actor: string;
  tenant: string;
  release: string;
  key: string;
  payload: SandboxTaskRequest;
  expected: {
    employee: string;
    organization: string | null;
    workspace: string;
    executionPrincipal: string;
    evaluationContext: string;
  };
  mayHaveCommitted: boolean;
};

export class SandboxTaskError extends Error {
  constructor(
    message: string,
    readonly outcomeUnknown: boolean,
  ) {
    super(message);
    this.name = "SandboxTaskError";
  }
}

export function sandboxAttempt(
  principal: CurrentPrincipal,
  candidate: Candidate,
  payload: SandboxTaskRequest,
): SandboxAttempt {
  if (
    principal.selected_tenant_id !== candidate.snapshot.scope.tenant_id ||
    payload.candidate_checksum !== candidate.checksum ||
    !realId(payload.dataset.dataset_id) ||
    !Number.isSafeInteger(payload.dataset.version) ||
    payload.dataset.version < 1 ||
    !/^[0-9a-f]{64}$/.test(payload.dataset.checksum) ||
    !/^(source_cite|file_verify|delivery_review)-[NS]\d{2}$/.test(payload.case_id) ||
    !/^[a-z][a-z0-9_.-]{0,63}$/.test(payload.budget_round_key) ||
    !payload.reason.trim() ||
    payload.reason.length > 512 ||
    payload.reason !== payload.reason.trim() ||
    payload.reason.includes("\0")
  )
    throw new SandboxTaskError("请核对当前候选、固定数据集案例、测试批次和说明", false);
  const human = payload.human_approval;
  const excluded = [
    principal.principal_id,
    candidate.evaluation_principal_id,
    candidate.snapshot.employee.principal_id,
  ];
  if (
    human &&
    (!realId(human.approver_principal_id) ||
      excluded.includes(human.approver_principal_id) ||
      (human.escalation_principal_id != null &&
        (!realId(human.escalation_principal_id) ||
          excluded.includes(human.escalation_principal_id) ||
          human.escalation_principal_id === human.approver_principal_id)))
  )
    throw new SandboxTaskError("请选择独立人工审批人并检查当前指派", false);
  return structuredClone({
    actor: principal.principal_id,
    tenant: principal.selected_tenant_id,
    release: candidate.release_id,
    key: crypto.randomUUID(),
    payload,
    expected: {
      employee: candidate.snapshot.employee_id,
      organization: candidate.snapshot.scope.organization_id ?? null,
      workspace: candidate.evaluation_workspace_id,
      executionPrincipal: candidate.evaluation_principal_id,
      evaluationContext: candidate.evaluation_context_id,
    },
    mayHaveCommitted: false,
  });
}

export function checkSandboxTask(task: TaskView, attempt: SandboxAttempt, taskId?: string) {
  const m = task.input_manifest;
  if (
    !realId(task.id) ||
    (taskId !== undefined && task.id !== taskId) ||
    task.tenant_id !== attempt.tenant ||
    task.requester_principal_id !== attempt.actor ||
    task.employee_release_id !== attempt.release ||
    task.organization_id !== attempt.expected.organization ||
    task.workspace_id !== attempt.expected.workspace ||
    !/^[0-9a-f]{64}$/.test(task.input_digest) ||
    m.schema_version !== 2 ||
    m.purpose !== "sandbox" ||
    m.employee_id !== attempt.expected.employee ||
    m.execution_principal_id !== attempt.expected.executionPrincipal ||
    m.evaluation_context_id !== attempt.expected.evaluationContext ||
    (m.approver_principal_id ?? null) !==
      (attempt.payload.human_approval?.approver_principal_id ?? null) ||
    (m.escalation_principal_id ?? null) !==
      (attempt.payload.human_approval?.escalation_principal_id ?? null)
  )
    throw new SandboxTaskError("沙箱任务回执与原候选、身份或隔离空间不一致", true);
}

export async function readSandboxTask(attempt: SandboxAttempt, taskId: string): Promise<TaskView> {
  const task = await request<TaskView>(`/api/v1/tasks/${encodeURIComponent(taskId)}`, {
    cache: "no-store",
  });
  checkSandboxTask(task, attempt, taskId);
  return task;
}

export async function submitSandboxTask(
  attempt: SandboxAttempt,
  principal: CurrentPrincipal,
  onAccepted: (taskId: string) => void,
): Promise<TaskView> {
  if (principal.principal_id !== attempt.actor || principal.selected_tenant_id !== attempt.tenant)
    throw new SandboxTaskError(
      "身份或租户已变化，请恢复原身份查询单次测试",
      attempt.mayHaveCommitted,
    );
  const previous = attempt.mayHaveCommitted;
  attempt.mayHaveCommitted = true;
  let response: { data: SandboxTaskReceipt; headers: Headers };
  try {
    response = await requestWithHeaders<SandboxTaskReceipt>(
      `/api/v1/employee-releases/${encodeURIComponent(attempt.release)}/sandbox-tasks`,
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
    attempt.mayHaveCommitted = previous || !rejected;
    throw new SandboxTaskError(
      error instanceof Error ? error.message : "单次测试回执未确认",
      attempt.mayHaveCommitted,
    );
  }
  const { data, headers } = response;
  if (data.purpose !== "sandbox" || data.counts_toward_evaluation !== false || !data.task)
    throw new SandboxTaskError("单次测试的沙箱用途或评测边界回执不一致", true);
  checkSandboxTask(data.task, attempt);
  if (headers.get("Location") !== `/api/v1/tasks/${data.task.id}`)
    throw new SandboxTaskError("单次测试的任务读取位置与回执不一致", true);
  // Remember the exact task before its read can fail or the login can expire.
  onAccepted(data.task.id);
  return readSandboxTask(attempt, data.task.id);
}

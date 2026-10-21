import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import {
  EvaluationStartError,
  readEvaluationStartRun,
  submitEvaluationStart,
  type EvaluationStartAttempt,
  type EvaluationStartReference,
} from "./evaluationStartApi";
import {
  EvaluationRecoveryError,
  withEvaluationRecovery,
  type EvaluationRecoveryRecord,
  type EvaluationRecoveryScope,
} from "./evaluationStartJournal";

type Candidate = components["schemas"]["AssemblyCandidateView"];
export function evaluationRecoveryScope(
  principal: CurrentPrincipal,
  candidate: Candidate,
): EvaluationRecoveryScope {
  return {
    actor: principal.principal_id,
    tenant: principal.selected_tenant_id ?? "",
    release: candidate.release_id,
  };
}
function currentCandidate(
  attempt: EvaluationStartAttempt,
  principal: CurrentPrincipal,
  candidate: Candidate,
) {
  const { payload: p, expected } = attempt;
  const human = p.human_approval;
  const excluded = [
    principal.principal_id,
    candidate.evaluation_principal_id,
    candidate.snapshot.employee.principal_id,
  ];
  if (
    attempt.actor !== principal.principal_id ||
    attempt.tenant !== principal.selected_tenant_id ||
    p.release_id !== candidate.release_id ||
    p.candidate_checksum !== candidate.checksum ||
    candidate.snapshot.scope.tenant_id !== attempt.tenant ||
    expected.organization_id !== (candidate.snapshot.scope.organization_id ?? null) ||
    expected.workspace_id !== candidate.evaluation_workspace_id ||
    expected.release_version !== candidate.snapshot.release_version ||
    excluded.includes(human.approver_principal_id) ||
    (human.escalation_principal_id != null && excluded.includes(human.escalation_principal_id))
  )
    throw new EvaluationStartError("当前身份或候选与原评测请求不一致，请查询原运行记录", true);
}

export async function recoverEvaluationStart(options: {
  principal: CurrentPrincipal;
  candidate: Candidate;
  create: () => EvaluationStartAttempt;
  fallback: EvaluationStartAttempt | null;
  onRecord: (record: EvaluationRecoveryRecord) => void;
}) {
  const { principal, candidate, create, fallback, onRecord } = options;
  return withEvaluationRecovery(evaluationRecoveryScope(principal, candidate), async (journal) => {
    const saved = journal.read();
    let record = saved && !saved.archived ? saved : null;
    if (
      !record &&
      !saved &&
      fallback &&
      fallback.actor === principal.principal_id &&
      fallback.tenant === principal.selected_tenant_id
    )
      record = {
        profile: "gridcrew.evaluation.start-recovery.v1",
        attempt: fallback,
        archived: false,
      };
    if (!record)
      record = {
        profile: "gridcrew.evaluation.start-recovery.v1",
        attempt: create(),
        archived: false,
      };
    currentCandidate(record.attempt, principal, candidate);
    if (record.receipt) {
      onRecord(record);
      return readEvaluationStartRun(record.attempt, record.receipt, principal);
    }
    const attempt = structuredClone(record.attempt);
    let receipt: EvaluationStartReference | undefined;
    // Persist uncertainty before the first possible POST, while retaining the
    // actual prior uncertainty in memory for a definite first rejection.
    const pending = { ...record, attempt: { ...attempt, mayHaveCommitted: true } };
    try {
      journal.write(pending);
    } catch {
      throw new EvaluationStartError(
        "浏览器未能保存恢复信息，本次评测请求尚未发送",
        attempt.mayHaveCommitted,
      );
    }
    onRecord(pending);
    try {
      return await submitEvaluationStart(attempt, principal, (reference) => {
        receipt = reference;
        const accepted = { ...record, attempt: { ...attempt, mayHaveCommitted: true }, receipt };
        journal.write(accepted);
        onRecord(accepted);
      });
    } catch (error) {
      const next: EvaluationRecoveryRecord = {
        profile: "gridcrew.evaluation.start-recovery.v1",
        attempt: { ...attempt, mayHaveCommitted: Boolean(receipt) || attempt.mayHaveCommitted },
        ...(receipt ? { receipt } : {}),
        archived: false,
      };
      try {
        journal.write(next);
        onRecord(next);
      } catch {
        onRecord({ ...next, attempt: { ...attempt, mayHaveCommitted: true } });
        throw new EvaluationRecoveryError(
          "原评测请求已保留在当前页面，浏览器尚不能保存恢复进展，请先核对原运行",
          true,
        );
      }
      throw error;
    }
  });
}

export async function archiveEvaluationStart(options: {
  principal: CurrentPrincipal;
  candidate: Candidate;
  key: string;
  onRecord: (record: EvaluationRecoveryRecord) => void;
}) {
  const { principal, candidate, key, onRecord } = options;
  return withEvaluationRecovery(evaluationRecoveryScope(principal, candidate), async (journal) => {
    const record = journal.read();
    if (!record || record.archived || record.attempt.key !== key)
      throw new EvaluationRecoveryError("原评测请求已变化，请重新读取", true);
    currentCandidate(record.attempt, principal, candidate);
    if (record.receipt) await readEvaluationStartRun(record.attempt, record.receipt, principal);
    else if (record.attempt.mayHaveCommitted)
      throw new EvaluationRecoveryError("原评测结果尚未确认，请先恢复原请求", true);
    const archived = { ...record, archived: true };
    journal.write(archived);
    onRecord(archived);
  });
}

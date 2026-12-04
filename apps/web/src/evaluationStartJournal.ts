// Local request coordination only. No credentials, source text, eligibility or scores.
import type { EvaluationStartAttempt, EvaluationStartReference } from "./evaluationStartApi";
import { isApprovalDocumentBindings } from "./evaluationRuntimeBindings";

export type EvaluationRecoveryScope = { actor: string; tenant: string; release: string };
export type EvaluationRecoveryRecord = {
  profile: "gridcrew.evaluation.start-recovery.v1";
  attempt: EvaluationStartAttempt;
  receipt?: EvaluationStartReference;
  archived: boolean;
};
export class EvaluationRecoveryError extends Error {
  constructor(
    message: string,
    readonly outcomeUnknown: boolean,
  ) {
    super(message);
    this.name = "EvaluationRecoveryError";
  }
}

const PROFILE = "gridcrew.evaluation.start-recovery.v1";
const CHANGED = "gridcrew-evaluation-recovery-changed";
const MAX_BYTES = 16384;
const uuid = (value: unknown): value is string =>
  typeof value === "string" &&
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) &&
  value !== "00000000-0000-0000-0000-000000000000";
const checksum = (value: unknown) => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
const positive = (value: unknown) =>
  typeof value === "number" && Number.isSafeInteger(value) && value > 0;
function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function fields(value: Record<string, unknown>, required: string[], optional: string[] = []) {
  return (
    required.every((key) => Object.hasOwn(value, key)) &&
    Object.keys(value).every((key) => required.includes(key) || optional.includes(key))
  );
}

export function evaluationRecoveryKey(scope: EvaluationRecoveryScope): string {
  if (![scope.actor, scope.tenant, scope.release].every(uuid))
    throw new EvaluationRecoveryError("当前身份、租户或候选无效，无法读取原评测请求", false);
  return `gridcrew.m3.evaluation-start.v1:${scope.actor}:${scope.tenant}:${scope.release}`;
}

function valid(value: unknown, scope: EvaluationRecoveryScope): value is EvaluationRecoveryRecord {
  if (
    !object(value) ||
    !fields(value, ["profile", "attempt", "archived"], ["receipt"]) ||
    value.profile !== PROFILE ||
    typeof value.archived !== "boolean" ||
    !object(value.attempt)
  )
    return false;
  const a = value.attempt;
  if (
    !fields(a, ["actor", "tenant", "key", "payload", "expected", "mayHaveCommitted"]) ||
    a.actor !== scope.actor ||
    a.tenant !== scope.tenant ||
    !uuid(a.key) ||
    typeof a.mayHaveCommitted !== "boolean" ||
    !object(a.payload) ||
    !object(a.expected)
  )
    return false;
  const p = a.payload,
    e = a.expected;
  if (
    !fields(
      p,
      [
        "release_id",
        "candidate_checksum",
        "suite_id",
        "suite_version",
        "suite_checksum",
        "human_approval",
      ],
      ["runtime_bindings"],
    ) ||
    p.release_id !== scope.release ||
    !checksum(p.candidate_checksum) ||
    !uuid(p.suite_id) ||
    !positive(p.suite_version) ||
    !checksum(p.suite_checksum) ||
    !object(p.human_approval) ||
    (p.runtime_bindings !== undefined && !isApprovalDocumentBindings(p.runtime_bindings))
  )
    return false;
  const human = p.human_approval;
  if (
    !fields(human, ["approver_principal_id"], ["escalation_principal_id"]) ||
    !uuid(human.approver_principal_id) ||
    human.approver_principal_id === scope.actor ||
    (human.escalation_principal_id != null &&
      (!uuid(human.escalation_principal_id) ||
        human.escalation_principal_id === human.approver_principal_id ||
        human.escalation_principal_id === scope.actor))
  )
    return false;
  if (
    !fields(e, [
      "organization_id",
      "workspace_id",
      "release_version",
      "configuration_checksum",
      "dataset",
      "case_ids",
    ]) ||
    (e.organization_id !== null && !uuid(e.organization_id)) ||
    !uuid(e.workspace_id) ||
    !positive(e.release_version) ||
    !checksum(e.configuration_checksum) ||
    !object(e.dataset) ||
    !fields(e.dataset, ["dataset_id", "version", "checksum"]) ||
    !uuid(e.dataset.dataset_id) ||
    !positive(e.dataset.version) ||
    !checksum(e.dataset.checksum) ||
    !Array.isArray(e.case_ids) ||
    e.case_ids.length !== 60 ||
    new Set(e.case_ids).size !== 60 ||
    e.case_ids.some((id: unknown) => typeof id !== "string" || !/^[A-Za-z0-9_.:-]{1,128}$/.test(id))
  )
    return false;
  if (
    value.receipt !== undefined &&
    (!object(value.receipt) ||
      !fields(value.receipt, ["run_id", "checksum", "created_at"]) ||
      !uuid(value.receipt.run_id) ||
      !checksum(value.receipt.checksum) ||
      typeof value.receipt.created_at !== "string" ||
      value.receipt.created_at.length > 64 ||
      !Number.isFinite(Date.parse(value.receipt.created_at)) ||
      !a.mayHaveCommitted)
  )
    return false;
  return !(value.archived && a.mayHaveCommitted && !value.receipt);
}

export function readEvaluationRecovery(
  scope: EvaluationRecoveryScope,
): EvaluationRecoveryRecord | null {
  const key = evaluationRecoveryKey(scope);
  try {
    const raw = window.localStorage.getItem(key);
    if (raw === null) return null;
    if (raw.length > MAX_BYTES || new TextEncoder().encode(raw).length > MAX_BYTES)
      throw new Error();
    const value: unknown = JSON.parse(raw);
    if (JSON.stringify(value) !== raw || !valid(value, scope)) throw new Error();
    return value;
  } catch {
    throw new EvaluationRecoveryError("本机评测恢复信息无法读取，请先核对候选的原运行记录", true);
  }
}

type LockedJournal = {
  read: () => EvaluationRecoveryRecord | null;
  write: (record: EvaluationRecoveryRecord) => void;
};
export async function withEvaluationRecovery<T>(
  scope: EvaluationRecoveryScope,
  action: (journal: LockedJournal) => Promise<T>,
): Promise<T> {
  const key = evaluationRecoveryKey(scope);
  if (typeof navigator === "undefined" || !navigator.locks?.request)
    throw new EvaluationRecoveryError("当前浏览器不支持此评测操作，请升级浏览器后重试", false);
  return navigator.locks.request(key, { mode: "exclusive", ifAvailable: true }, async (lock) => {
    if (!lock)
      throw new EvaluationRecoveryError("另一页面正在处理此候选的评测请求，请稍后核对", true);
    let active = true;
    const journal: LockedJournal = {
      read: () => readEvaluationRecovery(scope),
      write: (record) => {
        if (!active || !valid(record, scope))
          throw new EvaluationRecoveryError("原评测恢复信息不一致，不能替换请求", true);
        const previous = readEvaluationRecovery(scope);
        if (previous && !previous.archived && previous.attempt.key !== record.attempt.key)
          throw new EvaluationRecoveryError("已有待核对的原评测请求，请先处理原请求", true);
        if (
          previous?.attempt.key === record.attempt.key &&
          (JSON.stringify(previous.attempt.payload) !== JSON.stringify(record.attempt.payload) ||
            JSON.stringify(previous.attempt.expected) !== JSON.stringify(record.attempt.expected) ||
            (previous.receipt &&
              JSON.stringify(previous.receipt) !== JSON.stringify(record.receipt)) ||
            (previous.archived && !record.archived))
        )
          throw new EvaluationRecoveryError("原评测请求或回执不能被替换，请重新核对", true);
        const raw = JSON.stringify(record);
        if (new TextEncoder().encode(raw).length > MAX_BYTES)
          throw new EvaluationRecoveryError("原评测恢复信息超过本机保存上限", true);
        try {
          if (window.localStorage.getItem(key) === raw) return;
          window.localStorage.setItem(key, raw);
          if (window.localStorage.getItem(key) !== raw) throw new Error();
        } catch {
          throw new EvaluationRecoveryError("浏览器未能保存原评测恢复信息", true);
        }
        window.dispatchEvent(new CustomEvent(CHANGED, { detail: key }));
      },
    };
    try {
      return await action(journal);
    } finally {
      active = false;
    }
  });
}

export function watchEvaluationRecovery(scope: EvaluationRecoveryScope, refresh: () => void) {
  const key = evaluationRecoveryKey(scope);
  const storage = (event: StorageEvent) => {
    if (event.key === key || event.key === null) refresh();
  };
  const sameWindow = (event: Event) => {
    if (event instanceof CustomEvent && event.detail === key) refresh();
  };
  window.addEventListener("storage", storage);
  window.addEventListener(CHANGED, sameWindow);
  return () => {
    window.removeEventListener("storage", storage);
    window.removeEventListener(CHANGED, sameWindow);
  };
}

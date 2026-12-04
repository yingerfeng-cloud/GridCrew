// Local coordination stores only exact request references and audit reason; never source content or credentials.
import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { realId } from "./formalTaskApi";
import {
  readSandboxTask,
  submitSandboxTask,
  SandboxTaskError,
  type SandboxAttempt,
} from "./sandboxTaskApi";

type Candidate = components["schemas"]["AssemblyCandidateView"];
export type SandboxScope = { actor: string; tenant: string; release: string };
export type SandboxRecovery = {
  profile: "gridcrew.sandbox.start-recovery.v1";
  attempt: SandboxAttempt;
  taskId?: string;
  archived: boolean;
};
const PROFILE = "gridcrew.sandbox.start-recovery.v1";
const CHANGED = "gridcrew-sandbox-recovery-changed";
export function sandboxScope(principal: CurrentPrincipal, candidate: Candidate): SandboxScope {
  return {
    actor: principal.principal_id,
    tenant: principal.selected_tenant_id ?? "",
    release: candidate.release_id,
  };
}
export function sandboxRecoveryKey(scope: SandboxScope) {
  if (![scope.actor, scope.tenant, scope.release].every(realId))
    throw new SandboxTaskError("当前身份、租户或候选无效，无法读取单次测试", false);
  return `gridcrew.m3.sandbox-start.v1:${scope.actor}:${scope.tenant}:${scope.release}`;
}
const object = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const id = (v: unknown): v is string => typeof v === "string" && realId(v);
const checksum = (v: unknown) => typeof v === "string" && /^[0-9a-f]{64}$/.test(v);
const fields = (v: Record<string, unknown>, required: string[], optional: string[] = []) =>
  required.every((k) => Object.hasOwn(v, k)) &&
  Object.keys(v).every((k) => required.includes(k) || optional.includes(k));
function valid(v: unknown, s: SandboxScope): v is SandboxRecovery {
  if (
    !object(v) ||
    !fields(v, ["profile", "attempt", "archived"], ["taskId"]) ||
    v.profile !== PROFILE ||
    typeof v.archived !== "boolean" ||
    !object(v.attempt)
  )
    return false;
  const a = v.attempt;
  if (
    !fields(a, ["actor", "tenant", "release", "key", "payload", "expected", "mayHaveCommitted"]) ||
    a.actor !== s.actor ||
    a.tenant !== s.tenant ||
    a.release !== s.release ||
    !id(a.key) ||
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
      ["candidate_checksum", "dataset", "case_id", "budget_round_key", "reason"],
      ["human_approval"],
    ) ||
    !checksum(p.candidate_checksum) ||
    !object(p.dataset) ||
    !fields(p.dataset, ["dataset_id", "version", "checksum"]) ||
    !id(p.dataset.dataset_id) ||
    typeof p.dataset.version !== "number" ||
    !Number.isSafeInteger(p.dataset.version) ||
    p.dataset.version < 1 ||
    !checksum(p.dataset.checksum) ||
    typeof p.case_id !== "string" ||
    !/^(source_cite|file_verify|delivery_review)-[NS]\d{2}$/.test(p.case_id) ||
    typeof p.budget_round_key !== "string" ||
    !/^[a-z][a-z0-9_.-]{0,63}$/.test(p.budget_round_key) ||
    typeof p.reason !== "string" ||
    !p.reason.trim() ||
    p.reason.length > 512 ||
    p.reason !== p.reason.trim() ||
    p.reason.includes("\0") ||
    !fields(e, [
      "employee",
      "organization",
      "workspace",
      "executionPrincipal",
      "evaluationContext",
    ]) ||
    ![e.employee, e.workspace, e.executionPrincipal, e.evaluationContext].every(id) ||
    (e.organization !== null && !id(e.organization))
  )
    return false;
  if (p.human_approval != null) {
    const h = p.human_approval;
    if (
      !object(h) ||
      !fields(h, ["approver_principal_id"], ["escalation_principal_id"]) ||
      !id(h.approver_principal_id) ||
      [s.actor, e.executionPrincipal].includes(h.approver_principal_id) ||
      (h.escalation_principal_id != null &&
        (!id(h.escalation_principal_id) ||
          [s.actor, e.executionPrincipal, h.approver_principal_id].includes(
            h.escalation_principal_id,
          )))
    )
      return false;
  }
  return (
    (v.taskId === undefined || (id(v.taskId) && a.mayHaveCommitted)) &&
    !(v.archived && a.mayHaveCommitted && !v.taskId)
  );
}
export function readSandboxRecovery(scope: SandboxScope): SandboxRecovery | null {
  const key = sandboxRecoveryKey(scope);
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return null;
    if (raw.length > 16384 || new TextEncoder().encode(raw).length > 16384) throw new Error();
    const value: unknown = JSON.parse(raw);
    if (JSON.stringify(value) !== raw || !valid(value, scope)) throw new Error();
    return value;
  } catch {
    throw new SandboxTaskError("本机单次测试恢复信息无法读取，请先核对原任务", true);
  }
}
export function retainSandboxOriginal(
  saved: SandboxRecovery | null,
  memory: SandboxRecovery | null,
): SandboxRecovery | null {
  if (!saved) return memory && !memory.archived ? memory : null;
  if (
    !saved.archived &&
    !saved.taskId &&
    memory?.taskId &&
    saved.attempt.key === memory.attempt.key &&
    JSON.stringify(saved.attempt.payload) === JSON.stringify(memory.attempt.payload) &&
    JSON.stringify(saved.attempt.expected) === JSON.stringify(memory.attempt.expected)
  )
    return {
      ...saved,
      taskId: memory.taskId,
      attempt: { ...saved.attempt, mayHaveCommitted: true },
    };
  return saved;
}
type Journal = { read: () => SandboxRecovery | null; write: (v: SandboxRecovery) => void };
async function locked<T>(
  scope: SandboxScope,
  action: (journal: Journal) => Promise<T>,
): Promise<T> {
  const key = sandboxRecoveryKey(scope);
  if (!navigator.locks?.request)
    throw new SandboxTaskError("当前浏览器不支持单次测试请求协调，请升级浏览器", false);
  return navigator.locks.request(key, { mode: "exclusive", ifAvailable: true }, async (lock) => {
    if (!lock)
      throw new SandboxTaskError("另一页面正在处理此候选的单次测试，请稍后恢复原请求", true);
    const journal: Journal = {
      read: () => readSandboxRecovery(scope),
      write: (record) => {
        if (!valid(record, scope)) throw new SandboxTaskError("单次测试恢复信息不一致", true);
        const previous = readSandboxRecovery(scope);
        if (previous && !previous.archived && previous.attempt.key !== record.attempt.key)
          throw new SandboxTaskError("已有待核对的单次测试，请先恢复原请求", true);
        if (
          previous?.attempt.key === record.attempt.key &&
          (JSON.stringify(previous.attempt.payload) !== JSON.stringify(record.attempt.payload) ||
            JSON.stringify(previous.attempt.expected) !== JSON.stringify(record.attempt.expected) ||
            (previous.taskId !== undefined && previous.taskId !== record.taskId) ||
            (previous.archived && !record.archived))
        )
          throw new SandboxTaskError("原单次测试的请求或回执不能被替换", true);
        try {
          const raw = JSON.stringify(record);
          localStorage.setItem(key, raw);
          if (localStorage.getItem(key) !== raw) throw new Error();
        } catch {
          throw new SandboxTaskError("浏览器未能保存单次测试恢复信息", true);
        }
        window.dispatchEvent(new CustomEvent(CHANGED, { detail: key }));
      },
    };
    return action(journal);
  });
}
function current(attempt: SandboxAttempt, principal: CurrentPrincipal, candidate: Candidate) {
  const h = attempt.payload.human_approval;
  const excluded = [
    principal.principal_id,
    candidate.evaluation_principal_id,
    candidate.snapshot.employee.principal_id,
  ];
  if (
    attempt.actor !== principal.principal_id ||
    attempt.tenant !== principal.selected_tenant_id ||
    candidate.snapshot.scope.tenant_id !== attempt.tenant ||
    attempt.release !== candidate.release_id ||
    attempt.payload.candidate_checksum !== candidate.checksum ||
    attempt.expected.employee !== candidate.snapshot.employee_id ||
    attempt.expected.organization !== (candidate.snapshot.scope.organization_id ?? null) ||
    attempt.expected.workspace !== candidate.evaluation_workspace_id ||
    attempt.expected.executionPrincipal !== candidate.evaluation_principal_id ||
    attempt.expected.evaluationContext !== candidate.evaluation_context_id ||
    (h &&
      (excluded.includes(h.approver_principal_id) ||
        (h.escalation_principal_id != null && excluded.includes(h.escalation_principal_id))))
  )
    throw new SandboxTaskError("当前身份或候选与原单次测试不一致，请查询原任务", true);
}
export async function recoverSandboxTask(options: {
  principal: CurrentPrincipal;
  candidate: Candidate;
  fallback: SandboxRecovery | null;
  create: () => SandboxAttempt;
  onRecord: (v: SandboxRecovery) => void;
}) {
  const { principal, candidate, fallback, create, onRecord } = options;
  return locked(sandboxScope(principal, candidate), async (journal) => {
    const saved = journal.read();
    const original = retainSandboxOriginal(saved, fallback);
    const record: SandboxRecovery =
      original && !original.archived
        ? original
        : {
            profile: PROFILE,
            attempt: create(),
            archived: false,
          };
    current(record.attempt, principal, candidate);
    if (record.taskId) {
      onRecord(record);
      return readSandboxTask(record.attempt, record.taskId);
    }
    const attempt = structuredClone(record.attempt);
    // Persist uncertainty before the first possible send. A page crash cannot turn it into a new request.
    journal.write({ ...record, attempt: { ...attempt, mayHaveCommitted: true } });
    onRecord({ ...record, attempt: { ...attempt, mayHaveCommitted: true } });
    let taskId: string | undefined;
    try {
      return await submitSandboxTask(attempt, principal, (value) => {
        taskId = value;
        const accepted = { ...record, attempt: { ...attempt }, taskId };
        journal.write(accepted);
        onRecord(accepted);
      });
    } catch (error) {
      const next = { ...record, attempt: { ...attempt }, ...(taskId ? { taskId } : {}) };
      // Keep a usable in-memory original even when persisting a response fails.
      onRecord(next);
      journal.write(next);
      throw error;
    }
  });
}
export async function archiveSandboxTask(
  principal: CurrentPrincipal,
  candidate: Candidate,
  key: string,
  onRecord: (v: SandboxRecovery) => void,
) {
  return locked(sandboxScope(principal, candidate), async (journal) => {
    const record = journal.read();
    if (!record || record.archived || record.attempt.key !== key)
      throw new SandboxTaskError("原单次测试已变化，请重新读取", true);
    current(record.attempt, principal, candidate);
    if (record.taskId) await readSandboxTask(record.attempt, record.taskId);
    else if (record.attempt.mayHaveCommitted)
      throw new SandboxTaskError("原结果尚未确认，请先恢复原请求", true);
    const archived = { ...record, archived: true };
    journal.write(archived);
    onRecord(archived);
  });
}
export function watchSandboxRecovery(scope: SandboxScope, refresh: () => void) {
  const key = sandboxRecoveryKey(scope);
  const storage = (e: StorageEvent) => {
    if (e.key === key || e.key === null) refresh();
  };
  const local = (e: Event) => {
    if (e instanceof CustomEvent && e.detail === key) refresh();
  };
  window.addEventListener("storage", storage);
  window.addEventListener(CHANGED, local);
  return () => {
    window.removeEventListener("storage", storage);
    window.removeEventListener(CHANGED, local);
  };
}

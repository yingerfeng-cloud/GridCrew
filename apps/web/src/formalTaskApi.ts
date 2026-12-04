import type { components, CurrentPrincipal, TaskView } from "@gridcrew/contracts";
import { request, requestWithHeaders } from "./api";

type S = components["schemas"];
export type FormalTaskRequest = S["CreateFormalTaskRequest"];
export type FormalTarget = S["FormalTaskTarget"];
export type FormalTargetList = S["FormalTaskTargetList"];
export type InputReference = FormalTaskRequest["goal_input"];
export type FormalAttempt = {
  actorId: string;
  tenantId: string;
  key: string;
  payload: FormalTaskRequest;
};
export const realId = (value: string) =>
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) &&
  value !== "00000000-0000-0000-0000-000000000000";
const revision = (value: number) => Number.isSafeInteger(value) && value >= 1;
export const targetKey = (t: FormalTarget) =>
  `${t.employee_id}:${t.employee_release_id}:${t.activation_revision}`;

async function loadTargets(
  principal: CurrentPrincipal,
  workspace: S["WorkspaceView"],
  cursor?: string,
  signal: AbortSignal | undefined = undefined,
  kind: "task" | "schedule" = "task",
): Promise<FormalTargetList> {
  if (!principal.selected_tenant_id || workspace.tenant_id !== principal.selected_tenant_id)
    throw new Error("请选择当前租户的业务空间");
  const query = new URLSearchParams({ limit: "25" });
  if (cursor) query.set("cursor", cursor);
  const value = await request<FormalTargetList>(
    `/api/v1/workspaces/${encodeURIComponent(workspace.id)}/formal-${kind}-targets?${query}`,
    { signal, cache: "no-store" },
  );
  if (
    value.schema_version !== 1 ||
    value.scope.tenant_id !== principal.selected_tenant_id ||
    value.scope.organization_id !== workspace.organization_id ||
    value.scope.workspace_id !== workspace.id ||
    !Array.isArray(value.items) ||
    value.items.length > 25 ||
    new Set(value.items.map((i) => i.employee_id)).size !== value.items.length ||
    (value.next_cursor != null && (!realId(value.next_cursor) || value.next_cursor === cursor)) ||
    value.items.some(
      (i) =>
        !realId(i.employee_id) ||
        !realId(i.employee_release_id) ||
        !revision(i.employee_version) ||
        !revision(i.activation_revision) ||
        !revision(i.release_version) ||
        !/^[0-9a-f]{64}$/.test(i.release_checksum) ||
        !i.employee_name ||
        !i.employee_key,
    )
  )
    throw new Error("当前空间的员工版本响应不一致，请重新读取");
  return value;
}

export function loadFormalTargets(
  principal: CurrentPrincipal,
  workspace: S["WorkspaceView"],
  cursor?: string,
  signal?: AbortSignal,
): Promise<FormalTargetList> {
  return loadTargets(principal, workspace, cursor, signal, "task");
}

export function loadFormalScheduleTargets(
  principal: CurrentPrincipal,
  workspace: S["WorkspaceView"],
  cursor?: string,
  signal?: AbortSignal,
): Promise<FormalTargetList> {
  return loadTargets(principal, workspace, cursor, signal, "schedule");
}

async function pages<T>(path: string, signal?: AbortSignal, workspaceId?: string): Promise<T[]> {
  const values: T[] = [];
  const seen = new Set<string>();
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ limit: "100" });
    if (workspaceId) query.set("workspace_id", workspaceId);
    if (cursor) query.set("cursor", cursor);
    const result = await request<{ items: T[]; next_cursor?: string | null }>(`${path}?${query}`, {
      signal,
      cache: "no-store",
    });
    if (!Array.isArray(result.items) || result.items.length > 100)
      throw new Error("资源分页响应无效");
    values.push(...result.items);
    cursor = result.next_cursor ?? null;
    if (cursor && seen.has(cursor)) throw new Error("资源分页游标重复，请重新读取");
    if (cursor) seen.add(cursor);
  } while (cursor);
  return values;
}

export async function loadFormalWorkspaces(principal: CurrentPrincipal, signal?: AbortSignal) {
  const listed = await pages<S["WorkspaceView"]>("/api/v1/workspaces", signal);
  if (listed.some((w) => !realId(w.id) || w.tenant_id !== principal.selected_tenant_id))
    throw new Error("资源不属于当前租户，请重新读取");
  return listed.filter((w) => w.status === "active");
}

export async function loadFormalArtifacts(
  principal: CurrentPrincipal,
  workspace: S["WorkspaceView"],
  signal?: AbortSignal,
) {
  if (workspace.status !== "active" || workspace.tenant_id !== principal.selected_tenant_id)
    throw new Error("请选择当前租户的业务空间");
  const artifacts = await pages<S["ArtifactView"]>("/api/v1/artifacts", signal, workspace.id);
  if (
    artifacts.some(
      (a) =>
        a.tenant_id !== workspace.tenant_id ||
        a.organization_id !== workspace.organization_id ||
        a.workspace_id !== workspace.id,
    )
  )
    throw new Error("成果不属于当前业务空间，请重新读取");
  return artifacts.filter((a) => a.status === "active");
}

function checkTask(task: TaskView, attempt: FormalAttempt): void {
  const p = attempt.payload;
  type BoundInput = Pick<
    FormalTaskRequest,
    "employee_id" | "goal_input" | "approver_principal_id" | "escalation_principal_id"
  > & {
    schema_version: number;
    purpose: string;
    execution_principal_id: string;
    evaluation_context_id?: string | null;
    sources: InputReference[];
    require_approval: boolean;
  };
  const m = task.input_manifest as unknown as BoundInput;
  const same = (a: InputReference, b: InputReference) =>
    a?.artifact_id === b?.artifact_id &&
    a?.artifact_version === b?.artifact_version &&
    a?.checksum === b?.checksum;
  if (
    !realId(task.id) ||
    task.tenant_id !== attempt.tenantId ||
    task.requester_principal_id !== attempt.actorId ||
    task.workspace_id !== p.workspace_id ||
    task.employee_release_id !== p.employee_release_id ||
    task.business_key !== p.business_key ||
    task.goal !== p.goal ||
    task.risk_level !== p.risk_level ||
    m.schema_version !== 2 ||
    m.purpose !== "formal" ||
    m.employee_id !== p.employee_id ||
    m.evaluation_context_id != null ||
    !realId(m.execution_principal_id) ||
    !same(m.goal_input, p.goal_input) ||
    m.sources.length !== (p.sources?.length ?? 0) ||
    m.sources.some((r, i) => !same(r, p.sources[i]!)) ||
    m.require_approval !== (p.require_approval ?? false) ||
    (m.approver_principal_id ?? null) !== (p.approver_principal_id ?? null) ||
    (m.escalation_principal_id ?? null) !== (p.escalation_principal_id ?? null)
  )
    throw new Error("任务回执与原提交不一致，请保留原请求重试");
}

export async function submitFormalTask(
  attempt: FormalAttempt,
  principal: CurrentPrincipal,
): Promise<TaskView> {
  if (
    attempt.actorId !== principal.principal_id ||
    attempt.tenantId !== principal.selected_tenant_id
  )
    throw new Error("当前身份或租户已变化，无法发送原任务请求");
  const { data, headers } = await requestWithHeaders<TaskView>("/api/v1/tasks", {
    method: "POST",
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": attempt.key,
      "X-CSRF-Token": principal.csrf_token,
    },
    body: JSON.stringify(attempt.payload),
  });
  try {
    checkTask(data, attempt);
    if (headers.get("Location") !== `/api/v1/tasks/${data.id}`)
      throw new Error("任务读取位置与回执不一致，请保留原请求重试");
    const actual = await request<TaskView>(`/api/v1/tasks/${data.id}`, { cache: "no-store" });
    checkTask(actual, attempt);
    if (actual.id !== data.id) throw new Error("任务回读与原回执不一致");
    return actual;
  } catch (error) {
    // A successful POST can already have committed even when its GET is denied.
    throw new Error(error instanceof Error ? error.message : "任务回读尚未确认");
  }
}

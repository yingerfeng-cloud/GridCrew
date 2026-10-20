import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { request } from "./api";
import type { CandidateHistoryView, Employee } from "./assemblyApi";

type S = components["schemas"];
export type ActivationInventory = S["EmployeeWorkspaceActivations"];
export type ActivationReceipt = S["EmployeeActivationReceipt"];
export type ActivationState = S["EmployeeWorkspaceActivationView"];
export type GovernanceAction = ActivationReceipt["action"];
export type GovernanceContext = {
  employee: Employee;
  inventory: ActivationInventory;
  workspaces: S["WorkspaceView"][];
};
type Change = S["ChangeEmployeeWorkspaceActivations"];
type GovernanceBody = Change | S["DisableEmployeeRequest"] | S["RevokeEmployeeReleaseRequest"];
export type GovernanceCommand = {
  action: GovernanceAction;
  actorId: string;
  context: GovernanceContext;
  path: string;
  body: GovernanceBody;
  releaseId: string | null;
  key: string;
};
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const sha = /^[0-9a-f]{64}$/;
const realId = (value: string) =>
  uuid.test(value) && value !== "00000000-0000-0000-0000-000000000000";
const revision = (value: number) => Number.isSafeInteger(value) && value >= 1;
const instant = (value: string) =>
  typeof value === "string" &&
  /(?:Z|[+-]\d{2}:\d{2})$/.test(value) &&
  Number.isFinite(Date.parse(value));
const sameState = (a: ActivationState, b: ActivationState) =>
  (
    [
      "tenant_id",
      "employee_id",
      "organization_id",
      "workspace_id",
      "release_id",
      "revision",
      "enabled",
      "updated_by",
      "updated_at",
    ] as const
  ).every((key) => a[key] === b[key]);

function checkState(value: ActivationState, employee: Employee): void {
  if (
    !value ||
    value.tenant_id !== employee.tenant_id ||
    value.employee_id !== employee.id ||
    value.organization_id !== employee.organization_id ||
    !realId(value.workspace_id) ||
    !realId(value.release_id) ||
    !revision(value.revision) ||
    typeof value.enabled !== "boolean" ||
    !realId(value.updated_by) ||
    !instant(value.updated_at)
  )
    throw new Error("空间版本状态与当前员工或范围不一致");
}

function checkInventory(value: ActivationInventory, employee: Employee): ActivationInventory {
  if (
    !value ||
    value.schema_version !== 1 ||
    value.tenant_id !== employee.tenant_id ||
    value.employee_id !== employee.id ||
    value.employee_version !== employee.version ||
    value.employee_status !== employee.status ||
    value.default_release_id !== employee.active_release_id ||
    !Array.isArray(value.items) ||
    value.items.length > 100 ||
    value.total !== value.items.length ||
    new Set(value.items.map((s) => s.workspace_id)).size !== value.items.length ||
    (value.default_release_id !== null && !realId(value.default_release_id))
  )
    throw new Error("员工和空间配置在读取期间变化，请重新读取");
  value.items.forEach((s) => checkState(s, employee));
  return value;
}

export async function loadEmployeeGovernance(
  employeeId: string,
  organizationId: string,
  principal: CurrentPrincipal,
  signal?: AbortSignal,
): Promise<GovernanceContext> {
  if (!realId(employeeId) || !realId(organizationId) || !principal.selected_tenant_id)
    throw new Error("缺少当前员工或租户范围");
  const [employee, inventory, workspaces] = await Promise.all([
    request<Employee>(`/api/v1/digital-employees/${encodeURIComponent(employeeId)}`, {
      signal,
      cache: "no-store",
    }),
    request<ActivationInventory>(
      `/api/v1/digital-employees/${encodeURIComponent(employeeId)}/workspace-activations`,
      { signal, cache: "no-store" },
    ),
    request<S["WorkspaceList"]>("/api/v1/workspaces?limit=100", { signal, cache: "no-store" }),
  ]);
  if (
    employee.id !== employeeId ||
    employee.tenant_id !== principal.selected_tenant_id ||
    employee.organization_id !== organizationId ||
    !realId(employee.principal_id) ||
    !realId(employee.owner_principal_id) ||
    !revision(employee.version) ||
    !["active", "disabled"].includes(employee.status)
  )
    throw new Error("员工来源与当前身份或候选范围不一致");
  if (
    !Array.isArray(workspaces.items) ||
    workspaces.items.some((w) => w.tenant_id !== principal.selected_tenant_id || !realId(w.id))
  )
    throw new Error("业务空间来源与当前租户不一致");
  return {
    employee,
    inventory: checkInventory(inventory, employee),
    workspaces: workspaces.items.filter(
      (w) => w.organization_id === organizationId && w.status === "active",
    ),
  };
}

export function employeeGovernanceCommand(
  context: GovernanceContext,
  selected: CandidateHistoryView | undefined,
  action: GovernanceAction,
  spaces: string[],
  makeDefault: boolean,
  reason: string,
  principal: CurrentPrincipal,
  key: string,
  stopEmployee = true,
): GovernanceCommand {
  const employee = context.employee;
  checkInventory(context.inventory, employee);
  if (
    principal.selected_tenant_id !== employee.tenant_id ||
    !reason.trim() ||
    reason.trim().length > 512 ||
    !key.trim() ||
    key.length > 128
  )
    throw new Error("请核对当前租户并填写操作理由");
  let body: GovernanceBody = { reason: reason.trim(), stop_employee: true, targets: [] };
  if (action === "disable") {
    const states = new Map(context.inventory.items.map((s) => [s.workspace_id, s]));
    if (
      !stopEmployee &&
      (!spaces.length ||
        new Set(spaces).size !== spaces.length ||
        spaces.some((s) => !states.has(s)))
    )
      throw new Error("请选择已有版本映射的明确空间");
    body = {
      reason: reason.trim(),
      stop_employee: stopEmployee,
      targets: stopEmployee
        ? []
        : spaces.map((s) => {
            const state = states.get(s);
            if (!state) throw new Error("所选空间缺少当前映射");
            return {
              workspace_id: s,
              expected_revision: state.revision,
              expected_release_id: state.release_id,
            };
          }),
    };
  }
  let releaseId: string | null = null;
  const suffixes = {
    activate: "workspace-activations",
    rollout: "rollouts",
    rollback: "rollbacks",
    disable: "disable-requests",
  };
  let path = `/api/v1/digital-employees/${encodeURIComponent(employee.id)}/${suffixes[action as keyof typeof suffixes]}`;
  if (action !== "disable") {
    const c = selected?.receipt;
    if (
      !selected ||
      !c ||
      !realId(c.release_id) ||
      c.snapshot.employee_id !== employee.id ||
      c.snapshot.scope.tenant_id !== employee.tenant_id ||
      c.snapshot.scope.organization_id !== employee.organization_id ||
      !sha.test(c.checksum) ||
      !sha.test(c.snapshot.dependency_checksum)
    )
      throw new Error("请先读取同一员工的冻结候选版本");
    releaseId = c.release_id;
    if (action === "revoke") {
      body = { candidate_checksum: c.checksum, reason: reason.trim() };
      path = `/api/v1/employee-releases/${encodeURIComponent(c.release_id)}/revocations`;
    } else {
      if (
        employee.status !== "active" ||
        selected.status !== "executable" ||
        !selected.publication_id ||
        spaces.length < 1 ||
        spaces.length > 100 ||
        new Set(spaces).size !== spaces.length ||
        spaces.some((w) => !context.workspaces.some((s) => s.id === w))
      )
        throw new Error("请选择已发布版本和明确的业务空间");
      const states = new Map(context.inventory.items.map((s) => [s.workspace_id, s]));
      body = {
        release_id: c.release_id,
        candidate_checksum: c.checksum,
        dependency_checksum: c.snapshot.dependency_checksum,
        targets: spaces.map((w) => ({
          workspace_id: w,
          expected_revision: states.get(w)?.revision ?? 0,
          expected_release_id: states.get(w)?.release_id ?? null,
        })),
        make_default: makeDefault,
        reason: reason.trim(),
      };
    }
  }
  return structuredClone({
    action,
    actorId: principal.principal_id,
    context,
    body,
    path,
    releaseId,
    key,
  });
}

function checkReceipt(value: ActivationReceipt, command: GovernanceCommand): ActivationReceipt {
  const { employee, inventory } = command.context;
  if (
    !value ||
    value.schema_version !== 1 ||
    value.tenant_id !== employee.tenant_id ||
    value.employee_id !== employee.id ||
    value.actor_id !== command.actorId ||
    value.action !== command.action ||
    !realId(value.operation_id) ||
    !sha.test(value.request_checksum) ||
    value.previous_employee_version !== inventory.employee_version ||
    value.employee_version !== inventory.employee_version + 1 ||
    value.previous_default_release_id !== inventory.default_release_id ||
    value.release_id !== command.releaseId ||
    !instant(value.completed_at) ||
    !Array.isArray(value.transitions) ||
    !Array.isArray(value.joined_workspaces) ||
    new Set(value.joined_workspaces).size !== value.joined_workspaces.length
  )
    throw new Error("操作回执与原员工、操作者或修订不一致");
  const positive = ["activate", "rollout", "rollback"].includes(command.action);
  const stopEmployee =
    command.action === "disable" &&
    "stop_employee" in command.body &&
    command.body.stop_employee === true;
  const expectedDefault =
    positive && "make_default" in command.body && command.body.make_default
      ? command.releaseId
      : inventory.default_release_id;
  if (
    value.default_release_id !== expectedDefault ||
    value.stop_employee !== stopEmployee ||
    value.employee_status !== (stopEmployee ? "disabled" : employee.status)
  )
    throw new Error("操作回执的默认版本或员工状态不一致");
  if (command.action === "revoke") {
    if (
      !value.revocation_id ||
      !realId(value.revocation_id) ||
      value.transitions.length ||
      value.joined_workspaces.length
    )
      throw new Error("撤销回执缺少实际撤销事实");
    return value;
  }
  const expectedSpaces = stopEmployee
    ? inventory.items.map((s) => s.workspace_id)
    : "targets" in command.body
      ? (command.body.targets ?? []).map((t) => t.workspace_id)
      : [];
  const before = new Map(inventory.items.map((s) => [s.workspace_id, s]));
  if (
    value.revocation_id !== null ||
    value.transitions.length !== expectedSpaces.length ||
    new Set(value.transitions.map((t) => t.after.workspace_id)).size !== expectedSpaces.length ||
    value.transitions.some((t) => !expectedSpaces.includes(t.after.workspace_id)) ||
    value.joined_workspaces.some((w) => !realId(w) || !expectedSpaces.includes(w)) ||
    (!positive && value.joined_workspaces.length)
  )
    throw new Error("操作回执与明确选择的空间集合不一致");
  for (const t of value.transitions) {
    checkState(t.after, employee);
    const old = before.get(t.after.workspace_id);
    if (
      (old && (!t.before || !sameState(old, t.before))) ||
      (!old && t.before !== null) ||
      t.after.revision !== (old?.revision ?? 0) + 1 ||
      t.after.updated_by !== command.actorId ||
      Date.parse(t.after.updated_at) !== Date.parse(value.completed_at) ||
      t.after.enabled !== positive ||
      t.after.release_id !== (positive ? command.releaseId : old?.release_id)
    )
      throw new Error("空间切换回执未承接原版本或修订");
  }
  return value;
}

export async function submitEmployeeGovernance(
  command: GovernanceCommand,
  principal: CurrentPrincipal,
  signal?: AbortSignal,
): Promise<ActivationReceipt> {
  if (
    command.actorId !== principal.principal_id ||
    command.context.employee.tenant_id !== principal.selected_tenant_id
  )
    throw new Error("原操作不能借用另一操作者或租户继续提交");
  const value = await request<ActivationReceipt>(command.path, {
    method: "POST",
    cache: "no-store",
    signal,
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": principal.csrf_token,
      "Idempotency-Key": command.key,
      "If-Match": `"${command.context.inventory.employee_version}"`,
    },
    body: JSON.stringify(command.body),
  });
  return checkReceipt(value, command);
}

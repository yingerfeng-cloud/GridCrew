import type {
  components,
  CreateFormalScheduleRequest,
  CurrentPrincipal,
  ReviseFormalScheduleRequest,
  ScheduleControlReceiptView,
  ScheduleView,
} from "@gridcrew/contracts";
import { request, requestWithHeaders } from "./api";
import { realId, type FormalTaskRequest } from "./formalTaskApi";

type S = components["schemas"];
export type FormalScheduleAttempt = {
  actorId: string;
  tenantId: string;
  key: string;
} & (
  | { operation: "create"; payload: CreateFormalScheduleRequest }
  | { operation: "revise"; base: ScheduleView; payload: ReviseFormalScheduleRequest }
);
export type AcceptedSchedule = { receipt: ScheduleControlReceiptView; binding: ScheduleView };

export async function loadScheduleServices(principal: CurrentPrincipal, signal?: AbortSignal) {
  const services: S["ServiceIdentityView"][] = [];
  const seen = new Set<string>();
  let cursor: string | undefined;
  do {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const page = await request<S["ServiceIdentityList"]>(`/api/v1/service-identities?${query}`, {
      signal,
      cache: "no-store",
    });
    if (
      !Array.isArray(page.items) ||
      page.items.length > 100 ||
      page.items.some(
        (s) =>
          s.tenant_id !== principal.selected_tenant_id || !realId(s.id) || !realId(s.principal_id),
      )
    )
      throw new Error("服务身份不属于当前租户或分页无效");
    services.push(...page.items);
    cursor = page.next_cursor ?? undefined;
    if (cursor && (!realId(cursor) || seen.has(cursor))) throw new Error("服务身份分页游标无效");
    if (cursor) seen.add(cursor);
  } while (cursor);
  if (new Set(services.map((s) => s.principal_id)).size !== services.length)
    throw new Error("服务身份重复，请重新读取");
  return services.filter((s) => s.status === "active");
}

function currentActor(attempt: FormalScheduleAttempt, principal: CurrentPrincipal) {
  if (
    attempt.actorId !== principal.principal_id ||
    attempt.tenantId !== principal.selected_tenant_id
  )
    throw new Error("身份或租户已变化，不能发送原计划请求");
}

const receiptStatuses = new Set([
  "pending",
  "leased",
  "acknowledged",
  "rejected",
  "outcome_unknown",
  "quarantined",
]);
function checkReceipt(receipt: ScheduleControlReceiptView, attempt: FormalScheduleAttempt) {
  if (
    !realId(receipt.schedule_id) ||
    !realId(receipt.command_id) ||
    !realId(receipt.temporal_request_id) ||
    receipt.operation !== attempt.operation ||
    !receiptStatuses.has(receipt.status) ||
    receipt.requested_version !==
      (attempt.operation === "create" ? 1 : attempt.payload.expected_version) ||
    (attempt.operation === "revise" && receipt.schedule_id !== attempt.base.id)
  )
    throw new Error("计划控制回执与原请求不一致，请保留原内容重试");
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object")
    return `{${Object.entries(value)
      .filter(([, v]) => v !== undefined)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`)
      .join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
const taskBody = (task: FormalTaskRequest) => ({
  ...task,
  sources: task.sources ?? [],
  require_approval: task.require_approval ?? false,
  approver_principal_id: task.approver_principal_id ?? null,
  escalation_principal_id: task.escalation_principal_id ?? null,
});
const specBody = (spec: CreateFormalScheduleRequest["spec"]) => ({
  ...spec,
  start_at: spec.start_at ?? null,
  end_at: spec.end_at ?? null,
});

export function checkFormalScheduleBinding(
  binding: ScheduleView,
  attempt: FormalScheduleAttempt,
  id: string,
) {
  const task = attempt.payload.task;
  const service =
    attempt.operation === "create"
      ? attempt.payload.service_principal_id
      : attempt.base.service_principal_id;
  const template = binding.current_revision?.task_template;
  if (
    binding.id !== id ||
    binding.tenant_id !== attempt.tenantId ||
    binding.workspace_id !== task.workspace_id ||
    binding.business_key !== task.business_key ||
    binding.service_principal_id !== service ||
    !template ||
    !("task" in template) ||
    template.schema_version !== 2 ||
    template.task.employee_id !== task.employee_id ||
    !Number.isSafeInteger(binding.version) ||
    binding.version < 1 ||
    !Number.isSafeInteger(binding.current_revision.revision) ||
    binding.current_revision.revision < 1 ||
    !["paused", "enabled", "deleted"].includes(binding.status)
  )
    throw new Error("计划回读的身份或业务范围与原请求不一致");
  // A later explicit revision is a different configuration, not a rewrite of this request.
  // The original command receipt remains the authority for this original intent.
  if (
    attempt.operation === "create" &&
    binding.current_revision.revision === 1 &&
    (binding.current_revision.created_by !== attempt.actorId ||
      canonical(taskBody(template.task)) !== canonical(taskBody(task)) ||
      canonical(specBody(binding.current_revision.spec)) !==
        canonical(specBody(attempt.payload.spec)))
  )
    throw new Error("计划首修订与原提交不一致");
}

export async function readAcceptedSchedule(
  attempt: FormalScheduleAttempt,
  principal: CurrentPrincipal,
  original: ScheduleControlReceiptView,
): Promise<AcceptedSchedule> {
  currentActor(attempt, principal);
  checkReceipt(original, attempt);
  const [receipt, binding] = await Promise.all([
    request<ScheduleControlReceiptView>(
      `/api/v1/schedules/${original.schedule_id}/control-receipts/${original.command_id}`,
      { cache: "no-store" },
    ),
    request<ScheduleView>(`/api/v1/schedules/${original.schedule_id}`, { cache: "no-store" }),
  ]);
  checkReceipt(receipt, attempt);
  if (
    receipt.command_id !== original.command_id ||
    receipt.schedule_id !== original.schedule_id ||
    receipt.temporal_request_id !== original.temporal_request_id
  )
    throw new Error("回读不是原计划控制回执");
  checkFormalScheduleBinding(binding, attempt, original.schedule_id);
  return { receipt, binding };
}

export async function submitFormalSchedule(
  attempt: FormalScheduleAttempt,
  principal: CurrentPrincipal,
): Promise<AcceptedSchedule> {
  currentActor(attempt, principal);
  const path =
    attempt.operation === "create"
      ? "/api/v1/schedules"
      : `/api/v1/schedules/${attempt.base.id}/revisions`;
  const { data, headers } = await requestWithHeaders<ScheduleControlReceiptView>(path, {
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
    checkReceipt(data, attempt);
    if (
      attempt.operation === "create" &&
      headers.get("Location") !== `/api/v1/schedules/${data.schedule_id}`
    )
      throw new Error("计划读取位置与原回执不一致");
    return await readAcceptedSchedule(attempt, principal, data);
  } catch (error) {
    // After a successful POST, any read/shape failure is unknown, even a read 403.
    throw new Error(error instanceof Error ? error.message : "原计划请求尚未回读确认");
  }
}

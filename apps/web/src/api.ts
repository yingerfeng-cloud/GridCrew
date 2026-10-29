import type {
  ArtifactList,
  ArtifactUploadView,
  ArtifactVersionList,
  ArtifactView,
  ApprovalList,
  TaskAgentApprovalReview,
  CommandReceiptView,
  CreateTaskRequest,
  CurrentAuthorizationScope,
  CurrentPrincipal,
  CreateScheduleRequest,
  CreateScheduleRevisionRequest,
  EmployeeReleaseList,
  ErrorEnvelope,
  EvidenceList,
  EvidenceView,
  HealthResponse,
  InputRequestList,
  LogoutResult,
  OrganizationList,
  ObservabilitySnapshot,
  PrincipalList,
  ScheduleBackfillRequest,
  ScheduleControlReceiptView,
  ScheduleList,
  ScheduleOccurrenceList,
  ScheduleSyncView,
  ScheduleView,
  SelectTenantRequest,
  SmokeRequest,
  SmokeWorkflowResult,
  SystemInfo,
  TaskList,
  TaskTimelineList,
  TaskView,
  ServiceIdentityList,
  WorkflowExecutionView,
  WorkspaceList,
} from "@gridcrew/contracts";

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000").replace(
  /\/$/,
  "",
);

export class GridCrewApiError extends Error {
  constructor(
    message: string,
    readonly code: string,
    readonly correlationId?: string,
    readonly httpStatus?: number,
  ) {
    super(message);
    this.name = "GridCrewApiError";
  }
}

async function apiResponse(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    credentials: "include",
    headers: {
      Accept: "application/json",
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const fallback = `请求失败（HTTP ${response.status}）`;
    try {
      const envelope = (await response.json()) as ErrorEnvelope;
      throw new GridCrewApiError(
        envelope.error.message || fallback,
        envelope.error.code || "GC-WEB-HTTP",
        envelope.error.correlation_id,
        response.status,
      );
    } catch (error) {
      if (error instanceof GridCrewApiError) {
        throw error;
      }
      throw new GridCrewApiError(fallback, "GC-WEB-HTTP", undefined, response.status);
    }
  }
  return response;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiResponse(path, init);
  return (await response.json()) as T;
}

export async function requestWithHeaders<T>(
  path: string,
  init?: RequestInit,
): Promise<{ data: T; headers: Headers }> {
  const response = await apiResponse(path, init);
  return { data: (await response.json()) as T, headers: response.headers };
}

function idempotencyKey(): string {
  return crypto.randomUUID();
}

export function loginUrl(): string {
  return `${API_BASE_URL}/auth/login`;
}

export function getCurrentPrincipal(): Promise<CurrentPrincipal> {
  return request<CurrentPrincipal>("/api/v1/me");
}

export function getCurrentAuthorizationScope(): Promise<CurrentAuthorizationScope> {
  return request<CurrentAuthorizationScope>("/api/v1/me/authorization-scope");
}

export function listOrganizations(): Promise<OrganizationList> {
  return request<OrganizationList>("/api/v1/organizations?limit=100");
}

export function listWorkspaces(): Promise<WorkspaceList> {
  return request<WorkspaceList>("/api/v1/workspaces?limit=100");
}

export function listArtifacts(): Promise<ArtifactList> {
  return request<ArtifactList>("/api/v1/artifacts?limit=100");
}

export function listEvidence(): Promise<EvidenceList> {
  return request<EvidenceList>("/api/v1/evidence?limit=100");
}

export function listTasks(): Promise<TaskList> {
  return listTaskPage();
}

export function listTaskPage(cursor?: string): Promise<TaskList> {
  const query = new URLSearchParams({ limit: "100" });
  if (cursor) query.set("cursor", cursor);
  return request<TaskList>(`/api/v1/tasks?${query.toString()}`);
}

export function createTask(
  payload: CreateTaskRequest,
  csrfToken: string,
  key: string,
): Promise<TaskView> {
  return request<TaskView>("/api/v1/tasks", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-CSRF-Token": csrfToken,
    },
    body: JSON.stringify(payload),
  });
}

export function getTask(taskId: string): Promise<TaskView> {
  return request<TaskView>(`/api/v1/tasks/${taskId}`);
}

export function getTaskTimeline(taskId: string, cursor?: string): Promise<TaskTimelineList> {
  const query = new URLSearchParams({ limit: "50" });
  if (cursor) query.set("cursor", cursor);
  return request<TaskTimelineList>(`/api/v1/tasks/${taskId}/timeline?${query}`);
}

export function getTaskExecution(taskId: string): Promise<WorkflowExecutionView> {
  return request<WorkflowExecutionView>(`/api/v1/tasks/${taskId}/execution`);
}

export function requestTaskCancel(
  taskId: string,
  expectedProjectionVersion: number,
  reason: string,
  csrfToken: string,
  commandId: string,
): Promise<CommandReceiptView> {
  return request<CommandReceiptView>(`/api/v1/tasks/${taskId}/cancel-requests`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: JSON.stringify({
      command_id: commandId,
      expected_projection_version: expectedProjectionVersion,
      reason,
    }),
  });
}

export function listUsersPage(cursor?: string): Promise<PrincipalList> {
  return request<PrincipalList>(
    `/api/v1/users?limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
    { cache: "no-store" },
  );
}

export function listUsers(): Promise<PrincipalList> {
  return listUsersPage();
}

export function getEvidence(evidenceId: string): Promise<EvidenceView> {
  return request<EvidenceView>(`/api/v1/evidence/${evidenceId}`);
}

export function listEmployeeReleases(): Promise<EmployeeReleaseList> {
  return request<EmployeeReleaseList>("/api/v1/employee-releases?limit=100");
}

export function listServiceIdentities(): Promise<ServiceIdentityList> {
  return request<ServiceIdentityList>("/api/v1/service-identities?limit=100");
}

export function listSchedules(): Promise<ScheduleList> {
  return request<ScheduleList>("/api/v1/schedules?limit=100");
}

export function getSchedule(scheduleId: string): Promise<ScheduleView> {
  return request<ScheduleView>(`/api/v1/schedules/${scheduleId}`);
}

export function getScheduleSync(scheduleId: string): Promise<ScheduleSyncView> {
  return request<ScheduleSyncView>(`/api/v1/schedules/${scheduleId}/sync`);
}

export function listScheduleRuns(scheduleId: string): Promise<ScheduleOccurrenceList> {
  return request<ScheduleOccurrenceList>(`/api/v1/schedules/${scheduleId}/runs?limit=100`);
}

export function getScheduleReceipt(
  scheduleId: string,
  commandId: string,
): Promise<ScheduleControlReceiptView> {
  return request<ScheduleControlReceiptView>(
    `/api/v1/schedules/${scheduleId}/control-receipts/${commandId}`,
  );
}

export function createSchedule(
  payload: CreateScheduleRequest,
  csrfToken: string,
  key: string,
): Promise<ScheduleView> {
  return request<ScheduleView>("/api/v1/schedules", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-CSRF-Token": csrfToken,
    },
    body: JSON.stringify(payload),
  });
}

export function reviseSchedule(
  scheduleId: string,
  payload: CreateScheduleRevisionRequest,
  csrfToken: string,
  key: string,
): Promise<ScheduleControlReceiptView> {
  return request<ScheduleControlReceiptView>(`/api/v1/schedules/${scheduleId}/revisions`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-CSRF-Token": csrfToken,
    },
    body: JSON.stringify(payload),
  });
}

export function controlSchedule(
  scheduleId: string,
  operation: "enable" | "pause" | "resume" | "delete" | "trigger",
  expectedVersion: number,
  reason: string,
  csrfToken: string,
  key: string,
): Promise<ScheduleControlReceiptView> {
  const method = operation === "delete" ? "DELETE" : "POST";
  const path = operation === "delete" ? "" : `/${operation}`;
  return request<ScheduleControlReceiptView>(`/api/v1/schedules/${scheduleId}${path}`, {
    method,
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-CSRF-Token": csrfToken,
    },
    body: JSON.stringify({ expected_version: expectedVersion, reason }),
  });
}

export function backfillSchedule(
  scheduleId: string,
  payload: ScheduleBackfillRequest,
  csrfToken: string,
  key: string,
): Promise<ScheduleControlReceiptView> {
  return request<ScheduleControlReceiptView>(`/api/v1/schedules/${scheduleId}/backfills`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-CSRF-Token": csrfToken,
    },
    body: JSON.stringify(payload),
  });
}

export function listInputRequests(taskId: string): Promise<InputRequestList> {
  return request<InputRequestList>(`/api/v1/tasks/${taskId}/input-requests`);
}

export function listApprovals(): Promise<ApprovalList> {
  return request<ApprovalList>("/api/v1/approvals");
}

export function getAgentApprovalSubject(
  approvalId: string,
  round: number,
): Promise<TaskAgentApprovalReview> {
  return request<TaskAgentApprovalReview>(
    `/api/v1/approvals/${approvalId}/rounds/${round}/agent-subject`,
    { cache: "no-store" },
  );
}

export function submitInputRevision(
  taskId: string,
  round: number,
  reviewContext: string,
  reason: string,
  csrfToken: string,
  commandId: string,
): Promise<CommandReceiptView> {
  return request<CommandReceiptView>(`/api/v1/tasks/${taskId}/input-requests/${round}/revisions`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: JSON.stringify({
      command_id: commandId,
      values: { review_context: reviewContext },
      reason,
    }),
  });
}

export function submitApprovalDecision(
  approvalId: string,
  round: number,
  decision: "approved" | "rejected" | "changes_requested" | "conditionally_approved",
  reason: string,
  csrfToken: string,
  commandId: string,
  conditions?: { require_source_checksum?: string; max_output_bytes?: number },
  expectedSubjectDigest?: string,
): Promise<CommandReceiptView> {
  return request<CommandReceiptView>(`/api/v1/approvals/${approvalId}/rounds/${round}/decisions`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: JSON.stringify({
      command_id: commandId,
      decision,
      reason,
      conditions,
      expected_subject_digest: expectedSubjectDigest,
    }),
  });
}

export function getCommandReceipt(taskId: string, commandId: string): Promise<CommandReceiptView> {
  return request<CommandReceiptView>(`/api/v1/tasks/${taskId}/commands/${commandId}/receipt`);
}

export function getObservabilitySnapshot(): Promise<ObservabilitySnapshot> {
  return request<ObservabilitySnapshot>("/api/v1/system/observability/metrics");
}

export function listArtifactVersions(artifactId: string): Promise<ArtifactVersionList> {
  return request<ArtifactVersionList>(`/api/v1/artifacts/${artifactId}/versions`);
}

export function createArtifact(
  payload: {
    workspace_id: string;
    business_key: string;
    title: string;
  },
  csrfToken: string,
  operationKey = idempotencyKey(),
): Promise<ArtifactView> {
  return request<ArtifactView>("/api/v1/artifacts", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": operationKey,
      "X-CSRF-Token": csrfToken,
    },
    body: JSON.stringify(payload),
  });
}

export function uploadArtifactVersion(
  artifactId: string,
  file: File,
  csrfToken: string,
  operationKey = idempotencyKey(),
): Promise<ArtifactUploadView> {
  const body = new FormData();
  body.append("file", file, file.name);
  return request<ArtifactUploadView>(`/api/v1/artifacts/${artifactId}/versions`, {
    method: "POST",
    headers: {
      "Idempotency-Key": operationKey,
      "X-CSRF-Token": csrfToken,
    },
    body,
  });
}

export async function downloadArtifactVersion(
  artifactId: string,
  version: number,
): Promise<{ blob: Blob; filename: string; checksum: string | null }> {
  const response = await apiResponse(`/api/v1/artifacts/${artifactId}/versions/${version}/content`);
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `artifact-${version}`;
  return {
    blob: await response.blob(),
    filename,
    checksum: response.headers.get("X-Checksum-SHA256"),
  };
}

export function selectTenant(
  payload: SelectTenantRequest,
  csrfToken: string,
): Promise<CurrentPrincipal> {
  return request<CurrentPrincipal>("/api/v1/me/selected-tenant", {
    method: "PUT",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: JSON.stringify(payload),
  });
}

export function logout(csrfToken: string): Promise<LogoutResult> {
  return request<LogoutResult>("/auth/logout", {
    method: "POST",
    headers: { "X-CSRF-Token": csrfToken },
  });
}

export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>("/health/ready");
}

export function getSystemInfo(): Promise<SystemInfo> {
  return request<SystemInfo>("/api/v1/system/info");
}

export function runTemporalSmoke(
  payload: SmokeRequest = { fail_tool_attempts: 1 },
  csrfToken?: string,
): Promise<SmokeWorkflowResult> {
  return request<SmokeWorkflowResult>("/api/v1/system/smoke/temporal", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(csrfToken ? { "X-CSRF-Token": csrfToken } : {}),
    },
    body: JSON.stringify(payload),
  });
}

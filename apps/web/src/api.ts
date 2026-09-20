import type {
  CurrentPrincipal,
  ErrorEnvelope,
  HealthResponse,
  LogoutResult,
  SelectTenantRequest,
  SmokeRequest,
  SmokeWorkflowResult,
  SystemInfo,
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
  ) {
    super(message);
    this.name = "GridCrewApiError";
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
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
      );
    } catch (error) {
      if (error instanceof GridCrewApiError) {
        throw error;
      }
      throw new GridCrewApiError(fallback, "GC-WEB-HTTP");
    }
  }
  return (await response.json()) as T;
}

export function loginUrl(): string {
  return `${API_BASE_URL}/auth/login`;
}

export function getCurrentPrincipal(): Promise<CurrentPrincipal> {
  return request<CurrentPrincipal>("/api/v1/me");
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

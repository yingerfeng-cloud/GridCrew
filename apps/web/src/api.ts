import type {
  ErrorEnvelope,
  HealthResponse,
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

export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>("/health/ready");
}

export function getSystemInfo(): Promise<SystemInfo> {
  return request<SystemInfo>("/api/v1/system/info");
}

export function runTemporalSmoke(
  payload: SmokeRequest = { fail_tool_attempts: 1 },
): Promise<SmokeWorkflowResult> {
  return request<SmokeWorkflowResult>("/api/v1/system/smoke/temporal", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

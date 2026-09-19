export type ServiceStatus = "ok" | "degraded" | "unavailable" | "disabled" | "unknown";

export type DependencyName =
  | "api"
  | "postgresql"
  | "temporal"
  | "s3"
  | "otel"
  | "worker_agent"
  | "worker_tool"
  | "worker_artifact";

export interface DependencyStatus {
  name: DependencyName;
  status: ServiceStatus;
  latency_ms: number | null;
  message: string | null;
}

export interface HealthResponse {
  status: ServiceStatus;
  service: string;
  version: string;
  dependencies: DependencyStatus[];
  correlation_id: string;
  trace_id: string;
  request_id: string;
}

export interface SystemInfo {
  name: string;
  release: string;
  environment: string;
  service: string;
  smoke_endpoint_enabled: boolean;
}

export interface SmokeRequest {
  request_id?: string;
  fail_tool_attempts?: number;
}

export interface SmokeWorkflowResult {
  workflow_id: string;
  run_id: string;
  request_id: string;
  tool_activity_attempt: number;
  database_status: string;
  object_store_status: string;
  checksum_verified: boolean;
  correlation_id: string;
  trace_id: string;
  started_at: string;
  completed_at: string;
}

export interface ErrorEnvelope {
  error: {
    code: string;
    message: string;
    details: Record<string, unknown>;
    correlation_id: string;
    trace_id: string;
  };
}

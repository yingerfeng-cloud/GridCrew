export type ServiceStatus = "healthy" | "degraded" | "unavailable" | "not_configured";

export interface DependencyStatus {
  name: string;
  status: ServiceStatus;
  detail?: string;
  checked_at: string;
}

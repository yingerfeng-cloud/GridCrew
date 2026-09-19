import type { components } from "./generated";

export type { components, operations, paths } from "./generated";

export type ServiceStatus = components["schemas"]["ServiceStatus"];
export type DependencyName = components["schemas"]["DependencyName"];
export type DependencyStatus = components["schemas"]["DependencyStatus"];
export type HealthResponse = components["schemas"]["HealthResponse"];
export type SystemInfo = components["schemas"]["SystemInfo"];
export type SmokeRequest = components["schemas"]["SmokeRequest"];
export type SmokeWorkflowResult = components["schemas"]["SmokeWorkflowResult"];
export type ErrorEnvelope = components["schemas"]["ErrorEnvelope"];
export type EventEnvelope = components["schemas"]["EventEnvelope"];

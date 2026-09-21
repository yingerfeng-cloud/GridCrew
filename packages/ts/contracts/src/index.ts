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
export type CurrentPrincipal = components["schemas"]["CurrentPrincipal"];
export type CurrentAuthorizationScope = components["schemas"]["CurrentAuthorizationScope"];
export type TenantAccess = components["schemas"]["TenantAccess"];
export type TenantList = components["schemas"]["TenantList"];
export type SelectTenantRequest = components["schemas"]["SelectTenantRequest"];
export type LogoutResult = components["schemas"]["LogoutResult"];
export type OrganizationList = components["schemas"]["OrganizationList"];
export type WorkspaceList = components["schemas"]["WorkspaceList"];
export type ArtifactList = components["schemas"]["ArtifactList"];
export type ArtifactView = components["schemas"]["ArtifactView"];
export type ArtifactVersionList = components["schemas"]["ArtifactVersionList"];
export type ArtifactUploadView = components["schemas"]["ArtifactUploadView"];
export type EvidenceList = components["schemas"]["EvidenceList"];
export type ObservabilitySnapshot = components["schemas"]["ObservabilitySnapshot"];

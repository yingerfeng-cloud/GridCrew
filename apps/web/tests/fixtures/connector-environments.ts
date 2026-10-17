import type {
  ConnectorChoice,
  Environment,
  EnvironmentCreate,
  TargetChoice,
} from "../../src/connectorEnvironmentApi";
export { principal } from "./runtime-policies";
export const scope = { tenant_id: "software-tenant", organization_id: null, workspace_id: null };
// Structural software fixtures only; no live target, private manifest or credential assertion.
export const connector: ConnectorChoice = {
  label: "资料连接器 · 版本 1",
  dependency: {
    reference: {
      kind: "connector",
      object_id: "software-connector",
      scope,
      version: 1,
      schema_version: 1,
      checksum: "a".repeat(64),
    },
    binding_id: "gridcrew.m3.synthetic.documents.connector.v1",
    implementation_digest: "b".repeat(64),
    input_schema_checksum: "c".repeat(64),
    output_schema_checksum: "d".repeat(64),
  },
};
export const target: TargetChoice = {
  target_key: "software.documents.v1",
  scope,
  target_checksum: "e".repeat(64),
  binding_id: "gridcrew.m3.synthetic.documents.connector.v1",
  protocol_profile: "gridcrew.synthetic.documents.http.v1",
  credential_reference_configured: true,
  availability: "configured_health_unverified",
};
export const environment: Environment = {
  id: "software-environment",
  ...scope,
  name: "合成资料环境",
  business_key: "software.documents",
  owner_principal_id: "software-author",
  status: "active",
  revision: 3,
  current_version: 2,
  reference: {
    kind: "connector_environment",
    object_id: "software-environment",
    scope,
    version: 2,
    schema_version: 1,
    checksum: "f".repeat(64),
  },
  connector: connector.dependency,
  target_key: target.target_key,
  target_checksum: target.target_checksum,
  protocol_profile: target.protocol_profile,
  credential_reference_configured: true,
};
export const payload: EnvironmentCreate = {
  metadata: {
    business_key: environment.business_key,
    name: environment.name,
    organization_id: null,
    workspace_id: null,
    owner_principal_id: environment.owner_principal_id,
    reason: "配置验收目标",
  },
  connector: connector.dependency,
  target_key: target.target_key,
};

export const publicationScope = {
  ...scope,
  organization_id: "software-org",
  workspace_id: "software-space",
};
export const publicationConnector: ConnectorChoice = {
  label: "隔离发布连接器 · 版本 1",
  dependency: {
    ...connector.dependency,
    reference: {
      ...connector.dependency.reference,
      object_id: "software-publication-connector",
      scope: publicationScope,
    },
    binding_id: "gridcrew.m3.synthetic.document-publish.connector.v1",
  },
};
export const publicationTarget: TargetChoice = {
  ...target,
  scope: publicationScope,
  target_key: "software.publication.v1",
  protocol_profile: "gridcrew.synthetic.document-publication.http.v1",
  binding_id: "gridcrew.m3.synthetic.document-publish.connector.v1",
};
export const publicationEnvironment: Environment = {
  ...environment,
  ...publicationScope,
  id: "software-publication-environment",
  name: "隔离发布环境",
  reference: {
    ...environment.reference,
    object_id: "software-publication-environment",
    scope: publicationScope,
  },
  connector: publicationConnector.dependency,
  target_key: publicationTarget.target_key,
  protocol_profile: publicationTarget.protocol_profile,
};
export const publicationPayload: EnvironmentCreate = {
  metadata: {
    ...payload.metadata,
    organization_id: publicationScope.organization_id,
    workspace_id: publicationScope.workspace_id,
  },
  connector: publicationConnector.dependency,
  target_key: publicationTarget.target_key,
};

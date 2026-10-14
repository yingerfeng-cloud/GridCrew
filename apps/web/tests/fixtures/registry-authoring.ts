import type { components } from "@gridcrew/contracts";
import type { Governance, Implementation } from "../../src/registryAuthoringApi";
import type { RegistryObject, RegistryVersion } from "../../src/registryApi";

// Structural software fixtures only, never registered assets or deployed runtime evidence.
export const object: RegistryObject = {
  kind: "tool",
  id: "software-tool",
  tenant_id: "software-tenant",
  organization_id: null,
  workspace_id: null,
  owner_principal_id: "software-owner",
  business_key: "software.inspect",
  name: "文件读取工具",
  status: "active",
  revision: 4,
  current_version: 2,
};
export const implementation: Implementation = {
  kind: "tool",
  binding_id: "software.inspection.v1",
  name: "受控文件读取",
  summary: "读取固定文件版本",
  implementation_digest: "b".repeat(64),
  schemas: {
    schema_version: 1,
    input_schema_json: '{"type":"object"}',
    output_schema_json: '{"type":"object"}',
    input_schema_checksum: "c".repeat(64),
    output_schema_checksum: "d".repeat(64),
  },
  workflow_type: null,
  workflow_build_id: null,
  workflow_contract_version: null,
  required_bindings: [],
  availability: "packaged_runtime_unverified",
};
export const governance: Governance = {
  summary: "核验合成资料",
  responsibilities: ["核对文件"],
  forbidden_actions: ["改写原件"],
  required_actions: [],
  risk_level: "low",
  maximum_autonomy: "L1",
  timeout_seconds: 60,
};
export const version: RegistryVersion = {
  checksum: "a".repeat(64),
  snapshot: {
    kind: object.kind,
    object_id: object.id,
    version: 3,
    scope: { tenant_id: object.tenant_id },
    definition: {
      name: object.name,
      schema_version: 1,
      binding_id: implementation.binding_id,
      implementation_digest: implementation.implementation_digest,
      input_schema: { type: "object" },
      output_schema: { type: "object" },
      input_schema_checksum: implementation.schemas.input_schema_checksum,
      output_schema_checksum: implementation.schemas.output_schema_checksum,
      workflow_type: null,
      workflow_build_id: null,
      workflow_contract_version: null,
      details: governance,
      dependencies: [],
    },
  },
};
export const principal: components["schemas"]["CurrentPrincipal"] = {
  principal_id: object.owner_principal_id,
  actor_type: "human",
  selected_tenant_id: object.tenant_id,
  display_name: "Author",
  csrf_token: "software-only",
  tenants: [],
};

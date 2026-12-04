import type { CurrentPrincipal } from "@gridcrew/contracts";
import type {
  PolicyDefinition,
  PolicyKind,
  RuntimePolicyObject,
  RuntimePolicyVersion,
} from "../../src/runtimePolicyApi";
import { newPolicyDefinition } from "../../src/runtimePolicyForm";

// In-memory software fixtures only, not actual registered policies or runtime evidence.
export const principal: CurrentPrincipal = {
  principal_id: "software-author",
  actor_type: "human",
  display_name: "Author",
  selected_tenant_id: "software-tenant",
  csrf_token: "software-only",
  tenants: [],
};
export function policyObject(kind: PolicyKind = "memory_policy"): RuntimePolicyObject {
  return {
    kind,
    id: `software-${kind}`,
    tenant_id: "software-tenant",
    organization_id: null,
    workspace_id: null,
    owner_principal_id: principal.principal_id,
    business_key: `software.${kind}`,
    name: "任务记忆规则",
    status: "active",
    revision: 4,
    current_version: 2,
  };
}
export function policyVersion(
  object = policyObject(),
  definition: PolicyDefinition = newPolicyDefinition(object.kind, "仅任务记忆"),
): RuntimePolicyVersion {
  return {
    snapshot: {
      object_id: object.id,
      kind: object.kind,
      version: 2,
      scope: {
        tenant_id: object.tenant_id,
        organization_id: object.organization_id,
        workspace_id: object.workspace_id,
      },
      definition,
    },
    checksum: "a".repeat(64),
  };
}
export const permissionChoice = {
  label: "software.rule · 版本 1 · 允许",
  reference: {
    kind: "permission_policy" as const,
    object_id: "software-permission",
    version: 1,
    checksum: "b".repeat(64),
    schema_version: 1,
    scope: { tenant_id: "software-tenant", organization_id: null, workspace_id: null },
  },
};

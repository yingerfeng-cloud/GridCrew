import type { components } from "@gridcrew/contracts";

import { request } from "./api";

type Schemas = components["schemas"];
export type RuntimePolicyObject = Schemas["RuntimePolicyObjectView"];
export type RuntimePolicyVersion = Schemas["RuntimePolicyVersionView"];
export type PolicyKind = RuntimePolicyObject["kind"];
export type PolicyDefinition = RuntimePolicyVersion["snapshot"]["definition"];
export type PolicyReference = Schemas["AssetVersionContract"];
export const policyFamilies = {
  model_policy: { route: "model-policies", label: "模型与费用策略", action: "model_policy:read" },
  autonomy_policy: {
    route: "autonomy-policies",
    label: "自治策略",
    action: "autonomy_policy:read",
  },
  memory_policy: { route: "memory-policies", label: "记忆策略", action: "memory_policy:read" },
  data_scope_policy: {
    route: "data-scope-policies",
    label: "数据范围策略",
    action: "data_scope_policy:read",
  },
  prompt: { route: "prompt-templates", label: "职责指令", action: "prompt_template:read" },
} satisfies Record<PolicyKind, { route: string; label: string; action: string }>;
const base = (kind: PolicyKind) => `/api/v1/${policyFamilies[kind].route}`;
function checkObject(value: RuntimePolicyObject, tenant: string, kind: PolicyKind, id?: string) {
  if (value.tenant_id !== tenant || value.kind !== kind || (id && value.id !== id))
    throw new Error("策略对象与当前租户、类别或选择不一致，请重新查询");
}
function checkVersion(value: RuntimePolicyVersion, object: RuntimePolicyObject) {
  const { snapshot } = value;
  if (
    snapshot.object_id !== object.id ||
    snapshot.kind !== object.kind ||
    snapshot.definition.kind !== object.kind ||
    snapshot.scope.tenant_id !== object.tenant_id ||
    (snapshot.scope.organization_id ?? null) !== object.organization_id ||
    (snapshot.scope.workspace_id ?? null) !== object.workspace_id
  )
    throw new Error("策略版本与所选对象或范围不一致，请重新查询");
}
export async function listRuntimePolicies(tenant: string, kind: PolicyKind, cursor?: string) {
  const query = new URLSearchParams({ limit: "50" });
  if (cursor) query.set("cursor", cursor);
  const value = await request<Schemas["RuntimePolicyObjectList"]>(`${base(kind)}?${query}`);
  for (const object of value.items) checkObject(object, tenant, kind);
  if (
    new Set(value.items.map((item) => item.id)).size !== value.items.length ||
    (value.next_cursor && value.next_cursor === cursor)
  )
    throw new Error("策略列表重复或分页异常，请重新查询");
  return value;
}
export async function runtimePolicyHistory(tenant: string, kind: PolicyKind, id: string) {
  const path = `${base(kind)}/${encodeURIComponent(id)}`;
  const object = await request<RuntimePolicyObject>(path);
  checkObject(object, tenant, kind, id);
  const versions = await request<Schemas["RuntimePolicyVersionList"]>(`${path}/versions`);
  for (const value of versions.items) checkVersion(value, object);
  if (new Set(versions.items.map((item) => item.snapshot.version)).size !== versions.items.length)
    throw new Error("策略历史包含重复版本，请重新查询");
  return {
    object,
    versions: versions.items.sort((a, b) => b.snapshot.version - a.snapshot.version),
  };
}
export async function runtimePolicyVersion(
  object: RuntimePolicyObject,
  selected: RuntimePolicyVersion,
) {
  const value = await request<RuntimePolicyVersion>(
    `${base(object.kind)}/${encodeURIComponent(object.id)}/versions/${selected.snapshot.version}`,
  );
  checkVersion(value, object);
  if (value.snapshot.version !== selected.snapshot.version || value.checksum !== selected.checksum)
    throw new Error("策略固定版本或摘要已不匹配，请重新查询");
  return value;
}
const headers = (csrf: string, operation: string, revision?: number) => ({
  "Content-Type": "application/json",
  "X-CSRF-Token": csrf,
  "Idempotency-Key": operation,
  ...(revision === undefined ? {} : { "If-Match": `"${revision}"` }),
});
export async function createRuntimePolicy(
  kind: PolicyKind,
  tenant: string,
  payload: Schemas["CreateRuntimePolicyObjectRequest"],
  csrf: string,
  operation: string,
) {
  const value = await request<RuntimePolicyObject>(base(kind), {
    method: "POST",
    headers: headers(csrf, operation),
    body: JSON.stringify(payload),
  });
  checkObject(value, tenant, kind);
  if (
    value.business_key !== payload.business_key ||
    value.owner_principal_id !== payload.owner_principal_id ||
    value.organization_id !== (payload.organization_id ?? null) ||
    value.workspace_id !== (payload.workspace_id ?? null)
  )
    throw new Error("策略创建回执与原请求不一致，请核对后重试同一操作");
  return value;
}
export async function appendRuntimePolicy(
  object: RuntimePolicyObject,
  definition: PolicyDefinition,
  reason: string,
  csrf: string,
  operation: string,
) {
  if (definition.kind !== object.kind) throw new Error("策略类型与所选档案不一致");
  const payload: Schemas["CreateRuntimePolicyVersionRequest"] = {
    expected_current_version: object.current_version ?? 0,
    definition,
    reason,
  };
  const value = await request<RuntimePolicyVersion>(
    `${base(object.kind)}/${encodeURIComponent(object.id)}/versions`,
    {
      method: "POST",
      headers: headers(csrf, operation, object.revision),
      body: JSON.stringify(payload),
    },
  );
  checkVersion(value, object);
  if (value.snapshot.version !== (object.current_version ?? 0) + 1)
    throw new Error("策略版本回执与原请求不一致，请核对后重试同一操作");
  // Property order is not a wire guarantee; compare the exact typed body structurally.
  const canonical = (item: unknown): string =>
    JSON.stringify(item, (_key, child: unknown) =>
      child && typeof child === "object" && !Array.isArray(child)
        ? Object.fromEntries(Object.entries(child).sort(([a], [b]) => a.localeCompare(b)))
        : child,
    );
  if (canonical(value.snapshot.definition) !== canonical(definition))
    throw new Error("策略保存回执正文与原请求不一致，请核对后重试同一操作");
  return value;
}

export async function dataScopePermissionChoices(
  tenant: string,
): Promise<{ label: string; reference: PolicyReference }[]> {
  const result: { label: string; reference: PolicyReference }[] = [];
  const seen = new Set<string>();
  const ids = new Set<string>();
  let cursor: string | undefined;
  for (let page = 0; page < 10; page++) {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const values = await request<Schemas["PermissionPolicyList"]>(
      `/api/v1/permission-policies?${query}`,
    );
    for (const item of values.items) {
      if (item.tenant_id !== tenant || ids.has(item.id))
        throw new Error("权限规则列表范围或身份不一致");
      ids.add(item.id);
      const [parent, versions] = await Promise.all([
        request<Schemas["PermissionPolicyView"]>(
          `/api/v1/permission-policies/${encodeURIComponent(item.id)}`,
        ),
        request<Schemas["PolicyVersionList"]>(
          `/api/v1/permission-policies/${encodeURIComponent(item.id)}/versions`,
        ),
      ]);
      if (parent.id !== item.id || parent.tenant_id !== tenant)
        throw new Error("权限规则详情不属于当前租户");
      const numbers = new Set<number>();
      for (const value of versions.items) {
        if (
          value.policy_id !== parent.id ||
          !Number.isSafeInteger(value.version) ||
          value.version < 1 ||
          numbers.has(value.version) ||
          !/^[a-f0-9]{64}$/.test(value.checksum)
        )
          throw new Error("权限规则固定版本或摘要无效");
        numbers.add(value.version);
        result.push({
          label: `${parent.business_key} · 版本 ${value.version} · ${value.effect === "allow" ? "允许" : "拒绝"}`,
          reference: {
            kind: "permission_policy",
            object_id: parent.id,
            scope: { tenant_id: tenant, organization_id: null, workspace_id: null },
            version: value.version,
            checksum: value.checksum,
            schema_version: value.schema_version,
          },
        });
      }
    }
    if (!values.next_cursor) return result;
    if (seen.has(values.next_cursor)) throw new Error("权限规则分页异常，请重新查询");
    seen.add(values.next_cursor);
    cursor = values.next_cursor;
  }
  throw new Error("权限规则超过本次载入上限，请缩小授权范围后重试");
}

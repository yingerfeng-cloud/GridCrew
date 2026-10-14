import type { components } from "@gridcrew/contracts";

import { request } from "./api";
import {
  listRegistryObjects,
  listRegistryVersions,
  registryFamilies,
  type RegistryKind,
  type RegistryObject,
  type RegistryVersion,
} from "./registryApi";

type Schemas = components["schemas"];
export type Implementation = Schemas["RegistryImplementationView"];
export type Governance = Schemas["RegistryGovernance"];
export type Scope = Schemas["AssetScopeContract"];
export type Dependency = Schemas["DependencyContract"];
export type DependencyChoice = { label: string; dependency: Dependency };
export type NewRegistryObject = Schemas["CreateRegistryObjectRequest"];
const base = (kind: RegistryKind) => `/api/v1/${registryFamilies[kind].route}`;
const scopeOf = (object: RegistryObject): Scope => ({
  tenant_id: object.tenant_id,
  organization_id: object.organization_id,
  workspace_id: object.workspace_id,
});
function sameScope(left: Scope, right: Scope) {
  return (
    left.tenant_id === right.tenant_id &&
    (left.organization_id ?? null) === (right.organization_id ?? null) &&
    (left.workspace_id ?? null) === (right.workspace_id ?? null)
  );
}
export function dependencyAllowed(target: RegistryObject, dependency: RegistryObject) {
  return (
    target.tenant_id === dependency.tenant_id &&
    (dependency.organization_id === null ||
      dependency.organization_id === target.organization_id) &&
    (dependency.workspace_id === null || dependency.workspace_id === target.workspace_id)
  );
}
export async function registryImplementations(kind: RegistryKind, scope: Scope) {
  const query = new URLSearchParams();
  if (scope.organization_id) query.set("organization_id", scope.organization_id);
  if (scope.workspace_id) query.set("workspace_id", scope.workspace_id);
  const value = await request<Schemas["RegistryImplementationList"]>(
    `${base(kind)}/implementations?${query}`,
  );
  if (
    !sameScope(value.scope, scope) ||
    value.items.some(
      (item) => item.kind !== kind || item.availability !== "packaged_runtime_unverified",
    ) ||
    new Set(value.items.map((item) => item.binding_id)).size !== value.items.length
  )
    throw new Error("受控实现与当前类别或范围不一致，请重新查询");
  return value.items;
}
export async function registryDependencyChoices(
  object: RegistryObject,
  implementation: Implementation,
): Promise<Record<string, DependencyChoice[]>> {
  const result: Record<string, DependencyChoice[]> = {};
  for (const requirement of implementation.required_bindings) {
    const key = `${requirement.kind}:${requirement.binding_id}`;
    const choices: DependencyChoice[] = [];
    const seen = new Set<string>();
    let cursor: string | undefined;
    for (let page = 0; page < 10; page++) {
      const values = await listRegistryObjects(object.tenant_id, requirement.kind, cursor);
      for (const candidate of values.items.filter(
        (item) =>
          item.status === "active" &&
          !(item.kind === object.kind && item.id === object.id) &&
          dependencyAllowed(object, item),
      )) {
        const history = await listRegistryVersions(
          object.tenant_id,
          requirement.kind,
          candidate.id,
        );
        if (history.object.status !== "active" || !dependencyAllowed(object, history.object))
          continue;
        for (const version of history.versions) {
          const { snapshot, checksum } = version;
          const definition = snapshot.definition;
          if (definition.binding_id !== requirement.binding_id) continue;
          choices.push({
            label: `${snapshot.definition.name} · ${candidate.business_key} · 版本 ${snapshot.version}`,
            dependency: {
              reference: {
                kind: snapshot.kind,
                object_id: snapshot.object_id,
                scope: snapshot.scope,
                version: snapshot.version,
                checksum,
                schema_version: definition.schema_version,
              },
              binding_id: definition.binding_id,
              implementation_digest: definition.implementation_digest,
              input_schema_checksum: definition.input_schema_checksum,
              output_schema_checksum: definition.output_schema_checksum,
            },
          });
        }
      }
      const next = values.next_cursor;
      if (!next) break;
      if (seen.has(next) || page === 9)
        throw new Error("依赖列表超过本次载入上限或分页异常，请缩小授权范围后重试");
      seen.add(next);
      cursor = next;
    }
    result[key] = choices;
  }
  return result;
}
function headers(csrf: string, operation: string, revision?: number) {
  return {
    "Content-Type": "application/json",
    "X-CSRF-Token": csrf,
    "Idempotency-Key": operation,
    ...(revision === undefined ? {} : { "If-Match": `"${revision}"` }),
  };
}
export async function createRegistryObject(
  kind: RegistryKind,
  tenant: string,
  payload: NewRegistryObject,
  csrf: string,
  operation: string,
) {
  const value = await request<RegistryObject>(base(kind), {
    method: "POST",
    headers: headers(csrf, operation),
    body: JSON.stringify(payload),
  });
  if (
    value.tenant_id !== tenant ||
    value.kind !== kind ||
    value.business_key !== payload.business_key ||
    value.owner_principal_id !== payload.owner_principal_id ||
    !sameScope(scopeOf(value), {
      tenant_id: tenant,
      organization_id: payload.organization_id,
      workspace_id: payload.workspace_id,
    })
  )
    throw new Error("新建能力回执与当前请求不一致，请核对后重试同一操作");
  return value;
}
export async function createRegistryVersion(
  object: RegistryObject,
  implementation: Implementation,
  name: string,
  governance: Governance,
  dependencies: Dependency[],
  reason: string,
  csrf: string,
  operation: string,
): Promise<RegistryVersion> {
  if (
    implementation.kind !== object.kind ||
    implementation.required_bindings.some(
      (requirement) =>
        !dependencies.some(
          (dep) =>
            dep.reference.kind === requirement.kind && dep.binding_id === requirement.binding_id,
        ),
    )
  )
    throw new Error("请选择完整的受控实现依赖");
  const payload: Schemas["CreateRegistryVersionRequest"] = {
    expected_current_version: object.current_version ?? 0,
    name,
    binding_id: implementation.binding_id,
    schemas: implementation.schemas,
    governance,
    dependencies,
    reason,
  };
  const value = await request<RegistryVersion>(
    `${base(object.kind)}/${encodeURIComponent(object.id)}/versions`,
    {
      method: "POST",
      headers: headers(csrf, operation, object.revision),
      body: JSON.stringify(payload),
    },
  );
  if (
    value.snapshot.object_id !== object.id ||
    value.snapshot.kind !== object.kind ||
    !sameScope(value.snapshot.scope, scopeOf(object)) ||
    value.snapshot.version !== payload.expected_current_version + 1 ||
    value.snapshot.definition.binding_id !== implementation.binding_id ||
    value.snapshot.definition.implementation_digest !== implementation.implementation_digest ||
    value.snapshot.definition.input_schema_checksum !==
      implementation.schemas.input_schema_checksum ||
    value.snapshot.definition.output_schema_checksum !==
      implementation.schemas.output_schema_checksum
  )
    throw new Error("新版本回执与当前请求不一致，请核对后重试同一操作");
  return value;
}

import type { components } from "@gridcrew/contracts";

import { request } from "./api";
import { listRegistryObjects, listRegistryVersions } from "./registryApi";

type Schemas = components["schemas"];
export type Environment = Schemas["ConnectorEnvironmentView"];
export type TargetChoice = Schemas["ConnectorTargetChoice"];
export type EnvironmentScope = Schemas["AssetScopeContract"];
export type ConnectorChoice = { label: string; dependency: Schemas["DependencyContract"] };
export type EnvironmentCreate = Schemas["CreateConnectorEnvironmentRequest"];
const base = "/api/v1/connector-environment-bindings";
function matchesProtocol(profile: string, binding?: string | null) {
  return (
    (profile === "gridcrew.synthetic.documents.http.v1" &&
      binding === "gridcrew.m3.synthetic.documents.connector.v1") ||
    (profile === "gridcrew.synthetic.document-publication.http.v1" &&
      binding === "gridcrew.m3.synthetic.document-publish.connector.v1")
  );
}
export const scopeOfEnvironment = (value: Environment): EnvironmentScope => ({
  tenant_id: value.tenant_id,
  organization_id: value.organization_id,
  workspace_id: value.workspace_id,
});
export function environmentScopeAllows(target: EnvironmentScope, source: EnvironmentScope) {
  return (
    target.tenant_id === source.tenant_id &&
    (!source.organization_id || source.organization_id === target.organization_id) &&
    (!source.workspace_id || source.workspace_id === target.workspace_id)
  );
}
function sameScope(a: EnvironmentScope, b: EnvironmentScope) {
  return (
    a.tenant_id === b.tenant_id &&
    (a.organization_id ?? null) === (b.organization_id ?? null) &&
    (a.workspace_id ?? null) === (b.workspace_id ?? null)
  );
}
export function sameConnector(a: Environment["connector"], b: Environment["connector"]) {
  return (
    a.reference.kind === b.reference.kind &&
    a.reference.object_id === b.reference.object_id &&
    a.reference.version === b.reference.version &&
    a.reference.checksum === b.reference.checksum &&
    a.reference.schema_version === b.reference.schema_version &&
    sameScope(a.reference.scope, b.reference.scope) &&
    a.binding_id === b.binding_id &&
    a.implementation_digest === b.implementation_digest &&
    a.input_schema_checksum === b.input_schema_checksum &&
    a.output_schema_checksum === b.output_schema_checksum
  );
}
function checkEnvironment(value: Environment, tenant: string, id?: string, version?: number) {
  if (
    value.tenant_id !== tenant ||
    (id && value.id !== id) ||
    value.reference.object_id !== value.id ||
    value.reference.kind !== "connector_environment" ||
    !sameScope(scopeOfEnvironment(value), value.reference.scope) ||
    value.connector.reference.kind !== "connector" ||
    !Number.isSafeInteger(value.reference.version) ||
    value.reference.version < 1 ||
    !Number.isSafeInteger(value.current_version) ||
    value.current_version < value.reference.version ||
    !environmentScopeAllows(value.reference.scope, value.connector.reference.scope) ||
    value.reference.version !== (version ?? value.current_version) ||
    !matchesProtocol(value.protocol_profile, value.connector.binding_id)
  )
    throw new Error("连接环境与当前租户、范围或固定版本不一致，请重新查询");
}
export async function listConnectorEnvironments(tenant: string, cursor?: string) {
  const query = new URLSearchParams({ limit: "50" });
  if (cursor) query.set("cursor", cursor);
  const value = await request<Schemas["ConnectorEnvironmentList"]>(`${base}?${query}`);
  for (const item of value.items) checkEnvironment(item, tenant);
  if (
    new Set(value.items.map((item) => item.id)).size !== value.items.length ||
    (value.next_cursor && value.next_cursor === cursor)
  )
    throw new Error("连接环境列表或分页异常，请重新查询");
  return value;
}
export async function getConnectorEnvironment(tenant: string, id: string, version?: number) {
  const path = `${base}/${encodeURIComponent(id)}${version === undefined ? "" : `/versions/${version}`}`;
  const value = await request<Environment>(path);
  checkEnvironment(value, tenant, id, version);
  return value;
}
export async function connectorTargetChoices(scope: EnvironmentScope) {
  const query = new URLSearchParams();
  if (scope.organization_id) query.set("organization_id", scope.organization_id);
  if (scope.workspace_id) query.set("workspace_id", scope.workspace_id);
  const value = await request<Schemas["ConnectorTargetChoices"]>(`${base}/targets?${query}`);
  if (
    !sameScope(value.scope, scope) ||
    value.items.some(
      (item) =>
        !environmentScopeAllows(scope, item.scope) ||
        item.availability !== "configured_health_unverified" ||
        !matchesProtocol(item.protocol_profile, item.binding_id) ||
        (item.protocol_profile === "gridcrew.synthetic.document-publication.http.v1" &&
          (!item.scope.organization_id ||
            !item.scope.workspace_id ||
            !item.credential_reference_configured)),
    ) ||
    new Set(value.items.map((item) => item.target_key)).size !== value.items.length
  )
    throw new Error("受控目标与当前选择范围不一致，请重新查询");
  return value.items;
}
export async function environmentConnectorChoices(tenant: string): Promise<ConnectorChoice[]> {
  const result: ConnectorChoice[] = [],
    seen = new Set<string>();
  let cursor: string | undefined;
  for (let page = 0; page < 10; page++) {
    const objects = await listRegistryObjects(tenant, "connector", cursor);
    for (const item of objects.items.filter((item) => item.status === "active")) {
      const history = await listRegistryVersions(tenant, "connector", item.id);
      if (history.object.status !== "active") continue;
      for (const version of history.versions) {
        const { snapshot, checksum } = version,
          definition = snapshot.definition;
        result.push({
          label: `${definition.name} · ${history.object.business_key} · 版本 ${snapshot.version}`,
          dependency: {
            reference: {
              kind: "connector",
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
    if (!objects.next_cursor) return result;
    if (seen.has(objects.next_cursor)) throw new Error("连接器选择分页异常，请重新查询");
    seen.add(objects.next_cursor);
    cursor = objects.next_cursor;
  }
  throw new Error("连接器选项超过本次载入上限，请缩小授权范围后重试");
}
const headers = (csrf: string, operation: string, revision?: number) => ({
  "Content-Type": "application/json",
  "X-CSRF-Token": csrf,
  "Idempotency-Key": operation,
  ...(revision === undefined ? {} : { "If-Match": `"${revision}"` }),
});
function checkSaved(value: Environment, connector: Environment["connector"], target: TargetChoice) {
  if (
    !sameConnector(value.connector, connector) ||
    value.target_key !== target.target_key ||
    value.target_checksum !== target.target_checksum ||
    value.protocol_profile !== target.protocol_profile ||
    value.credential_reference_configured !== target.credential_reference_configured
  )
    throw new Error("环境保存回执与所选固定连接器或目标配置不一致，请核对后重试同一操作");
}
export async function createConnectorEnvironment(
  tenant: string,
  payload: EnvironmentCreate,
  target: TargetChoice,
  csrf: string,
  operation: string,
) {
  if (
    payload.target_key !== target.target_key ||
    !matchesProtocol(target.protocol_profile, target.binding_id) ||
    payload.connector.binding_id !== target.binding_id ||
    !environmentScopeAllows(
      {
        tenant_id: tenant,
        organization_id: payload.metadata.organization_id,
        workspace_id: payload.metadata.workspace_id,
      },
      target.scope,
    )
  )
    throw new Error("环境目标与所选范围或连接器实现不一致");
  const value = await request<Environment>(base, {
    method: "POST",
    headers: headers(csrf, operation),
    body: JSON.stringify(payload),
  });
  checkEnvironment(value, tenant, undefined, 1);
  checkSaved(value, payload.connector, target);
  const meta = payload.metadata;
  if (
    value.reference.version !== 1 ||
    value.business_key !== meta.business_key ||
    value.owner_principal_id !== meta.owner_principal_id ||
    value.organization_id !== (meta.organization_id ?? null) ||
    value.workspace_id !== (meta.workspace_id ?? null)
  )
    throw new Error("新建连接环境回执与原请求不一致，请核对后重试同一操作");
  return value;
}
export async function reviseConnectorEnvironment(
  object: Environment,
  connector: Environment["connector"],
  target: TargetChoice,
  reason: string,
  csrf: string,
  operation: string,
) {
  if (
    connector.binding_id !== target.binding_id ||
    !matchesProtocol(target.protocol_profile, target.binding_id) ||
    !environmentScopeAllows(object.reference.scope, target.scope)
  )
    throw new Error("环境目标与所选范围或连接器实现不一致");
  const payload: Schemas["ReviseConnectorEnvironmentRequest"] = {
    expected_current_version: object.current_version,
    connector,
    target_key: target.target_key,
    reason,
  };
  const value = await request<Environment>(`${base}/${encodeURIComponent(object.id)}/revisions`, {
    method: "POST",
    headers: headers(csrf, operation, object.revision),
    body: JSON.stringify(payload),
  });
  checkEnvironment(value, object.tenant_id, object.id, object.current_version + 1);
  checkSaved(value, connector, target);
  if (
    value.reference.version !== object.current_version + 1 ||
    !sameScope(value.reference.scope, object.reference.scope)
  )
    throw new Error("连接环境修订回执与原版本不一致，请核对后重试同一操作");
  return value;
}

import type { components } from "@gridcrew/contracts";

import { request } from "./api";

type Schemas = components["schemas"];
export type RegistryObject = Schemas["RegistryObjectView"];
export type RegistryVersion = Schemas["RegistryVersionView"];
export type RegistryKind = RegistryObject["kind"];
export const registryFamilies = {
  skill: { route: "skills", label: "员工技能", action: "skill:read" },
  workflow: {
    route: "workflow-definitions",
    label: "任务流程",
    action: "workflow_definition:read",
  },
  tool: { route: "tools", label: "工具", action: "tool:read" },
  connector: { route: "connectors", label: "连接器", action: "connector:read" },
} satisfies Record<RegistryKind, { route: string; label: string; action: string }>;

const base = (kind: RegistryKind) => `/api/v1/${registryFamilies[kind].route}`;

function checkObject(object: RegistryObject, tenant: string, kind: RegistryKind, id?: string) {
  if (object.tenant_id !== tenant || object.kind !== kind || (id && object.id !== id))
    throw new Error("能力对象与当前租户、类别或选择不一致，请重新查询");
}

function checkVersion(value: RegistryVersion, object: RegistryObject) {
  const snapshot = value.snapshot;
  if (
    snapshot.object_id !== object.id ||
    snapshot.kind !== object.kind ||
    snapshot.scope.tenant_id !== object.tenant_id ||
    (snapshot.scope.organization_id ?? null) !== object.organization_id ||
    (snapshot.scope.workspace_id ?? null) !== object.workspace_id
  )
    throw new Error("能力版本与所选对象或范围不一致，请重新查询");
}

export async function listRegistryObjects(tenant: string, kind: RegistryKind, cursor?: string) {
  const query = new URLSearchParams({ limit: "50" });
  if (cursor) query.set("cursor", cursor);
  const page = await request<Schemas["RegistryObjectList"]>(`${base(kind)}?${query}`);
  const ids = new Set<string>();
  for (const object of page.items) {
    checkObject(object, tenant, kind);
    if (ids.has(object.id)) throw new Error("能力列表包含重复对象，请重新查询");
    ids.add(object.id);
  }
  if (page.next_cursor && page.next_cursor === cursor)
    throw new Error("能力列表分页异常，请重新查询");
  return page;
}

export async function listRegistryVersions(tenant: string, kind: RegistryKind, id: string) {
  const path = `${base(kind)}/${encodeURIComponent(id)}`;
  const object = await request<RegistryObject>(path);
  checkObject(object, tenant, kind, id);
  const versions = await request<Schemas["RegistryVersionList"]>(`${path}/versions`);
  const numbers = new Set<number>();
  for (const value of versions.items) {
    checkVersion(value, object);
    if (numbers.has(value.snapshot.version))
      throw new Error("能力版本列表包含重复版本，请重新查询");
    numbers.add(value.snapshot.version);
  }
  return {
    object,
    versions: versions.items.sort((a, b) => b.snapshot.version - a.snapshot.version),
  };
}

export async function getRegistryVersion(object: RegistryObject, selected: RegistryVersion) {
  const value = await request<RegistryVersion>(
    `${base(object.kind)}/${encodeURIComponent(object.id)}/versions/${selected.snapshot.version}`,
  );
  checkVersion(value, object);
  if (value.snapshot.version !== selected.snapshot.version || value.checksum !== selected.checksum)
    throw new Error("能力固定版本与所选摘要不一致，请重新查询");
  return value;
}

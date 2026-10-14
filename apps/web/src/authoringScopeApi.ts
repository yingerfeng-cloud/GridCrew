import type { OrganizationList, WorkspaceList } from "@gridcrew/contracts";

import { request } from "./api";

async function scopes<T extends { id: string; tenant_id: string }>(path: string, tenant: string) {
  const items: T[] = [];
  const ids = new Set<string>(),
    cursors = new Set<string>();
  let cursor: string | undefined;
  for (let page = 0; page < 10; page++) {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const value = await request<{ items: T[]; next_cursor: string | null }>(`${path}?${query}`);
    for (const item of value.items) {
      if (item.tenant_id !== tenant || ids.has(item.id))
        throw new Error("归属选项的租户或对象身份不一致，请重新查询");
      ids.add(item.id);
      items.push(item);
    }
    if (!value.next_cursor) return { items, total: items.length, next_cursor: null };
    if (cursors.has(value.next_cursor)) throw new Error("归属选项分页异常，请重新查询");
    cursors.add(value.next_cursor);
    cursor = value.next_cursor;
  }
  throw new Error("归属选项超过本次载入上限，请缩小授权范围后重试");
}
export function listAuthoringOrganizations(tenant: string): Promise<OrganizationList> {
  return scopes<OrganizationList["items"][number]>("/api/v1/organizations", tenant);
}
export function listAuthoringWorkspaces(tenant: string): Promise<WorkspaceList> {
  return scopes<WorkspaceList["items"][number]>("/api/v1/workspaces", tenant);
}

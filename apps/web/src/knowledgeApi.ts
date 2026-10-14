import type { components } from "@gridcrew/contracts";

import { request } from "./api";

type Schemas = components["schemas"];
export type Knowledge = Schemas["KnowledgeSnapshotView"];
export type SourceReference = Schemas["KnowledgeSourceReference"];
export type KnowledgeCreate = Schemas["CreateKnowledgeSnapshotRequest"];
export type KnowledgeScope = Schemas["AssetScopeContract"];
export type SourceChoice = {
  key: string;
  label: string;
  scope: KnowledgeScope;
  reference: SourceReference;
};
const base = "/api/v1/knowledge-snapshots";
export function sourceAllowed(target: KnowledgeScope, source: KnowledgeScope) {
  return (
    target.tenant_id === source.tenant_id &&
    (!source.organization_id || source.organization_id === target.organization_id) &&
    (!source.workspace_id || source.workspace_id === target.workspace_id)
  );
}
export function sourceIdentity(source: SourceReference) {
  return `${source.kind}:${source.artifact_id ?? source.evidence_id}:${source.artifact_version ?? ""}`;
}
function checkKnowledge(value: Knowledge, tenant: string, id?: string) {
  const snapshot = value.snapshot;
  if (
    value.tenant_id !== tenant ||
    (id && value.id !== id) ||
    snapshot.object_id !== value.id ||
    snapshot.kind !== "knowledge_snapshot" ||
    snapshot.scope.tenant_id !== tenant ||
    (snapshot.scope.organization_id ?? null) !== value.organization_id ||
    (snapshot.scope.workspace_id ?? null) !== value.workspace_id ||
    !Number.isSafeInteger(snapshot.version) ||
    snapshot.version < 1 ||
    !/^[a-f0-9]{64}$/.test(value.checksum)
  )
    throw new Error("知识快照与当前租户、对象或范围不一致，请重新查询");
}
export async function listKnowledge(tenant: string, cursor?: string) {
  const query = new URLSearchParams({ limit: "50" });
  if (cursor) query.set("cursor", cursor);
  const value = await request<Schemas["KnowledgeSnapshotList"]>(`${base}?${query}`);
  for (const item of value.items) checkKnowledge(item, tenant);
  if (
    new Set(value.items.map((item) => item.id)).size !== value.items.length ||
    (value.next_cursor && value.next_cursor === cursor)
  )
    throw new Error("知识快照列表重复或分页异常，请重新查询");
  return value;
}
export async function getKnowledge(
  tenant: string,
  id: string,
  expected?: { checksum: string; version: number },
) {
  const value = await request<Knowledge>(`${base}/${encodeURIComponent(id)}`);
  checkKnowledge(value, tenant, id);
  if (
    expected &&
    (value.checksum !== expected.checksum || value.snapshot.version !== expected.version)
  )
    throw new Error("知识快照固定版本或摘要已不匹配，请刷新列表");
  return value;
}
async function collection<T extends { id: string; tenant_id: string }>(
  path: string,
  tenant: string,
): Promise<T[]> {
  const items: T[] = [],
    ids = new Set<string>(),
    cursors = new Set<string>();
  let cursor: string | undefined;
  for (let page = 0; page < 10; page++) {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const value = await request<{ items: T[]; next_cursor: string | null }>(`${path}?${query}`);
    for (const item of value.items) {
      if (item.tenant_id !== tenant || ids.has(item.id))
        throw new Error("知识来源列表的租户或对象身份不一致");
      ids.add(item.id);
      items.push(item);
    }
    if (!value.next_cursor) return items;
    if (cursors.has(value.next_cursor)) throw new Error("知识来源分页异常，请重新查询");
    cursors.add(value.next_cursor);
    cursor = value.next_cursor;
  }
  throw new Error("知识来源超过本次载入上限，请缩小授权范围后重试");
}
function scopeOf(value: {
  tenant_id: string;
  organization_id: string | null;
  workspace_id: string | null;
}): KnowledgeScope {
  if (value.workspace_id && !value.organization_id) throw new Error("知识来源的组织和空间不一致");
  return {
    tenant_id: value.tenant_id,
    organization_id: value.organization_id,
    workspace_id: value.workspace_id,
  };
}
export async function knowledgeSourceChoices(
  tenant: string,
  kinds: ("artifact" | "evidence")[],
): Promise<SourceChoice[]> {
  const groups = await Promise.all(
    kinds.map(async (kind) => {
      const result: SourceChoice[] = [];
      if (kind === "artifact") {
        const artifacts = await collection<Schemas["ArtifactView"]>("/api/v1/artifacts", tenant);
        for (const item of artifacts.filter((item) => item.status === "active")) {
          const parent = await request<Schemas["ArtifactView"]>(
            `/api/v1/artifacts/${encodeURIComponent(item.id)}`,
          );
          if (parent.id !== item.id || parent.tenant_id !== tenant)
            throw new Error("成果来源与当前租户或选择不一致");
          if (parent.status !== "active") continue;
          const versions = await request<Schemas["ArtifactVersionList"]>(
            `/api/v1/artifacts/${encodeURIComponent(item.id)}/versions`,
          );
          const numbers = new Set<number>();
          for (const version of versions.items) {
            if (
              version.artifact_id !== parent.id ||
              !Number.isSafeInteger(version.version) ||
              version.version < 1 ||
              numbers.has(version.version) ||
              !/^[a-f0-9]{64}$/.test(version.checksum)
            )
              throw new Error("成果来源固定版本或摘要不一致");
            numbers.add(version.version);
            if (version.storage_status !== "available" || version.scan_status !== "clean") continue;
            result.push({
              key: `artifact:${item.id}:${version.version}`,
              label: `成果 · ${parent.title} · 版本 ${version.version}`,
              scope: scopeOf(parent),
              reference: {
                item_key: "source",
                kind,
                artifact_id: parent.id,
                artifact_version: version.version,
                evidence_id: null,
                checksum: version.checksum,
                read_purpose: "assembly_reference",
              },
            });
          }
        }
      } else {
        const items = await collection<Schemas["EvidenceView"]>("/api/v1/evidence", tenant);
        for (const item of items.filter((item) => item.verification_status === "verified")) {
          const value = await request<Schemas["EvidenceView"]>(
            `/api/v1/evidence/${encodeURIComponent(item.id)}`,
          );
          if (
            value.id !== item.id ||
            value.tenant_id !== tenant ||
            !/^[a-f0-9]{64}$/.test(value.checksum)
          )
            throw new Error("证据来源与当前租户或选择不一致");
          if (value.verification_status !== "verified") continue;
          result.push({
            key: `evidence:${value.id}:`,
            label: `证据 · ${value.source_kind} · ${value.source} · ${value.id}`,
            scope: scopeOf(value),
            reference: {
              item_key: "source",
              kind,
              artifact_id: null,
              artifact_version: null,
              evidence_id: value.id,
              checksum: value.checksum,
              read_purpose: "assembly_reference",
            },
          });
        }
      }
      return result;
    }),
  );
  return groups.flat();
}
export async function createKnowledge(
  tenant: string,
  payload: KnowledgeCreate,
  csrf: string,
  operation: string,
) {
  const value = await request<Knowledge>(base, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrf,
      "Idempotency-Key": operation,
    },
    body: JSON.stringify(payload),
  });
  checkKnowledge(value, tenant);
  const meta = payload.metadata;
  if (
    value.business_key !== meta.business_key ||
    value.owner_principal_id !== meta.owner_principal_id ||
    value.organization_id !== (meta.organization_id ?? null) ||
    value.workspace_id !== (meta.workspace_id ?? null) ||
    value.snapshot.definition.name !== meta.name ||
    value.snapshot.version !== 1 ||
    value.snapshot.definition.items.length !== payload.sources.length
  )
    throw new Error("知识保存回执与原请求不一致，请核对后重试同一操作");
  for (const source of payload.sources) {
    const stored = value.snapshot.definition.items.find(
      (item) => item.item_key === source.item_key,
    );
    if (
      !stored ||
      sourceIdentity(stored) !== sourceIdentity(source) ||
      stored.checksum !== source.checksum ||
      stored.read_purpose !== source.read_purpose ||
      !Number.isFinite(Date.parse(stored.data_time))
    )
      throw new Error("知识保存回执的固定来源与原请求不一致，请核对后重试同一操作");
  }
  return value;
}

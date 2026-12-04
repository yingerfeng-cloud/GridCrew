import type { components } from "@gridcrew/contracts";

import { request } from "./api";
import { sourceEnvironments } from "./sourceRegistrationApi";

type Schemas = components["schemas"];
export type SuitePolicy = { label: string; reference: Schemas["AssetVersionContract"] };

async function policyVersions(
  kind: "model_policy" | "autonomy_policy",
  workspace: Schemas["WorkspaceView"],
): Promise<SuitePolicy[]> {
  const route = kind === "model_policy" ? "model-policies" : "autonomy-policies";
  const result: SuitePolicy[] = [];
  let cursor: string | null = null;
  const seen = new Set<string>();
  for (let page = 0; page < 50; page++) {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const objects = await request<Schemas["RuntimePolicyObjectList"]>(`/api/v1/${route}?${query}`);
    for (const item of objects.items) {
      if (
        item.tenant_id !== workspace.tenant_id ||
        item.status !== "active" ||
        (item.organization_id && item.organization_id !== workspace.organization_id) ||
        (item.workspace_id && item.workspace_id !== workspace.id)
      )
        continue;
      const versions = await request<Schemas["RuntimePolicyVersionList"]>(
        `/api/v1/${route}/${item.id}/versions`,
      );
      for (const value of versions.items) {
        const s = value.snapshot;
        if (
          s.kind !== kind ||
          s.object_id !== item.id ||
          s.scope.tenant_id !== workspace.tenant_id ||
          (s.scope.organization_id && s.scope.organization_id !== workspace.organization_id) ||
          (s.scope.workspace_id && s.scope.workspace_id !== workspace.id)
        )
          continue;
        result.push({
          label: `${s.definition.name} · 版本 ${s.version}`,
          reference: {
            kind,
            object_id: s.object_id,
            scope: s.scope,
            version: s.version,
            checksum: value.checksum,
            schema_version: 1,
          },
        });
      }
    }
    cursor = objects.next_cursor;
    if (!cursor) return result;
    if (seen.has(cursor)) throw new Error("套件策略列表分页异常");
    seen.add(cursor);
  }
  throw new Error("套件策略列表超过载入上限");
}

export async function suiteOptions(workspace: Schemas["WorkspaceView"]) {
  const [models, autonomy, environments] = await Promise.all([
    policyVersions("model_policy", workspace),
    policyVersions("autonomy_policy", workspace),
    sourceEnvironments(workspace),
  ]);
  const fixedEnvironments = (
    await Promise.all(
      environments.map(async (environment) => {
        const versions = [];
        for (
          let version = environment.current_version;
          version > Math.max(0, environment.current_version - 100);
          version--
        ) {
          const fixed = await request<Schemas["ConnectorEnvironmentView"]>(
            `/api/v1/connector-environment-bindings/${environment.id}/versions/${version}`,
          );
          if (
            fixed.id !== environment.id ||
            fixed.reference.object_id !== environment.id ||
            fixed.reference.version !== version ||
            fixed.tenant_id !== workspace.tenant_id ||
            fixed.reference.scope.tenant_id !== workspace.tenant_id ||
            (fixed.reference.scope.organization_id &&
              fixed.reference.scope.organization_id !== workspace.organization_id) ||
            (fixed.reference.scope.workspace_id &&
              fixed.reference.scope.workspace_id !== workspace.id)
          )
            throw new Error("固定环境版本与当前空间不匹配");
          versions.push(fixed);
        }
        return versions;
      }),
    )
  ).flat();
  return { models, autonomy, environments: fixedEnvironments };
}

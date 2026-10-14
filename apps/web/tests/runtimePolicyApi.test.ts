import { afterEach, expect, it, vi } from "vitest";

import {
  appendRuntimePolicy,
  createRuntimePolicy,
  dataScopePermissionChoices,
  listRuntimePolicies,
  runtimePolicyHistory,
  runtimePolicyVersion,
  type PolicyKind,
} from "../src/runtimePolicyApi";
import { policyObject, policyVersion } from "./fixtures/runtime-policies";
import { newPolicyDefinition } from "../src/runtimePolicyForm";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());
it.each([
  ["model_policy", "model-policies"],
  ["autonomy_policy", "autonomy-policies"],
  ["memory_policy", "memory-policies"],
  ["data_scope_policy", "data-scope-policies"],
  ["prompt", "prompt-templates"],
] as [PolicyKind, string][])(
  "reads %s using its actual authenticated route and cursor",
  async (kind, route) => {
    const fetch = vi
      .fn()
      .mockResolvedValue(json({ items: [policyObject(kind)], total: 1, next_cursor: null }));
    vi.stubGlobal("fetch", fetch);
    await listRuntimePolicies("software-tenant", kind, "next/+");
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining(`/api/v1/${route}?limit=50&cursor=next%2F%2B`),
      expect.objectContaining({ credentials: "include" }),
    );
  },
);
it.each(["tenant", "kind", "cursor"])("rejects a list with inconsistent %s", async (mutation) => {
  const object = {
    ...policyObject(),
    tenant_id: mutation === "tenant" ? "other" : "software-tenant",
    kind: mutation === "kind" ? "prompt" : "memory_policy",
  };
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        json({ items: [object], total: 1, next_cursor: mutation === "cursor" ? "same" : null }),
      ),
  );
  await expect(listRuntimePolicies("software-tenant", "memory_policy", "same")).rejects.toThrow(
    "重新查询",
  );
});
it("reauthorizes the object before reading its fixed historical versions", async () => {
  const object = policyObject(),
    version = policyVersion(object);
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(json(object))
    .mockResolvedValueOnce(json({ items: [version], total: 1 }));
  vi.stubGlobal("fetch", fetch);
  expect((await runtimePolicyHistory(object.tenant_id, object.kind, object.id)).versions).toEqual([
    version,
  ]);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    expect.stringContaining(`/${object.id}`),
    expect.stringContaining(`/${object.id}/versions`),
  ]);
});
it("refuses a fixed policy response from another scope or checksum", async () => {
  const object = policyObject(),
    version = policyVersion(object);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ ...version, checksum: "f".repeat(64) })));
  await expect(runtimePolicyVersion(object, version)).rejects.toThrow("摘要");
});
it("creates scoped self-owned metadata with explicit CSRF and idempotency", async () => {
  const object = policyObject();
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(object));
  vi.stubGlobal("fetch", fetch);
  await createRuntimePolicy(
    object.kind,
    object.tenant_id,
    {
      business_key: object.business_key,
      name: object.name,
      owner_principal_id: object.owner_principal_id,
      reason: "合成配置",
    },
    "software-csrf",
    "create-stable",
  );
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: "POST",
    headers: { "X-CSRF-Token": "software-csrf", "Idempotency-Key": "create-stable" },
  });
});
it("appends the original revision and exact typed body without an execution flag", async () => {
  const object = policyObject(),
    version = policyVersion(object);
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json({ ...version, snapshot: { ...version.snapshot, version: 3 } }));
  vi.stubGlobal("fetch", fetch);
  await appendRuntimePolicy(
    object,
    version.snapshot.definition,
    "合成配置",
    "software-csrf",
    "version-stable",
  );
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: "POST",
    headers: { "If-Match": '"4"', "Idempotency-Key": "version-stable" },
    body: JSON.stringify({
      expected_current_version: 2,
      definition: version.snapshot.definition,
      reason: "合成配置",
    }),
  });
});
it.each(["scope", "body"])("refuses an append receipt with mismatched %s", async (mutation) => {
  const object = policyObject(),
    version = policyVersion(object);
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        ...version,
        snapshot: {
          ...version.snapshot,
          version: 3,
          scope: { tenant_id: mutation === "scope" ? "other" : object.tenant_id },
          definition: {
            ...version.snapshot.definition,
            name: mutation === "body" ? "changed" : version.snapshot.definition.name,
          },
        },
      }),
    ),
  );
  await expect(
    appendRuntimePolicy(object, version.snapshot.definition, "说明", "software-csrf", "stable"),
  ).rejects.toThrow("不一致");
});
it("loads historical permission versions with canonical tenant-only scope", async () => {
  const policy = {
    id: "permission",
    tenant_id: "software-tenant",
    business_key: "rule",
    current_version: 2,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        json(
          url.includes("permission-policies?")
            ? { items: [policy], total: 1, next_cursor: null }
            : url.endsWith("/versions")
              ? {
                  items: [
                    {
                      policy_id: policy.id,
                      version: 1,
                      effect: "allow",
                      actions: ["artifact:read"],
                      conditions: {},
                      schema_version: 1,
                      checksum: "a".repeat(64),
                    },
                  ],
                  total: 1,
                }
              : policy,
        ),
      ),
    ),
  );
  expect((await dataScopePermissionChoices(policy.tenant_id))[0]?.reference).toMatchObject({
    version: 1,
    scope: { tenant_id: policy.tenant_id, organization_id: null, workspace_id: null },
  });
});

it("accepts a complete data-scope receipt regardless of property order", async () => {
  const object = policyObject("data_scope_policy");
  const definition = newPolicyDefinition("data_scope_policy", "Scope");
  if (definition.kind !== "data_scope_policy") throw new Error("fixture kind");
  const value = {
    ...definition,
    permission_policies: [
      {
        kind: "permission_policy" as const,
        object_id: "rule",
        version: 1,
        checksum: "b".repeat(64),
        schema_version: 1,
        scope: { tenant_id: object.tenant_id, organization_id: null, workspace_id: null },
      },
    ],
  };
  const response = policyVersion(object, value);
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        ...response,
        snapshot: {
          ...response.snapshot,
          version: 3,
          definition: {
            permission_policies: value.permission_policies,
            workspace_ids: [],
            classification: value.classification,
            kind: value.kind,
            name: value.name,
            schema_version: 1,
          },
        },
      }),
    ),
  );
  await expect(
    appendRuntimePolicy(object, value, "固定引用", "software-csrf", "stable"),
  ).resolves.toMatchObject({ snapshot: { version: 3 } });
});

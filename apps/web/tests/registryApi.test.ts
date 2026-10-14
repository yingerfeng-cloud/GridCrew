import type { components } from "@gridcrew/contracts";
import { afterEach, expect, it, vi } from "vitest";

import {
  getRegistryVersion,
  listRegistryObjects,
  listRegistryVersions,
  type RegistryKind,
} from "../src/registryApi";

type Schemas = components["schemas"];
// Structural HTTP fixtures only; no registered asset or native browser claim.
export const object: Schemas["RegistryObjectView"] = {
  kind: "skill",
  id: "software-skill",
  tenant_id: "software-tenant",
  organization_id: null,
  workspace_id: null,
  owner_principal_id: "software-owner",
  business_key: "software.check",
  name: "文件核验",
  status: "active",
  revision: 2,
  current_version: 2,
};
export const version: Schemas["RegistryVersionView"] = {
  checksum: "a".repeat(64),
  snapshot: {
    kind: "skill",
    object_id: object.id,
    version: 1,
    scope: { tenant_id: object.tenant_id },
    definition: {
      name: "历史文件核验",
      schema_version: 1,
      binding_id: "software.check.v1",
      implementation_digest: "b".repeat(64),
      input_schema_checksum: "c".repeat(64),
      output_schema_checksum: "d".repeat(64),
      input_schema: { type: "object" },
      output_schema: { type: "object" },
      workflow_type: null,
      workflow_build_id: null,
      workflow_contract_version: null,
      dependencies: [],
      details: {
        summary: "读取并核验合成资料",
        responsibilities: ["核验文件字节"],
        forbidden_actions: ["改写源文件"],
        required_actions: ["artifact:read"],
        risk_level: "medium",
        maximum_autonomy: "L1",
        timeout_seconds: 30,
      },
    },
  },
};
const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());

it.each([
  ["skill", "skills"],
  ["workflow", "workflow-definitions"],
  ["tool", "tools"],
  ["connector", "connectors"],
] as [RegistryKind, string][])(
  "uses the authenticated read-only %s route and encoded cursor",
  async (kind, route) => {
    const fetch = vi
      .fn()
      .mockResolvedValue(json({ items: [{ ...object, kind }], total: 1, next_cursor: null }));
    vi.stubGlobal("fetch", fetch);
    await listRegistryObjects(object.tenant_id, kind, "next/+cursor");
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining(`/api/v1/${route}?limit=50&cursor=next%2F%2Bcursor`),
      expect.objectContaining({ credentials: "include" }),
    );
    expect(fetch.mock.calls[0]?.[1]).not.toHaveProperty("method");
  },
);

it.each(["tenant", "kind", "duplicate", "cursor"])(
  "rejects inconsistent %s in list responses",
  async (mutation) => {
    const item = {
      ...object,
      tenant_id: mutation === "tenant" ? "other" : object.tenant_id,
      kind: mutation === "kind" ? "tool" : "skill",
    };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        json({
          items: mutation === "duplicate" ? [item, item] : [item],
          total: 1,
          next_cursor: mutation === "cursor" ? "same" : null,
        }),
      ),
    );
    await expect(listRegistryObjects(object.tenant_id, "skill", "same")).rejects.toThrow(
      "重新查询",
    );
  },
);

it("reauthorizes metadata before reading historical versions", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(json(object))
    .mockResolvedValueOnce(json({ items: [version], total: 1 }));
  vi.stubGlobal("fetch", fetch);
  const result = await listRegistryVersions(object.tenant_id, "skill", object.id);
  expect(result.versions[0]?.snapshot.version).toBe(1);
  expect(fetch.mock.calls.map((call) => call[0])).toEqual([
    expect.stringContaining(`/skills/${object.id}`),
    expect.stringContaining(`/skills/${object.id}/versions`),
  ]);
});

it.each(["object", "scope", "duplicate"])(
  "rejects mismatched %s in version lists",
  async (mutation) => {
    const value = {
      ...version,
      snapshot: {
        ...version.snapshot,
        object_id: mutation === "object" ? "other" : object.id,
        scope: { tenant_id: mutation === "scope" ? "other" : object.tenant_id },
      },
    };
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(json(object))
        .mockResolvedValueOnce(
          json({ items: mutation === "duplicate" ? [value, value] : [value], total: 1 }),
        ),
    );
    await expect(listRegistryVersions(object.tenant_id, "skill", object.id)).rejects.toThrow(
      "重新查询",
    );
  },
);

it.each(["checksum", "version"])("rejects fixed detail with a changed %s", async (mutation) => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        ...version,
        checksum: mutation === "checksum" ? "f".repeat(64) : version.checksum,
        snapshot: { ...version.snapshot, version: mutation === "version" ? 2 : 1 },
      }),
    ),
  );
  await expect(getRegistryVersion(object, version)).rejects.toThrow("所选摘要不一致");
});

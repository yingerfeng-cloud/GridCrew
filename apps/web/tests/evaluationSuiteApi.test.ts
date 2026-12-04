import { afterEach, expect, it, vi } from "vitest";

import { suiteOptions } from "../src/evaluationSuiteApi";

const workspace = {
  id: "workspace",
  tenant_id: "tenant",
  organization_id: "org",
  business_key: "fixture",
  name: "Fixture",
  status: "active" as const,
  version: 1,
};
const scope = { tenant_id: "tenant", organization_id: "org", workspace_id: "workspace" };
const reference = {
  kind: "connector_environment",
  object_id: "env",
  scope,
  version: 2,
  checksum: "a".repeat(64),
};
const environment = {
  id: "env",
  tenant_id: "tenant",
  organization_id: "org",
  workspace_id: "workspace",
  status: "active",
  current_version: 2,
  reference,
  connector: { reference: { ...reference, kind: "connector" } },
};
const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());

it("offers exact historical environment versions instead of silently using current", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      if (url.includes("/connector-environment-bindings?"))
        return json({ items: [environment], next_cursor: null });
      if (url.endsWith("/env/versions/2")) return json(environment);
      if (url.endsWith("/env/versions/1"))
        return json({
          ...environment,
          reference: { ...reference, version: 1, checksum: "b".repeat(64) },
        });
      return json({ items: [], next_cursor: null });
    }),
  );
  const options = await suiteOptions(workspace);
  expect(options.environments.map((v) => [v.reference.version, v.reference.checksum])).toEqual([
    [2, "a".repeat(64)],
    [1, "b".repeat(64)],
  ]);
});

it("rejects a historical environment response from another workspace", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      if (url.includes("/connector-environment-bindings?"))
        return json({ items: [environment], next_cursor: null });
      if (url.includes("/env/versions/"))
        return json({
          ...environment,
          reference: { ...reference, scope: { ...scope, workspace_id: "other" } },
        });
      return json({ items: [], next_cursor: null });
    }),
  );
  await expect(suiteOptions(workspace)).rejects.toThrow("固定环境版本与当前空间不匹配");
});

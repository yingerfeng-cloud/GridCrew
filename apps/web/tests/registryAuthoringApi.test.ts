import { afterEach, expect, it, vi } from "vitest";

import {
  createRegistryObject,
  createRegistryVersion,
  registryDependencyChoices,
  registryImplementations,
} from "../src/registryAuthoringApi";
import { governance, implementation, object, version } from "./fixtures/registry-authoring";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());

it("loads installed implementations for the explicit target scope", async () => {
  const scope = {
    tenant_id: object.tenant_id,
    organization_id: "software-org",
    workspace_id: "software-space",
  };
  const fetch = vi.fn().mockResolvedValue(json({ scope, items: [implementation], total: 1 }));
  vi.stubGlobal("fetch", fetch);
  await registryImplementations("tool", scope);
  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining(
      "/tools/implementations?organization_id=software-org&workspace_id=software-space",
    ),
    expect.objectContaining({ credentials: "include" }),
  );
});

it.each(["scope", "kind", "availability"])(
  "rejects an implementation response with mismatched %s",
  async (change) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        json({
          scope: { tenant_id: change === "scope" ? "other" : object.tenant_id },
          items: [
            {
              ...implementation,
              kind: change === "kind" ? "skill" : "tool",
              availability: change === "availability" ? "verified" : implementation.availability,
            },
          ],
          total: 1,
        }),
      ),
    );
    await expect(registryImplementations("tool", { tenant_id: object.tenant_id })).rejects.toThrow(
      "不一致",
    );
  },
);

it("creates metadata with CSRF and a stable operation identity", async () => {
  const payload = {
    business_key: object.business_key,
    name: object.name,
    owner_principal_id: object.owner_principal_id,
    reason: "软件测试",
  };
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(object));
  vi.stubGlobal("fetch", fetch);
  await createRegistryObject("tool", object.tenant_id, payload, "software-csrf", "stable-create");
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: "POST",
    headers: { "X-CSRF-Token": "software-csrf", "Idempotency-Key": "stable-create" },
    body: JSON.stringify(payload),
  });
});

it("rejects a created object from another scope instead of opening its editor", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ ...object, organization_id: "other" })));
  await expect(
    createRegistryObject(
      "tool",
      object.tenant_id,
      {
        business_key: object.business_key,
        name: object.name,
        owner_principal_id: object.owner_principal_id,
        reason: "软件测试",
      },
      "software-csrf",
      "stable-create",
    ),
  ).rejects.toThrow("回执");
});

it("pins the current revision/version, exact server schemas and stable operation on append", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(version));
  vi.stubGlobal("fetch", fetch);
  await createRegistryVersion(
    object,
    implementation,
    object.name,
    governance,
    [],
    "修改说明",
    "software-csrf",
    "stable-version",
  );
  const init = fetch.mock.calls[0]?.[1];
  expect(init).toMatchObject({
    method: "POST",
    headers: {
      "If-Match": '"4"',
      "Idempotency-Key": "stable-version",
      "X-CSRF-Token": "software-csrf",
    },
  });
  const body = init?.body;
  if (typeof body !== "string") throw new Error("Expected a JSON request body");
  expect(JSON.parse(body) as unknown).toMatchObject({
    expected_current_version: 2,
    binding_id: implementation.binding_id,
    schemas: implementation.schemas,
    dependencies: [],
  });
});

it.each(["scope", "version", "implementation"])(
  "rejects inconsistent %s in version receipts",
  async (change) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        json({
          ...version,
          snapshot: {
            ...version.snapshot,
            version: change === "version" ? 7 : 3,
            scope: { tenant_id: change === "scope" ? "other" : object.tenant_id },
            definition: {
              ...version.snapshot.definition,
              implementation_digest:
                change === "implementation" ? "f".repeat(64) : implementation.implementation_digest,
            },
          },
        }),
      ),
    );
    await expect(
      createRegistryVersion(
        object,
        implementation,
        object.name,
        governance,
        [],
        "修改说明",
        "software-csrf",
        "stable-version",
      ),
    ).rejects.toThrow("回执");
  },
);

it("blocks missing required dependencies before attempting a write", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  await expect(
    createRegistryVersion(
      object,
      {
        ...implementation,
        required_bindings: [{ kind: "connector", binding_id: "software.connector.v1" }],
      },
      object.name,
      governance,
      [],
      "修改说明",
      "software-csrf",
      "stable-version",
    ),
  ).rejects.toThrow("完整");
  expect(fetch).not.toHaveBeenCalled();
});

it("offers only active dependencies from the same or broader scope with the required binding", async () => {
  const connector = { ...object, id: "software-connector", kind: "connector", current_version: 1 };
  const child = {
    ...version,
    snapshot: {
      ...version.snapshot,
      kind: "connector",
      object_id: connector.id,
      version: 1,
      definition: { ...version.snapshot.definition, binding_id: "software.connector.v1" },
    },
  };
  const fetch = vi.fn((url: string) => {
    if (url.includes("connectors?"))
      return Promise.resolve(
        json({
          items: [
            connector,
            { ...connector, id: "narrower", organization_id: "other" },
            { ...connector, id: "disabled", status: "disabled" },
          ],
          total: 3,
          next_cursor: null,
        }),
      );
    if (url.endsWith("/versions"))
      return Promise.resolve(
        json({
          items: [
            child,
            {
              ...child,
              snapshot: {
                ...child.snapshot,
                version: 2,
                definition: { ...child.snapshot.definition, binding_id: "software.wrong.v1" },
              },
            },
          ],
          total: 2,
        }),
      );
    return Promise.resolve(json(connector));
  });
  vi.stubGlobal("fetch", fetch);
  const result = await registryDependencyChoices(object, {
    ...implementation,
    required_bindings: [{ kind: "connector", binding_id: "software.connector.v1" }],
  });
  expect(
    result["connector:software.connector.v1"]?.map(
      (choice) => choice.dependency.reference.object_id,
    ),
  ).toEqual([connector.id]);
  expect(fetch.mock.calls.some((call) => call[0].includes("narrower/"))).toBe(false);
});

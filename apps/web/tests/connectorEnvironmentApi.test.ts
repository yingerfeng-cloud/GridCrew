import { afterEach, expect, it, vi } from "vitest";
import {
  connectorTargetChoices,
  environmentConnectorChoices,
  createConnectorEnvironment,
  getConnectorEnvironment,
  listConnectorEnvironments,
  reviseConnectorEnvironment,
} from "../src/connectorEnvironmentApi";
import {
  connector,
  environment,
  payload,
  scope,
  target,
  publicationScope,
  publicationConnector,
  publicationTarget,
  publicationEnvironment,
  publicationPayload,
} from "./fixtures/connector-environments";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());

it("reads exact isolated publication metadata without treating configuration as execution", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(json({ scope: publicationScope, items: [publicationTarget], total: 1 }))
    .mockResolvedValueOnce(json(publicationEnvironment));
  vi.stubGlobal("fetch", fetch);
  expect(await connectorTargetChoices(publicationScope)).toEqual([publicationTarget]);
  expect(
    await getConnectorEnvironment(publicationScope.tenant_id, publicationEnvironment.id),
  ).toEqual(publicationEnvironment);
  expect(fetch.mock.calls.every((call) => !call[1]?.method || call[1].method === "GET")).toBe(true);
});

it("accepts an organization publication target for separately isolated Task workspaces", async () => {
  const organizationScope = { ...publicationScope, workspace_id: null };
  const organizationTarget = { ...publicationTarget, scope: organizationScope };
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(json({ scope: organizationScope, items: [organizationTarget], total: 1 })),
  );
  expect(await connectorTargetChoices(organizationScope)).toEqual([organizationTarget]);
});

it.each(["binding", "profile", "credential", "organization"])(
  "rejects incompatible publication target %s",
  async (change) => {
    const changed = {
      ...publicationTarget,
      binding_id: change === "binding" ? target.binding_id : publicationTarget.binding_id,
      protocol_profile:
        change === "profile" ? target.protocol_profile : publicationTarget.protocol_profile,
      credential_reference_configured: change === "credential" ? false : true,
      scope: change === "organization" ? scope : publicationScope,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(json({ scope: publicationScope, items: [changed], total: 1 })),
    );
    await expect(connectorTargetChoices(publicationScope)).rejects.toThrow("不一致");
  },
);

it("creates publication environment metadata with the reviewed profile and pinned connector", async () => {
  const created = {
    ...publicationEnvironment,
    business_key: publicationPayload.metadata.business_key,
    current_version: 1,
    reference: { ...publicationEnvironment.reference, version: 1 },
  };
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(created));
  vi.stubGlobal("fetch", fetch);
  expect(
    await createConnectorEnvironment(
      publicationScope.tenant_id,
      publicationPayload,
      publicationTarget,
      "software-csrf",
      "publication-create",
    ),
  ).toEqual(created);
  expect(fetch.mock.calls[0]?.[1]?.body).toBe(JSON.stringify(publicationPayload));
  expect(JSON.stringify(publicationPayload)).not.toMatch(/endpoint|credential|approved/);
});

it("rejects a publication response relabeled as read-only", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        json({ ...publicationEnvironment, protocol_profile: target.protocol_profile }),
      ),
  );
  await expect(
    getConnectorEnvironment(publicationScope.tenant_id, publicationEnvironment.id),
  ).rejects.toThrow("不一致");
});

it("refuses a mismatched reviewed publication profile before submitting a revision", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  await expect(
    reviseConnectorEnvironment(
      publicationEnvironment,
      publicationConnector.dependency,
      { ...publicationTarget, protocol_profile: target.protocol_profile },
      "配置",
      "software-csrf",
      "wrong-profile",
    ),
  ).rejects.toThrow("不一致");
  expect(fetch).not.toHaveBeenCalled();
});
it("uses authenticated safe target discovery at the explicit scope", async () => {
  const scoped = { ...scope, organization_id: "org", workspace_id: "space" };
  const fetch = vi.fn().mockResolvedValue(json({ scope: scoped, items: [target], total: 1 }));
  vi.stubGlobal("fetch", fetch);
  await connectorTargetChoices(scoped);
  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining("/targets?organization_id=org&workspace_id=space"),
    expect.objectContaining({ credentials: "include" }),
  );
});
it.each(["scope", "availability"])("rejects a mismatched target %s", async (change) => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        scope,
        items: [
          {
            ...target,
            scope: { ...scope, tenant_id: change === "scope" ? "other" : scope.tenant_id },
            availability: change === "availability" ? "healthy" : target.availability,
          },
        ],
        total: 1,
      }),
    ),
  );
  await expect(connectorTargetChoices(scope)).rejects.toThrow("不一致");
});
it("reads paged current environments and exact historical versions independently", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(json({ items: [environment], total: 1, next_cursor: null }))
    .mockResolvedValueOnce(
      json({ ...environment, reference: { ...environment.reference, version: 1 } }),
    );
  vi.stubGlobal("fetch", fetch);
  await listConnectorEnvironments(scope.tenant_id, "next/+");
  expect(
    (await getConnectorEnvironment(scope.tenant_id, environment.id, 1)).reference.version,
  ).toBe(1);
  expect(fetch.mock.calls[0]?.[0]).toContain("cursor=next%2F%2B");
  expect(fetch.mock.calls[1]?.[0]).toContain(`/versions/1`);
});
it.each(["tenant", "version"])("rejects a historical response with changed %s", async (change) => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        json({ ...environment, tenant_id: change === "tenant" ? "other" : scope.tenant_id }),
      ),
  );
  await expect(getConnectorEnvironment(scope.tenant_id, environment.id, 1)).rejects.toThrow(
    "不一致",
  );
});
it("creates the single admitted connector/target binding with CSRF/idempotency only", async () => {
  const created = {
    ...environment,
    current_version: 1,
    reference: { ...environment.reference, version: 1 },
  };
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(created));
  vi.stubGlobal("fetch", fetch);
  await createConnectorEnvironment(
    scope.tenant_id,
    payload,
    target,
    "software-csrf",
    "stable-create",
  );
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: "POST",
    headers: { "X-CSRF-Token": "software-csrf", "Idempotency-Key": "stable-create" },
    body: JSON.stringify(payload),
  });
  expect(JSON.stringify(payload)).not.toContain("endpoint");
  expect(JSON.stringify(payload)).not.toContain("credential");
});
it("preserves CAS and accepts an original revision receipt after the pointer advanced", async () => {
  const returned = {
    ...environment,
    current_version: 4,
    reference: { ...environment.reference, version: 3 },
  };
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(returned));
  vi.stubGlobal("fetch", fetch);
  const result = await reviseConnectorEnvironment(
    environment,
    connector.dependency,
    target,
    "修订",
    "software-csrf",
    "stable-revision",
  );
  expect(result.reference.version).toBe(3);
  expect(result.current_version).toBe(4);
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    headers: { "If-Match": '"3"', "Idempotency-Key": "stable-revision" },
    body: JSON.stringify({
      expected_current_version: 2,
      connector: connector.dependency,
      target_key: target.target_key,
      reason: "修订",
    }),
  });
});
it("rejects a saved target digest different from the reviewed catalog entry", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        ...environment,
        current_version: 3,
        reference: { ...environment.reference, version: 3 },
        target_checksum: "9".repeat(64),
      }),
    ),
  );
  await expect(
    reviseConnectorEnvironment(
      environment,
      connector.dependency,
      target,
      "修订",
      "software-csrf",
      "stable",
    ),
  ).rejects.toThrow("回执");
});
it("blocks a mismatched profile before submitting metadata", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  await expect(
    createConnectorEnvironment(
      scope.tenant_id,
      { ...payload, target_key: "unreviewed" },
      target,
      "software-csrf",
      "stable",
    ),
  ).rejects.toThrow("不一致");
  expect(fetch).not.toHaveBeenCalled();
});

it("accepts the original create receipt after later environment revisions", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        ...environment,
        current_version: 4,
        reference: { ...environment.reference, version: 1 },
      }),
    ),
  );
  await expect(
    createConnectorEnvironment(scope.tenant_id, payload, target, "software-csrf", "stable"),
  ).resolves.toMatchObject({ reference: { version: 1 }, current_version: 4 });
});

it("loads exact connector history and its implementation descriptors", async () => {
  const parent = {
    kind: "connector",
    id: connector.dependency.reference.object_id,
    ...scope,
    owner_principal_id: environment.owner_principal_id,
    business_key: "connector",
    name: "资料连接器",
    status: "active",
    revision: 2,
    current_version: 2,
  };
  const version = {
    checksum: connector.dependency.reference.checksum,
    snapshot: {
      kind: "connector",
      scope,
      object_id: parent.id,
      version: 1,
      definition: {
        name: parent.name,
        schema_version: 1,
        input_schema: { type: "object" },
        output_schema: { type: "object" },
        binding_id: connector.dependency.binding_id,
        implementation_digest: connector.dependency.implementation_digest,
        input_schema_checksum: connector.dependency.input_schema_checksum,
        output_schema_checksum: connector.dependency.output_schema_checksum,
        workflow_type: null,
        workflow_build_id: null,
        workflow_contract_version: null,
        dependencies: [],
        details: { summary: "合成资料" },
      },
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        json(
          url.includes("connectors?")
            ? { items: [parent], total: 1, next_cursor: null }
            : url.endsWith("/versions")
              ? { items: [version], total: 1 }
              : parent,
        ),
      ),
    ),
  );
  expect((await environmentConnectorChoices(scope.tenant_id))[0]?.dependency).toEqual(
    connector.dependency,
  );
});

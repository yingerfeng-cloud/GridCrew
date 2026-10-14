import { afterEach, expect, it, vi } from "vitest";

import {
  createKnowledge,
  getKnowledge,
  knowledgeSourceChoices,
  listKnowledge,
  sourceAllowed,
} from "../src/knowledgeApi";
import { evidence, payload, scope, snapshot } from "./fixtures/knowledge";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());
it("reads authorized knowledge pages and exact selected version independently", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(json({ items: [snapshot], total: 1, next_cursor: null }))
    .mockResolvedValueOnce(json(snapshot));
  vi.stubGlobal("fetch", fetch);
  await listKnowledge(scope.tenant_id, "next/+");
  await getKnowledge(scope.tenant_id, snapshot.id, { version: 1, checksum: snapshot.checksum });
  expect(fetch.mock.calls[0]?.[0]).toContain("limit=50&cursor=next%2F%2B");
  expect(fetch.mock.calls[1]?.[1]).toMatchObject({ credentials: "include" });
});
it.each(["tenant", "scope", "checksum"])(
  "refuses a fixed detail with changed %s",
  async (change) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        json({
          ...snapshot,
          tenant_id: change === "tenant" ? "other" : scope.tenant_id,
          organization_id: change === "scope" ? "other-org" : null,
          checksum: change === "checksum" ? "f".repeat(64) : snapshot.checksum,
        }),
      ),
    );
    await expect(
      getKnowledge(scope.tenant_id, snapshot.id, { version: 1, checksum: snapshot.checksum }),
    ).rejects.toThrow();
  },
);
it("requires a same or broader source scope and never widens a workspace source", () => {
  const space = { tenant_id: scope.tenant_id, organization_id: "org", workspace_id: "space" };
  expect(sourceAllowed(space, scope)).toBe(true);
  expect(sourceAllowed(scope, space)).toBe(false);
  expect(sourceAllowed({ ...space, workspace_id: "other" }, space)).toBe(false);
});
it("loads only verified evidence and rechecks each exact source independently", async () => {
  const fetch = vi.fn((url: string) =>
    Promise.resolve(
      json(
        url.includes("/evidence?")
          ? {
              items: [
                evidence,
                { ...evidence, id: "unverified", verification_status: "unverified" },
              ],
              next_cursor: null,
            }
          : evidence,
      ),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  const choices = await knowledgeSourceChoices(scope.tenant_id, ["evidence"]);
  expect(choices.map((item) => item.reference.evidence_id)).toEqual([evidence.id]);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    expect.stringContaining("/evidence?limit=100"),
    expect.stringContaining(`/evidence/${evidence.id}`),
  ]);
  expect(choices[0]?.reference).not.toHaveProperty("data_time");
});
it("removes evidence that no longer has a verified current detail", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(json({ items: [evidence], next_cursor: null }))
      .mockResolvedValueOnce(json({ ...evidence, verification_status: "failed" })),
  );
  expect(await knowledgeSourceChoices(scope.tenant_id, ["evidence"])).toEqual([]);
});
it("offers the exact clean historical artifact version without downloading bytes", async () => {
  const artifact = {
    id: "artifact",
    tenant_id: scope.tenant_id,
    organization_id: "org",
    workspace_id: "space",
    business_key: "file",
    title: "合成原件",
    status: "active",
    current_version: 2,
    version: 1,
  };
  const version = {
    artifact_id: artifact.id,
    version: 1,
    checksum: "c".repeat(64),
    size_bytes: 20,
    media_type: "text/plain",
    storage_status: "available",
    scan_status: "clean",
    created_by: "software-author",
  };
  const fetch = vi.fn((url: string) =>
    Promise.resolve(
      json(
        url.includes("/artifacts?")
          ? { items: [artifact], next_cursor: null }
          : url.endsWith("/versions")
            ? { items: [version, { ...version, version: 2, scan_status: "blocked" }], total: 2 }
            : artifact,
      ),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  const choices = await knowledgeSourceChoices(scope.tenant_id, ["artifact"]);
  expect(choices).toHaveLength(1);
  expect(choices[0]?.reference).toMatchObject({
    kind: "artifact",
    artifact_id: artifact.id,
    artifact_version: 1,
    checksum: version.checksum,
  });
  expect(fetch.mock.calls.some(([url]) => url.includes("download"))).toBe(false);
});
it("does not fetch source families absent from the permission snapshot", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  expect(await knowledgeSourceChoices(scope.tenant_id, [])).toEqual([]);
  expect(fetch).not.toHaveBeenCalled();
});
it("atomically submits metadata and references with CSRF/idempotency and no time assertions", async () => {
  const fetch = vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(json(snapshot));
  vi.stubGlobal("fetch", fetch);
  await createKnowledge(scope.tenant_id, payload, "software-csrf", "stable-operation");
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: "POST",
    headers: { "X-CSRF-Token": "software-csrf", "Idempotency-Key": "stable-operation" },
    body: JSON.stringify(payload),
  });
  expect(JSON.stringify(payload)).not.toContain("data_time");
  expect(JSON.stringify(payload)).not.toContain("verification_status");
});
it.each(["source", "purpose", "time"])("rejects a receipt with mismatched %s", async (change) => {
  const stored = snapshot.snapshot.definition.items[0]!;
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        ...snapshot,
        snapshot: {
          ...snapshot.snapshot,
          definition: {
            ...snapshot.snapshot.definition,
            items: [
              {
                ...stored,
                checksum: change === "source" ? "f".repeat(64) : stored.checksum,
                read_purpose: change === "purpose" ? "task_context" : stored.read_purpose,
                data_time: change === "time" ? "invalid" : stored.data_time,
              },
            ],
          },
        },
      }),
    ),
  );
  await expect(
    createKnowledge(scope.tenant_id, payload, "software-csrf", "stable"),
  ).rejects.toThrow("来源");
});

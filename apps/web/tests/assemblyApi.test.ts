import { afterEach, describe, expect, it, vi } from "vitest";

import {
  loadAssemblyChoices,
  listAssemblyEmployees,
  referenceKey,
  type Employee,
  createAssemblyEmployee,
  importPlatformTemplate,
  type PlatformTemplate,
} from "../src/assemblyApi";

afterEach(() => vi.unstubAllGlobals());
const employee = {
  id: "employee",
  tenant_id: "tenant",
  organization_id: "organization",
} as Employee;
const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200 });

describe("Assembly API software adapter", () => {
  it("follows actual cursors and rejects repeating cursors", async () => {
    const fetch = vi.fn((url: string) =>
      Promise.resolve(
        url.includes("cursor=")
          ? json({ items: [{ id: "b" }], next_cursor: null })
          : json({ items: [{ id: "a" }], next_cursor: "next" }),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    expect(await listAssemblyEmployees()).toEqual([{ id: "a" }, { id: "b" }]);
    fetch.mockImplementation(() => Promise.resolve(json({ items: [], next_cursor: "same" })));
    await expect(listAssemblyEmployees()).rejects.toThrow("资产列表分页异常");
  });

  it("pins server checksums and includes old readable versions, cropping foreign version scopes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (!url.includes("/versions"))
          return Promise.resolve(
            json({
              items: [
                {
                  id: "skill",
                  status: "active",
                  current_version: 2,
                  tenant_id: "tenant",
                  organization_id: "organization",
                  workspace_id: null,
                },
              ],
              next_cursor: null,
            }),
          );
        return Promise.resolve(
          json({
            items: [1, 2, 3].map((version) => ({
              checksum: String(version).repeat(64),
              snapshot: {
                kind: "skill",
                object_id: "skill",
                version,
                scope: {
                  tenant_id: "tenant",
                  organization_id: version === 3 ? "foreign" : "organization",
                },
                definition: {
                  name: "Pinned skill",
                  binding_id: "actual-binding",
                  implementation_digest: "d".repeat(64),
                  input_schema_checksum: "e".repeat(64),
                  output_schema_checksum: "f".repeat(64),
                },
              },
            })),
          }),
        );
      }),
    );
    const choices = await loadAssemblyChoices("skills", employee);
    expect(choices.map((choice) => choice.reference.version)).toEqual([1, 2]);
    const [first, second] = choices;
    if (!first || !second) throw new Error("Expected two pinned versions");
    expect(first.reference.checksum).toBe("1".repeat(64));
    expect(first.dependency?.implementation_digest).toBe("d".repeat(64));
    expect(referenceKey(first.reference)).not.toEqual(referenceKey(second.reference));
  });

  it("creates only actual returned identities and retries each stage with its original key", async () => {
    let lost = true;
    const fetch = vi.fn((url: string, init?: RequestInit) => {
      expect(init?.credentials).toBe("include");
      if (url.endsWith("/positions")) return Promise.resolve(json({ id: "actual-position" }));
      if (url.endsWith("/digital-employees")) {
        if (lost) {
          lost = false;
          return Promise.reject(new TypeError("unknown response"));
        }
        return Promise.resolve(json({ id: "actual-employee" }));
      }
      if (url.endsWith("/actual-employee/assembly-drafts"))
        return Promise.resolve(json({ snapshot: { draft_id: "actual-draft" } }));
      throw new Error(`Unexpected request ${url}`);
    });
    vi.stubGlobal("fetch", fetch);
    const input = {
      templateId: "actual-template",
      templateVersion: 4,
      organizationId: "actual-org",
      ownerPrincipalId: "author",
      businessKey: "employee",
      displayName: "Employee",
      reason: "create",
    };
    await expect(createAssemblyEmployee(input, "csrf", "operation")).rejects.toMatchObject({
      stage: "employee",
    });
    expect(await createAssemblyEmployee(input, "csrf", "operation")).toMatchObject({
      employee: { id: "actual-employee" },
      draft: { snapshot: { draft_id: "actual-draft" } },
    });
    expect(
      fetch.mock.calls
        .filter(([url]) => url.endsWith("/positions"))
        .map(([, init]) => new Headers(init?.headers).get("Idempotency-Key")),
    ).toEqual(["operation.position", "operation.position"]);
    expect(
      fetch.mock.calls
        .filter(([url]) => url.endsWith("/digital-employees"))
        .map(([, init]) => new Headers(init?.headers).get("Idempotency-Key")),
    ).toEqual(["operation.employee", "operation.employee"]);
    const savedEmployee = fetch.mock.calls.findLast(([url]) =>
      url.endsWith("/digital-employees"),
    )?.[1];
    if (typeof savedEmployee?.body !== "string") throw new Error("Expected employee body");
    expect(JSON.parse(savedEmployee.body) as unknown).toMatchObject({
      position_id: "actual-position",
      owner_principal_id: "author",
    });
  });

  it("copies the actual source fingerprint without identity or permission claims", async () => {
    const fetch = vi.fn((url: string, init: RequestInit) => {
      expect(url).toContain("/position-templates/platform-imports");
      expect(init.method).toBe("POST");
      return Promise.resolve(json({ template_id: "real-template", version: 1 }));
    });
    vi.stubGlobal("fetch", fetch);
    await importPlatformTemplate(
      { key: "file_verify", version: 1, checksum: "a".repeat(64) } as PlatformTemplate,
      "copied",
      "import",
      "csrf",
      "copy-key",
    );
    const init = fetch.mock.calls[0]?.[1];
    if (typeof init?.body !== "string") throw new Error("Expected JSON source request");
    expect(JSON.parse(init.body) as unknown).toEqual({
      source: { key: "file_verify", version: 1, checksum: "a".repeat(64) },
      business_key: "copied",
      reason: "import",
    });
    expect(init.headers).toMatchObject({ "X-CSRF-Token": "csrf", "Idempotency-Key": "copy-key" });
  });
});

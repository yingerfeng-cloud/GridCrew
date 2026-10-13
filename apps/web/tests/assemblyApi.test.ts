import { afterEach, describe, expect, it, vi } from "vitest";

import {
  loadAssemblyChoices,
  listAssemblyEmployees,
  referenceKey,
  type Employee,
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
});

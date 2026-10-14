import { afterEach, expect, it, vi } from "vitest";

import { listAuthoringOrganizations, listAuthoringWorkspaces } from "../src/authoringScopeApi";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => vi.unstubAllGlobals());
it.each([listAuthoringOrganizations, listAuthoringWorkspaces])(
  "collects all authorized pages instead of silently using the first window",
  async (load) => {
    const fetch = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValueOnce(
        json({ items: [{ id: "one", tenant_id: "tenant" }], next_cursor: "next/+" }),
      )
      .mockResolvedValueOnce(
        json({ items: [{ id: "two", tenant_id: "tenant" }], next_cursor: null }),
      );
    vi.stubGlobal("fetch", fetch);
    expect((await load("tenant")).items.map((item) => item.id)).toEqual(["one", "two"]);
    expect(fetch.mock.calls[1]?.[0]).toContain("cursor=next%2F%2B");
  },
);
it.each(["foreign", "repeated"])("fails closed on a %s scope response", async (mutation) => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      json({
        items: [{ id: "one", tenant_id: mutation === "foreign" ? "other" : "tenant" }],
        next_cursor: "same",
      }),
    ),
  );
  await expect(listAuthoringOrganizations("tenant")).rejects.toThrow();
});

import type { components } from "@gridcrew/contracts";
import { afterEach, expect, it, vi } from "vitest";

import { readPublicationFunding, type PublicationFunding } from "../src/publicationFundingApi";
import fixture from "./fixtures/publication-funding.json";

const candidate = fixture.candidate as components["schemas"]["AssemblyCandidateView"];
afterEach(() => vi.unstubAllGlobals());

it("reads only the fixed candidate funding observation without caching or publication writes", async () => {
  const fetch = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(() =>
    Promise.resolve(new Response(JSON.stringify(fixture.observation))),
  );
  vi.stubGlobal("fetch", fetch);
  const signal = new AbortController().signal;
  const value = await readPublicationFunding(candidate, signal);
  expect(value.publication_qualification).toBe("not_issued");
  const [path, init] = fetch.mock.calls[0]!;
  const url = typeof path === "string" ? path : path instanceof URL ? path.href : path.url;
  expect(new URL(url, "http://software-only").pathname).toBe(
    `/api/v1/employee-releases/${candidate.release_id}/publication-funding-check`,
  );
  expect(init?.cache).toBe("no-store");
  expect(init?.signal).toBe(signal);
  expect(init?.method ?? "GET").toBe("GET");
});

it.each(["tenant", "employee", "candidate", "checksum", "profile", "missing_source", "false_pass"])(
  "rejects a %s observation instead of displaying it as the selected candidate",
  async (field) => {
    const value = structuredClone(fixture.observation) as PublicationFunding;
    if (field === "tenant") value.tenant_id = "foreign";
    if (field === "employee") value.employee_id = "foreign";
    if (field === "candidate") value.release_id = "foreign";
    if (field === "checksum") value.candidate_checksum = "f".repeat(64);
    if (field === "profile") value.profile_key = "foreign" as PublicationFunding["profile_key"];
    if (field === "missing_source") value.source_checksum = null;
    if (field === "false_pass") value.reasons = ["funding_reservations_unresolved"];
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify(value)))),
    );
    await expect(readPublicationFunding(candidate)).rejects.toThrow("不一致");
  },
);

it.each([
  { retained_reservations: "present" },
  { verification_basis: "bounded_test_ledger" },
  { verification_basis: "billing_confirmed", retained_reservations: "absent" },
  { verification_basis: "bounded_test_ledger", retained_reservations: "zero_charge" },
])("rejects inconsistent test budget metadata %#", async (metadata) => {
  const value = { ...fixture.observation, ...metadata };
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.resolve(new Response(JSON.stringify(value)))),
  );
  await expect(readPublicationFunding(candidate)).rejects.toThrow("不一致");
});

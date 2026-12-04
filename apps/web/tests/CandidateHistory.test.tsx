import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { CandidateHistoryView } from "../src/assemblyApi";
import { CandidateHistory, candidateChanges } from "../src/CandidateHistory";
import fixture from "./fixtures/candidate-history.json";

// Pure structural software fixture; these IDs are not registered release or execution facts.
const candidate = fixture as CandidateHistoryView;
const tenant = candidate.receipt.snapshot.scope.tenant_id;
const employee = candidate.receipt.snapshot.employee_id;
const principal = {
  principal_id: candidate.assembled_by,
  actor_type: "human" as const,
  display_name: "Synthetic author",
  selected_tenant_id: tenant,
  tenants: [],
  csrf_token: "csrf-unit-test",
};
const actions = ["employee_assembly:read", "employee_release:read"];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount(grants = actions) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <CandidateHistory principal={principal} employeeId={employee} actions={grants} />
    </QueryClientProvider>,
  );
  return client;
}

function respond(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Candidate history software UI (not native browser/API acceptance)", () => {
  it.each([
    { grants: [] },
    { grants: ["employee_assembly:read"] },
    { grants: ["employee_release:read"] },
  ])("requires both read actions: $grants", ({ grants }) => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    mount(grants);
    expect(screen.getByText("当前身份缺少候选历史读取权限")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("shows the frozen revision and actual revoked state without calling it published", async () => {
    const revoked = { ...candidate, status: "revoked", revoked_at: "2026-10-13T09:00:00Z" };
    const fetch = vi.fn((url: string) =>
      url.includes("assembly-candidates?")
        ? respond({ items: [revoked], next_cursor: null })
        : respond(revoked),
    );
    vi.stubGlobal("fetch", fetch);
    mount();
    await screen.findByText("草稿修订 1 · 已撤销 · 尚未发布");
    fireEvent.click(screen.getByRole("button", { name: "查看冻结版本" }));
    await screen.findByText("冻结候选版本 2");
    expect(screen.getByText("分析合成文本")).toBeInTheDocument();
    expect(screen.getByText("可查询已登记运行；新运行仍需条件齐备")).toBeInTheDocument();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/assembly-snapshot"))).toBe(true);
  });

  it("hides a cached snapshot when a reloaded list crops a withdrawn dependency", async () => {
    let withdrawn = false;
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.includes("assembly-candidates?"))
          return respond({ items: withdrawn ? [] : [candidate], next_cursor: null });
        return respond(candidate); // Deliberately retain cached detail; list admission must also hold.
      }),
    );
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "查看冻结版本" }));
    await screen.findByText("分析合成文本");
    withdrawn = true;
    fireEvent.click(screen.getByRole("button", { name: "重新查询" }));
    await screen.findByText("当前可读范围内尚无候选");
    await waitFor(() => expect(screen.queryByText("分析合成文本")).not.toBeInTheDocument());
  });

  it("compares both fetched snapshots and the complete dependency checksum", async () => {
    const other = structuredClone(candidate);
    other.receipt.release_id = "00000000-0000-0000-0000-000000000199";
    other.receipt.snapshot.release_version = 3;
    other.receipt.snapshot.content.responsibilities = ["新版合成职责"];
    other.receipt.snapshot.dependency_checksum = "f".repeat(64);
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.includes("assembly-candidates?"))
          return respond({ items: [candidate, other], next_cursor: null });
        return respond(url.includes(other.receipt.release_id) ? other : candidate);
      }),
    );
    mount();
    fireEvent.click((await screen.findAllByRole("button", { name: "查看冻结版本" }))[0]!);
    await screen.findByText("冻结候选版本 2");
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "比较另一候选版本" }));
    fireEvent.click((await screen.findAllByText("候选版本 3")).at(-1)!);
    await screen.findByText("版本 2 与版本 3 的变化项");
    expect(screen.getByText("完整依赖摘要")).toBeInTheDocument();
    expect(candidateChanges(candidate, other)).toEqual(["职责", "完整依赖摘要"]);
  });
});

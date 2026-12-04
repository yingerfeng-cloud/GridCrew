// Actual UI/API helper with explicit synthetic directory/check HTTP responses.
import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { EvaluationApprovalAssignment } from "../src/EvaluationApprovalAssignment";
import history from "./fixtures/candidate-history.json";

const candidate = history.receipt as components["schemas"]["AssemblyCandidateView"];
const principal = {
  principal_id: history.assembled_by,
  actor_type: "human",
  display_name: "Synthetic requester",
  selected_tenant_id: candidate.snapshot.scope.tenant_id,
  tenants: [],
  csrf_token: "synthetic-csrf",
};
const actions = ["evaluation:run", "task:create", "identity:read"];
const person = (id: string, name: string, extra = {}) => ({
  id,
  display_name: name,
  actor_type: "human",
  status: "active",
  membership_status: "active",
  version: 1,
  membership_version: 1,
  ...extra,
});
const primary = person("primary-human", "合成主审批人");
const backup = person("backup-human", "合成升级接手人");
const people = [
  primary,
  backup,
  person(principal.principal_id, "合成请求者"),
  person(candidate.evaluation_principal_id, "合成执行身份"),
  person("disabled-human", "合成停用人员", { status: "disabled" }),
  person("service-actor", "合成服务身份", { actor_type: "service" }),
  person("disabled-member", "合成停用成员", { membership_status: "disabled" }),
];
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
function checked(assignment: unknown) {
  return {
    tenant_id: principal.selected_tenant_id,
    release_id: candidate.release_id,
    candidate_checksum: candidate.checksum,
    workspace_id: candidate.evaluation_workspace_id,
    execution_principal_id: candidate.evaluation_principal_id,
    evaluation_context_id: candidate.evaluation_context_id,
    human_approval: assignment,
    checked_at: "2026-10-18T01:00:00+08:00",
    status: "eligible_at_check",
  };
}
function mount(grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <EvaluationApprovalAssignment principal={principal} candidate={candidate} actions={grants} />
    </QueryClientProvider>,
  );
  return client;
}
async function select(name: string, label: string) {
  fireEvent.mouseDown(await screen.findByRole("combobox", { name }));
  const option = (await screen.findAllByText(label)).at(-1);
  if (!option) throw new Error("Synthetic directory option is missing");
  fireEvent.click(option);
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("does not enumerate people without all existing scope permissions", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  mount(["evaluation:run", "task:create"]);
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "检查人工指派" })).not.toBeInTheDocument();
});

it("filters current active independent humans and posts exact explicit selection without starting a run", async () => {
  const bodies: Record<string, unknown>[] = [];
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    if (url.includes("approval-assignments/check")) {
      const body = JSON.parse(init?.body as string) as Record<string, unknown>;
      bodies.push(body);
      return Promise.resolve(json(checked(body.human_approval)));
    }
    return Promise.resolve(json({ items: people, next_cursor: null, total: people.length }));
  });
  vi.stubGlobal("fetch", fetch);
  mount();
  expect(screen.getByRole("button", { name: "检查人工指派" })).toBeDisabled();
  fireEvent.mouseDown(await screen.findByRole("combobox", { name: "主审批人" }));
  await screen.findByText(primary.display_name);
  expect(screen.queryByText("合成请求者")).not.toBeInTheDocument();
  expect(screen.queryByText("合成服务身份")).not.toBeInTheDocument();
  expect(screen.queryByText("合成停用人员")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText(primary.display_name));
  await select("升级接手人", backup.display_name);
  fireEvent.click(screen.getByRole("button", { name: "检查人工指派" }));
  await screen.findByText("人工指派范围检查通过");
  expect(bodies).toEqual([
    {
      candidate_checksum: candidate.checksum,
      human_approval: {
        approver_principal_id: primary.id,
        escalation_principal_id: backup.id,
      },
    },
  ]);
  expect(fetch.mock.calls.every(([url]) => !url.includes("/evaluation-runs"))).toBe(true);
});

it("uses the server directory cursor to select a human beyond the first page", async () => {
  const fetch = vi.fn((url: string) =>
    Promise.resolve(
      json({
        items: url.includes("cursor=") ? [backup] : [primary],
        next_cursor: url.includes("cursor=") ? null : "human-cursor",
        total: 2,
      }),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "加载更多人员" }));
  await select("主审批人", backup.display_name);
  expect(fetch.mock.calls.some(([url]) => url.includes("cursor=human-cursor"))).toBe(true);
  expect(screen.getByRole("button", { name: "检查人工指派" })).toBeEnabled();
});

it.each(["tenant", "assignment", "checksum"])(
  "refuses an eligibility receipt for another %s",
  async (change) => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        const value = checked({ approver_principal_id: primary.id });
        if (change === "tenant") value.tenant_id = "other-tenant";
        if (change === "assignment") value.human_approval = { approver_principal_id: backup.id };
        if (change === "checksum") value.candidate_checksum = "f".repeat(64);
        return Promise.resolve(
          json(
            url.includes("approval-assignments/check")
              ? value
              : { items: [primary], next_cursor: null, total: 1 },
          ),
        );
      }),
    );
    mount();
    await select("主审批人", primary.display_name);
    fireEvent.click(screen.getByRole("button", { name: "检查人工指派" }));
    await screen.findByText("人工指派检查未通过");
    expect(screen.queryByText("人工指派范围检查通过")).not.toBeInTheDocument();
  },
);

it("removes cached names and eligibility after current directory read is revoked", async () => {
  let denied = false;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        json(
          url.includes("approval-assignments/check")
            ? checked({ approver_principal_id: primary.id })
            : denied
              ? { error: { code: "denied", message: "Synthetic directory revoked" } }
              : { items: [primary], next_cursor: null, total: 1 },
          denied ? 403 : 200,
        ),
      ),
    ),
  );
  mount();
  await select("主审批人", primary.display_name);
  fireEvent.click(screen.getByRole("button", { name: "检查人工指派" }));
  await screen.findByText("人工指派范围检查通过");
  denied = true;
  fireEvent.click(screen.getByRole("button", { name: /刷新人员/ }));
  await screen.findByText("人员列表当前不可读");
  await waitFor(() => expect(screen.queryByText(primary.display_name)).not.toBeInTheDocument());
  expect(screen.queryByText("人工指派范围检查通过")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "检查人工指派" })).toBeDisabled();
});

import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { PublicationFundingCheck } from "../src/PublicationFundingCheck";
import type { PublicationFunding } from "../src/publicationFundingApi";
import fixture from "./fixtures/publication-funding.json";

const candidate = fixture.candidate as components["schemas"]["AssemblyCandidateView"];
const principal = {
  principal_id: candidate.snapshot.employee.owner_principal_id,
  actor_type: "human" as const,
  display_name: "Software-only publisher",
  selected_tenant_id: candidate.snapshot.scope.tenant_id,
  tenants: [],
  csrf_token: "fixture",
};
const actions = ["employee_release:publish", "employee_release:read", "employee_assembly:read"];
const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  clients.forEach((c) => c.clear());
  clients.length = 0;
  vi.unstubAllGlobals();
});
function response(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
function api(value: PublicationFunding = fixture.observation as PublicationFunding) {
  let denied = false;
  const fetch = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(() =>
    Promise.resolve(
      denied
        ? response({ error: { code: "GC-FORBIDDEN", message: "已撤权" } }, 403)
        : response(value),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  return {
    fetch,
    deny: () => {
      denied = true;
    },
  };
}
function mount(grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  const view = render(
    <QueryClientProvider client={client}>
      <PublicationFundingCheck candidate={candidate} principal={principal} actions={grants} />
    </QueryClientProvider>,
  );
  return { ...view, client };
}
async function read() {
  fireEvent.click(screen.getByRole("button", { name: "核对发布预算条件" }));
  await screen.findByText("共享模型预算条件已核对");
}

it("checks actual read responses only on demand and does not turn a balanced ledger into release qualification", async () => {
  const { fetch } = api();
  mount();
  expect(fetch).not.toHaveBeenCalled();
  await read();
  expect(screen.getByText("本次核验未签发发布资格。")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "发布并入职" })).not.toBeInTheDocument();
});

it("shows retained test budget without claiming a confirmed bill or publication", async () => {
  api({
    ...(fixture.observation as PublicationFunding),
    verification_basis: "bounded_test_ledger",
    retained_reservations: "present",
  });
  mount();
  await read();
  expect(screen.getByText("已保留待核对预算，账单费用仍需另行确认。")).toBeInTheDocument();
  expect(screen.getByText("本次核验未签发发布资格。")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "发布并入职" })).not.toBeInTheDocument();
});

it("keeps unresolved reservations visible instead of treating them as zero spend", async () => {
  const value = structuredClone(fixture.observation) as PublicationFunding;
  value.status = "unknown";
  value.reasons = ["funding_reservations_unresolved"];
  api(value);
  mount();
  fireEvent.click(screen.getByRole("button", { name: "核对发布预算条件" }));
  expect(await screen.findByText("仍有预留或待对账调用")).toBeInTheDocument();
  expect(screen.queryByText("共享模型预算条件已核对")).not.toBeInTheDocument();
});

it("hides a previous observation after a denied refresh", async () => {
  const { deny } = api();
  mount();
  await read();
  deny();
  fireEvent.click(screen.getByRole("button", { name: "核对发布预算条件" }));
  await screen.findByText("发布预算条件当前不可读");
  expect(screen.queryByText("共享模型预算条件已核对")).not.toBeInTheDocument();
});

it("clears stale observations on focus and on removal of publish permission", async () => {
  api();
  const view = mount();
  await read();
  fireEvent(window, new Event("focus"));
  await waitFor(() => expect(screen.queryByText("共享模型预算条件已核对")).not.toBeInTheDocument());
  view.rerender(
    <QueryClientProvider client={view.client}>
      <PublicationFundingCheck
        candidate={candidate}
        principal={principal}
        actions={actions.filter((v) => v !== "employee_release:publish")}
      />
    </QueryClientProvider>,
  );
  expect(screen.queryByText("发布前的共享模型预算核验")).not.toBeInTheDocument();
});

it("does not request funding facts without the explicit publisher action", () => {
  const { fetch } = api();
  mount(actions.filter((v) => v !== "employee_release:publish"));
  expect(fetch).not.toHaveBeenCalled();
});

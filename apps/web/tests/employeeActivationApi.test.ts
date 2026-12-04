import type { CurrentPrincipal } from "@gridcrew/contracts";
import { afterEach, expect, it, vi } from "vitest";
import type { CandidateHistoryView } from "../src/assemblyApi";
import {
  employeeGovernanceCommand,
  loadEmployeeGovernance,
  submitEmployeeGovernance,
  type ActivationInventory,
  type ActivationReceipt,
  type GovernanceContext,
} from "../src/employeeActivationApi";
import raw from "./fixtures/employee-activations.json";

type Step = { request: { reason: string }; receipt: ActivationReceipt; context: GovernanceContext };
type Fixture = {
  principal: CurrentPrincipal;
  histories: CandidateHistoryView[];
  initial: GovernanceContext;
  activate: Step;
  rollout: Step;
  rollback: Step;
  space_stop: Step;
  revoke: Step;
  disable: Step;
};
const fixture = raw as unknown as Fixture;
const principal = fixture.principal;
type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
const response = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
const url = (input: RequestInfo | URL) =>
  new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url);
afterEach(() => vi.unstubAllGlobals());

const cases = [
  ["activate", "activate", fixture.initial, fixture.histories[0], true, true],
  ["rollout", "rollout", fixture.activate.context, fixture.histories[1], false, true],
  ["rollback", "rollback", fixture.rollout.context, fixture.histories[0], false, true],
  ["space_stop", "disable", fixture.rollback.context, undefined, false, false],
  ["revoke", "revoke", fixture.space_stop.context, fixture.histories[1], false, true],
  ["disable", "disable", fixture.revoke.context, undefined, false, true],
] as const;

it("reads every workspace page and keeps the employee's active business space choices", async () => {
  const c = fixture.initial;
  const cursor = c.workspaces[0]!.id;
  const fetch = vi.fn<Fetch>((input) =>
    Promise.resolve(
      response(
        url(input).pathname === "/api/v1/workspaces"
          ? url(input).searchParams.get("cursor") === cursor
            ? { items: c.workspaces.slice(1), next_cursor: null }
            : { items: c.workspaces.slice(0, 1), next_cursor: cursor }
          : url(input).pathname.endsWith("workspace-activations")
            ? c.inventory
            : c.employee,
      ),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  const value = await loadEmployeeGovernance(c.employee.id, c.employee.organization_id, principal);
  expect(value).toEqual(c);
  expect(c.workspaces.length).toBeGreaterThan(1);
  expect(fetch).toHaveBeenCalledTimes(4);
  expect(
    fetch.mock.calls.every(
      ([, init]) => !init?.method && init?.cache === "no-store" && init.credentials === "include",
    ),
  ).toBe(true);
});

it.each(cases)(
  "submits exact %s source revisions and validates the actual scope-specific receipt",
  async (name, action, context, selected, makeDefault, stopEmployee) => {
    const step = fixture[name];
    const ids =
      action === "activate"
        ? context.workspaces.map((w) => w.id)
        : action === "rollout" || action === "rollback" || name === "space_stop"
          ? [context.workspaces[0]!.id]
          : [];
    const command = employeeGovernanceCommand(
      context,
      selected,
      action,
      ids,
      makeDefault,
      step.request.reason,
      principal,
      "web-" + name.replace("_", "-"),
      stopEmployee,
    );
    const fetch = vi.fn<Fetch>(() => Promise.resolve(response(step.receipt)));
    vi.stubGlobal("fetch", fetch);
    expect(await submitEmployeeGovernance(command, principal)).toEqual(step.receipt);
    const call = fetch.mock.calls[0];
    if (!call) throw new Error("Missing actual request");
    const headers = new Headers(call[1]?.headers);
    expect(headers.get("If-Match")).toBe(`"${context.inventory.employee_version}"`);
    expect(headers.get("X-CSRF-Token")).toBe(principal.csrf_token);
    expect(headers.get("Idempotency-Key")).toBe(command.key);
    expect(call[1]?.method).toBe("POST");
    expect(call[1]?.body).toBe(JSON.stringify(command.body));
    expect(JSON.parse(call[1]?.body as string)).toEqual(step.request);
    expect(url(call[0]).pathname).toBe(command.path);
  },
);

it.each([
  (v: ActivationInventory) => ({ ...v, tenant_id: "00000000-0000-0000-0000-000000000099" }),
  (v: ActivationInventory) => ({ ...v, employee_version: v.employee_version + 1 }),
  (v: ActivationInventory) => ({ ...v, items: [...v.items, v.items[0]], total: v.total + 1 }),
  (v: ActivationInventory) => ({ ...v, items: v.items.map((s) => ({ ...s, enabled: "true" })) }),
])(
  "rejects inventory mismatch %# without accepting changed or ambiguous sources",
  async (change) => {
    const c = fixture.activate.context;
    vi.stubGlobal(
      "fetch",
      vi.fn<Fetch>((input) =>
        Promise.resolve(
          response(
            url(input).pathname === "/api/v1/workspaces"
              ? { items: c.workspaces, total: 2, next_cursor: null }
              : url(input).pathname.endsWith("workspace-activations")
                ? change(c.inventory)
                : c.employee,
          ),
        ),
      ),
    );
    await expect(
      loadEmployeeGovernance(c.employee.id, c.employee.organization_id, principal),
    ).rejects.toThrow();
  },
);

it("recovers a lost response with the same frozen content, actor, revision and key", async () => {
  const c = fixture.initial;
  const command = employeeGovernanceCommand(
    c,
    fixture.histories[0],
    "activate",
    c.workspaces.map((w) => w.id),
    true,
    fixture.activate.request.reason,
    principal,
    "lost-original",
  );
  const fetch = vi
    .fn<Fetch>()
    .mockRejectedValueOnce(new TypeError("connection lost after commit"))
    .mockResolvedValueOnce(response(fixture.activate.receipt));
  vi.stubGlobal("fetch", fetch);
  await expect(submitEmployeeGovernance(command, principal)).rejects.toThrow("connection lost");
  expect(await submitEmployeeGovernance(command, principal)).toEqual(fixture.activate.receipt);
  expect(fetch.mock.calls[0]?.[1]).toEqual(fetch.mock.calls[1]?.[1]);
  await expect(
    submitEmployeeGovernance(command, {
      ...principal,
      principal_id: "00000000-0000-0000-0000-000000000099",
    }),
  ).rejects.toThrow("另一操作者");
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  (r: ActivationReceipt) => ({ ...r, actor_id: "00000000-0000-0000-0000-000000000099" }),
  (r: ActivationReceipt) => ({ ...r, previous_employee_version: 99 }),
  (r: ActivationReceipt) => ({ ...r, transitions: r.transitions.slice(1) }),
  (r: ActivationReceipt) => ({ ...r, default_release_id: null }),
  (r: ActivationReceipt) => ({
    ...r,
    transitions: r.transitions.map((t) => ({ ...t, after: { ...t.after, revision: 7 } })),
  }),
  (r: ActivationReceipt) => ({ ...r, stop_employee: true }),
])("rejects returned receipt mismatch %# instead of displaying completion", async (change) => {
  const c = fixture.initial;
  const command = employeeGovernanceCommand(
    c,
    fixture.histories[0],
    "activate",
    c.workspaces.map((w) => w.id),
    true,
    fixture.activate.request.reason,
    principal,
    "fenced",
  );
  vi.stubGlobal(
    "fetch",
    vi.fn<Fetch>(() => Promise.resolve(response(change(fixture.activate.receipt)))),
  );
  await expect(submitEmployeeGovernance(command, principal)).rejects.toThrow();
});

it("requires explicit spaces and never falls back to the employee's default suggestion", () => {
  const c = fixture.activate.context;
  expect(() =>
    employeeGovernanceCommand(
      c,
      fixture.histories[1],
      "rollout",
      [],
      false,
      "explicit",
      principal,
      "no-space",
    ),
  ).toThrow("明确的业务空间");
  expect(() =>
    employeeGovernanceCommand(
      c,
      fixture.histories[1],
      "disable",
      [],
      false,
      "explicit",
      principal,
      "no-stop-space",
      false,
    ),
  ).toThrow("明确空间");
  expect(c.inventory.default_release_id).not.toBeNull();
});

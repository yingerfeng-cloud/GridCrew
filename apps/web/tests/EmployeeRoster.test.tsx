import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EmployeeRoster } from "../src/EmployeeRoster";
import {
  loadAssemblyEmployee,
  loadEmployeeActiveRelease,
  type Employee,
  type EmployeeRelease,
} from "../src/assemblyApi";

// Structural HTTP doubles only; no registered employee, OIDC or real browser evidence.
const employee: Employee = {
  id: "employee-a",
  tenant_id: "tenant-a",
  organization_id: "organization-a",
  business_key: "FILE-001",
  display_name: "文件核验员工",
  status: "active",
  owner_principal_id: "owner-a",
  position_id: "position-a",
  principal_id: "employee-principal",
  active_release_id: null,
  version: 2,
};
const disabled: Employee = {
  ...employee,
  id: "employee-b",
  display_name: "资料复核员工",
  business_key: "DOC-002",
  status: "disabled",
};
const principal = {
  principal_id: "human-a",
  actor_type: "human" as const,
  display_name: "Author",
  selected_tenant_id: "tenant-a",
  tenants: [],
  csrf_token: "software-only",
};
const release: EmployeeRelease = {
  id: "release-a",
  tenant_id: "tenant-a",
  employee_id: employee.id,
  release_version: 3,
  source_kind: "acceptance_import",
  status: "revoked",
  checksum: "b".repeat(64),
  dependency_manifest: {},
  input_schema: {},
  output_schema: {},
  policy_references: [],
  workflow_build_id: "software-only",
  workflow_contract_version: 1,
  workflow_type: "software-only",
};
const respond = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount(overrides: Partial<Parameters<typeof EmployeeRoster>[0]> = {}) {
  const props = {
    principal,
    actions: ["digital_employee:read", "employee_release:read"],
    employees: [employee, disabled],
    loading: false,
    locked: false,
    onSelect: vi.fn(),
    onRefresh: vi.fn(),
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <EmployeeRoster {...props} />
    </QueryClientProvider>,
  );
  return {
    ...view,
    props,
    client,
    update: (next: Partial<typeof props>) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <EmployeeRoster {...props} {...next} />
        </QueryClientProvider>,
      ),
  };
}

describe("Employee roster and current facts (software UI only)", () => {
  it("makes no detail request and shows no cached rows without employee read permission", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    mount({ actions: [], selectedId: employee.id });
    expect(screen.getByText("当前身份缺少员工读取权限")).toBeInTheDocument();
    expect(screen.queryByText(employee.display_name)).not.toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("searches names and business keys, filters disabled employees, and permits viewing their archive", async () => {
    const { props } = mount();
    fireEvent.change(screen.getByRole("textbox", { name: "搜索员工名称或工号" }), {
      target: { value: "doc-002" },
    });
    expect(screen.queryByText(employee.display_name)).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "搜索员工名称或工号" }), {
      target: { value: "" },
    });
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "员工状态筛选" }));
    fireEvent.click((await screen.findAllByText("停用")).at(-1)!);
    expect(screen.queryByText(employee.display_name)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看员工 DOC-002" }));
    expect(props.onSelect).toHaveBeenCalledWith(disabled.id);
  });

  it("queries the current employee record and shows no invented evaluation or activation", async () => {
    const fetch = vi.fn(() => respond(employee));
    vi.stubGlobal("fetch", fetch);
    mount({ selectedId: employee.id });
    await screen.findByText("owner-a");
    expect(screen.getByText("尚未关联启用版本")).toBeInTheDocument();
    expect(screen.queryByText("已入职")).not.toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0]).toBeDefined();
  });

  it("shows actual legacy provenance and revocation without declaring business eligibility", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        respond(
          url.includes("employee-releases/")
            ? release
            : { ...employee, active_release_id: release.id },
        ),
      ),
    );
    mount({ selectedId: employee.id });
    await screen.findByText("M2 验收导入");
    expect(screen.getByText("已撤销")).toBeInTheDocument();
    expect(
      screen.getByText("由任务创建时的服务端权限、发布及空间激活门禁判定"),
    ).toBeInTheDocument();
    expect(screen.queryByText("正式可执行")).not.toBeInTheDocument();
  });

  it("does not query an active release without its separate read grant", async () => {
    const fetch = vi.fn(() => respond({ ...employee, active_release_id: release.id }));
    vi.stubGlobal("fetch", fetch);
    mount({ selectedId: employee.id, actions: ["digital_employee:read"] });
    await screen.findByText("当前身份缺少员工版本读取权限");
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it.each([
    { ...employee, tenant_id: "foreign" },
    { ...employee, id: "foreign" },
  ])(
    "rejects mismatched employee details before rendering owner: $id / $tenant_id",
    async (wrong) => {
      vi.stubGlobal(
        "fetch",
        vi.fn(() => respond(wrong)),
      );
      await expect(loadAssemblyEmployee(employee.id, employee.tenant_id)).rejects.toThrow("不一致");
      mount({ selectedId: employee.id });
      await screen.findByText("员工档案查询失败");
      expect(screen.queryByText("owner-a")).not.toBeInTheDocument();
    },
  );

  it.each([
    { ...release, tenant_id: "foreign" },
    { ...release, employee_id: "foreign" },
    { ...release, id: "foreign" },
  ])("rejects a release belonging to a different tenant, employee or reference", async (wrong) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => respond(wrong)),
    );
    await expect(
      loadEmployeeActiveRelease({ ...employee, active_release_id: release.id }),
    ).rejects.toThrow("不一致");
  });

  it("hides cached detail after a denied refresh, retaining the failure", async () => {
    let denied = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        denied
          ? respond({ error: { code: "GC-FORBIDDEN", message: "已撤权" } }, 403)
          : respond(employee),
      ),
    );
    mount({ selectedId: employee.id });
    await screen.findByText("owner-a");
    denied = true;
    fireEvent.click(screen.getByRole("button", { name: "刷新花名册与档案" }));
    await screen.findByText("员工档案查询失败");
    expect(screen.queryByText("owner-a")).not.toBeInTheDocument();
  });

  it("hides cached archive when the list excludes its employee or the read grant is removed", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => respond(employee)),
    );
    const view = mount({ selectedId: employee.id });
    await screen.findByText("owner-a");
    view.update({ employees: [] });
    expect(screen.queryByText("owner-a")).not.toBeInTheDocument();
    view.update({ actions: [] });
    expect(screen.queryByText(employee.display_name)).not.toBeInTheDocument();
  });

  it("does not share an archive cache between principals", async () => {
    const fetch = vi.fn(() => respond(employee));
    vi.stubGlobal("fetch", fetch);
    const view = mount({ selectedId: employee.id });
    await screen.findByText("owner-a");
    fetch.mockImplementation(() =>
      respond({ error: { code: "GC-FORBIDDEN", message: "another identity" } }, 403),
    );
    view.update({ principal: { ...principal, principal_id: "human-b" } });
    await screen.findByText("员工档案查询失败");
    expect(screen.queryByText("owner-a")).not.toBeInTheDocument();
  });

  it("crops foreign list rows and locks selection while an editor is open", async () => {
    const { props } = mount({
      employees: [employee, { ...disabled, tenant_id: "foreign" }],
      locked: true,
    });
    expect(screen.queryByText(disabled.display_name)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "查看员工 FILE-001" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "刷新花名册与档案" })).toBeDisabled();
    await waitFor(() => expect(props.onSelect).not.toHaveBeenCalled());
  });
});

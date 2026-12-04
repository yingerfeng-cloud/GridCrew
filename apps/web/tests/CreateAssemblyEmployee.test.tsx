import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { CreateAssemblyEmployee } from "../src/CreateAssemblyEmployee";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("creates a real request sequence from selected template and organization in the UI software test", async () => {
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    const json = (value: unknown) =>
      Promise.resolve(new Response(JSON.stringify(value), { status: 200 }));
    if (init?.method === "POST") {
      if (url.endsWith("/positions")) return json({ id: "server-position" });
      if (url.endsWith("/digital-employees")) return json({ id: "server-employee" });
      if (url.endsWith("/server-employee/assembly-drafts"))
        return json({ snapshot: { draft_id: "server-draft" } });
    }
    if (url.includes("/platform-position-templates")) return json({ items: [] });
    if (url.includes("/position-templates/template/versions"))
      return json({
        items: [
          {
            template_id: "template",
            version: 2,
            name: "文件核验员",
            responsibilities: ["核验合成文件"],
          },
        ],
      });
    if (url.includes("/position-templates?"))
      return json({
        items: [{ id: "template", current_version: 2, status: "active" }],
        next_cursor: null,
      });
    if (url.includes("/organizations?"))
      return json({ items: [{ id: "organization", name: "合成验收组织", status: "active" }] });
    throw new Error(`Unexpected UI test request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  const onCreated = vi.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <CreateAssemblyEmployee
        principal={{
          principal_id: "author",
          display_name: "Author",
          actor_type: "human",
          selected_tenant_id: "tenant",
          tenants: [],
          csrf_token: "csrf",
        }}
        actions={["position:manage", "digital_employee:manage", "employee_assembly:manage"]}
        onCreated={onCreated}
      />
    </QueryClientProvider>,
  );
  fireEvent.mouseDown(await screen.findByRole("combobox", { name: "岗位模板版本" }));
  fireEvent.click(await screen.findByText("文件核验员 · v2"));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "所属组织" }));
  fireEvent.click(await screen.findByText("合成验收组织"));
  fireEvent.change(screen.getByRole("textbox", { name: "员工名称" }), {
    target: { value: "文件员工" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "员工标识" }), {
    target: { value: "file.employee" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "创建或复制说明" }), {
    target: { value: "开始合成岗位装配" },
  });
  fireEvent.click(screen.getByRole("button", { name: "创建员工并开始装配" }));
  await vi.waitFor(() =>
    expect(onCreated).toHaveBeenCalledWith({
      employee: { id: "server-employee" },
      draft: { snapshot: { draft_id: "server-draft" } },
    }),
  );
  const position = fetch.mock.calls.find(
    ([url, init]) => url.endsWith("/positions") && init?.method === "POST",
  )?.[1];
  if (typeof position?.body !== "string") throw new Error("Expected position JSON");
  expect(JSON.parse(position.body) as unknown).toMatchObject({
    template_id: "template",
    template_version: 2,
    organization_id: "organization",
  });
});

it.each([1, 2] as const)(
  "imports the exact selected platform V%i when the same template key has both versions",
  async (version) => {
    const checksums = { 1: "a".repeat(64), 2: "b".repeat(64) };
    const fetch = vi.fn((url: string, init?: RequestInit) => {
      const json = (value: unknown, status = 200) =>
        Promise.resolve(new Response(JSON.stringify(value), { status }));
      if (url.endsWith("/position-templates/platform-imports") && init?.method === "POST")
        return json({ template_id: "imported-template", version: 1 }, 201);
      if (url.endsWith("/platform-position-templates"))
        return json({
          items: ([1, 2] as const).map((sourceVersion) => ({
            key: "file_verify",
            version: sourceVersion,
            name: "文件核验员",
            checksum: checksums[sourceVersion],
            responsibilities: [`V${sourceVersion} 的固定职责`],
          })),
        });
      if (url.includes("/position-templates?") || url.includes("/organizations?"))
        return json({ items: [], next_cursor: null });
      throw new Error(`Unexpected platform import UI test request ${url}`);
    });
    vi.stubGlobal("fetch", fetch);
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <CreateAssemblyEmployee
          principal={{
            principal_id: "author",
            display_name: "Author",
            actor_type: "human",
            selected_tenant_id: "tenant",
            tenants: [],
            csrf_token: "csrf",
          }}
          actions={["position_template:manage"]}
          onCreated={vi.fn()}
        />
      </QueryClientProvider>,
    );
    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "平台岗位模板" }));
    expect(await screen.findByText("文件核验员 · V1")).toBeInTheDocument();
    expect(await screen.findByText("文件核验员 · V2")).toBeInTheDocument();
    fireEvent.click(screen.getByText(`文件核验员 · V${version}`));
    expect(await screen.findByText(`V${version} 的固定职责`)).toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "租户模板标识" }), {
      target: { value: "file.template" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "创建或复制说明" }), {
      target: { value: "复制明确版本的模板" },
    });
    fireEvent.click(screen.getByRole("button", { name: "复制到当前租户" }));
    await screen.findByText("租户模板版本 1 已保存");
    const imports = fetch.mock.calls.filter(
      ([url, init]) => url.endsWith("/platform-imports") && init?.method === "POST",
    );
    expect(imports).toHaveLength(1);
    const body = imports[0]?.[1]?.body;
    if (typeof body !== "string") throw new Error("Expected platform import JSON");
    expect(JSON.parse(body) as unknown).toEqual({
      source: { key: "file_verify", version, checksum: checksums[version] },
      business_key: "file.template",
      reason: "复制明确版本的模板",
    });
  },
);

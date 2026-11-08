import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EmployeeAssembly } from "../src/EmployeeAssembly";
import { policyObject, policyVersion } from "./fixtures/runtime-policies";

const tenant = "10000000-0000-4000-8000-000000000001";
const organization = "20000000-0000-4000-8000-000000000001";
const employee = {
  id: "30000000-0000-4000-8000-000000000001",
  tenant_id: tenant,
  organization_id: organization,
  display_name: "合成文件核验员工",
  position_id: "position",
  status: "active",
  business_key: "synthetic",
  active_release_id: null,
  owner_principal_id: "owner",
  principal_id: "employee-principal",
  version: 1,
};
const principal = {
  principal_id: "author",
  actor_type: "human" as const,
  display_name: "Author",
  selected_tenant_id: tenant,
  tenants: [],
  csrf_token: "csrf-unit-test",
};
const draft = {
  checksum: "a".repeat(64),
  current_revision: 1,
  snapshot: {
    draft_id: "40000000-0000-4000-8000-000000000001",
    revision: 1,
    employee: {
      employee_id: employee.id,
      display_name: employee.display_name,
      business_key: "synthetic",
      owner_principal_id: "owner",
    },
    content: {
      schema_version: 1,
      position: {
        kind: "position",
        object_id: "position",
        version: 1,
        checksum: "b".repeat(64),
        scope: { tenant_id: tenant, organization_id: organization },
      },
      responsibilities: ["核验合成文件"],
      prohibited_goals: ["禁止访问业务数据"],
      escalation_rules: [],
      skills: [],
      tools: [],
      connectors: [],
      knowledge: [],
      environments: [],
      permission_policies: [],
    },
  },
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount(
  actions = ["employee_assembly:read", "employee_assembly:manage", "digital_employee:read"],
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <EmployeeAssembly principal={principal} actionCandidates={actions} />
    </QueryClientProvider>,
  );
}

function fixture(
  patch: (init: RequestInit) => Response | Promise<Response>,
  saved: unknown = draft,
  record = employee,
  assetResponse?: (url: string) => Response | undefined,
) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const json = (value: unknown, status = 200) =>
      new Response(JSON.stringify(value), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    if (init?.method === "PATCH") return await patch(init);
    if (url.endsWith("/candidates") && init?.method === "POST")
      return json(
        {
          checksum: "c".repeat(64),
          evaluation_state: "not_started",
          publication_state: "not_published",
          snapshot: {
            release_version: 9,
            draft_revision: 1,
            dependency_manifest: { nodes: [{}, {}, {}] },
          },
        },
        201,
      );
    if (url.includes("/assembly-drafts") && init?.method === "POST") return json(saved, 201);
    if (url.includes("/assembly-drafts?")) return json({ items: [saved], next_cursor: null });
    if (url.includes("/digital-employees?")) return json({ items: [record], next_cursor: null });
    if (url.endsWith(`/digital-employees/${employee.id}`)) return json(record);
    if (url.includes("/positions/"))
      return json({ version: 1, template_id: "template", template_version: 1 });
    if (url.includes("/position-templates/"))
      return json({
        items: [{ version: 1, name: "合成核验岗位", responsibilities: ["读取合成文本"] }],
      });
    if (url.includes("/employee-assembly-drafts/")) return json(saved);
    const asset = assetResponse?.(url);
    if (asset) return asset;
    throw new Error(`Unexpected fixture request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

async function openEditor() {
  fireEvent.click(await screen.findByRole("button", { name: "查看员工 synthetic" }));
  fireEvent.click(await screen.findByRole("button", { name: "继续装配" }));
  await screen.findByText("合成核验岗位");
  fireEvent.click(screen.getByText("职责边界"));
  await screen.findByRole("textbox", { name: "可接受的职责" });
}

function body(init?: RequestInit) {
  if (typeof init?.body !== "string") throw new Error("Expected a JSON request body");
  return JSON.parse(init.body) as { content: typeof draft.snapshot.content; reason: string };
}

describe("Employee assembly UI software boundaries (not real browser/API acceptance)", () => {
  it("does not request employees or assets without the assembly read action", () => {
    const fetch = fixture(() => {
      throw new Error("No write expected");
    });
    mount([]);
    expect(screen.getByText("当前身份尚未获得员工装配读取权限")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("requires the separate employee read action before requesting the roster", () => {
    const fetch = fixture(() => {
      throw new Error("No write expected");
    });
    mount(["employee_assembly:read", "employee_assembly:manage"]);
    expect(screen.getByText("当前身份缺少员工读取权限")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("does not request capability choices without their separate read actions", async () => {
    const fetch = fixture(() => {
      throw new Error("No write expected");
    });
    mount();
    await openEditor();
    fireEvent.click(screen.getByText("执行能力"));
    await screen.findByText("当前身份缺少任务流程读取权限");
    expect(screen.getByText("当前身份缺少员工技能读取权限")).toBeInTheDocument();
    expect(
      fetch.mock.calls.some(
        ([url]) => url.includes("/workflow-definitions?") || url.includes("/skills?"),
      ),
    ).toBe(false);
    expect(screen.getByRole("combobox", { name: "任务流程" })).toBeDisabled();
  });

  it("loads only the opened asset catalog and preserves the chosen model when saving", async () => {
    const model = {
      ...policyObject("model_policy"),
      tenant_id: tenant,
      organization_id: organization,
    };
    const version = policyVersion(model);
    const label = `${version.snapshot.definition.name} · v${version.snapshot.version}`;
    const reference = {
      kind: model.kind,
      object_id: model.id,
      version: version.snapshot.version,
      checksum: version.checksum,
      schema_version: 1,
      scope: version.snapshot.scope,
    };
    const json = (value: unknown) =>
      new Response(JSON.stringify(value), {
        headers: { "Content-Type": "application/json" },
      });
    const fetch = fixture(
      (init) =>
        json({
          ...draft,
          current_revision: 2,
          snapshot: { ...draft.snapshot, revision: 2, content: body(init).content },
        }),
      draft,
      employee,
      (url) => {
        if (url.includes("/model-policies?")) return json({ items: [model], next_cursor: null });
        if (url.endsWith(`/model-policies/${model.id}/versions`)) return json({ items: [version] });
        if (url.endsWith(`/model-policies/${model.id}/versions/2`)) return json(version);
        if (url.includes("/permission-policies?"))
          return json({
            items: [{ id: "software-read", tenant_id: tenant, business_key: "software.read" }],
            next_cursor: null,
          });
        if (url.endsWith("/permission-policies/software-read/versions"))
          return json({
            items: [
              {
                policy_id: "software-read",
                version: 1,
                checksum: "f".repeat(64),
                schema_version: 1,
              },
            ],
          });
        return undefined;
      },
    );
    mount([
      "employee_assembly:read",
      "employee_assembly:manage",
      "digital_employee:read",
      "model_policy:read",
      "prompt_template:read",
      "autonomy_policy:read",
      "memory_policy:read",
      "data_scope_policy:read",
      "policy:read",
    ]);
    await openEditor();
    fireEvent.click(screen.getByText("运行治理"));
    const modelControl = screen.getByRole("combobox", { name: "模型与费用策略" });
    const catalogs = () =>
      fetch.mock.calls.filter(([url]) =>
        /\/(model-policies|prompt-templates|autonomy-policies|memory-policies|data-scope-policies|permission-policies)\?/.test(
          url,
        ),
      );
    expect(catalogs()).toHaveLength(0);
    fireEvent.mouseDown(modelControl);
    fireEvent.click(await screen.findByText(label));
    await waitFor(() => expect(modelControl.closest(".ant-select")).toHaveTextContent(label));
    expect(catalogs().map(([url]) => new URL(url).pathname)).toEqual(["/api/v1/model-policies"]);
    fireEvent.change(screen.getByLabelText("本次修改或构建说明"), {
      target: { value: "采用已选模型版本" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
    await screen.findByText("草稿修订 2 已保存");
    const writes = fetch.mock.calls.filter(([, init]) => init?.method === "PATCH");
    expect(writes).toHaveLength(1);
    expect(body(writes[0]?.[1]).content).toEqual({
      ...draft.snapshot.content,
      model_policy: reference,
    });
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "权限策略" }));
    await screen.findByText("software.read · v1");
    expect(catalogs().map(([url]) => new URL(url).pathname)).toEqual([
      "/api/v1/model-policies",
      "/api/v1/permission-policies",
    ]);
  });

  it("allows viewing a disabled employee's saved drafts but disables new or modified drafts", async () => {
    fixture(
      () => {
        throw new Error("No write expected");
      },
      draft,
      { ...employee, status: "disabled" },
    );
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "查看员工 synthetic" }));
    await screen.findByText("此员工已停用");
    expect(screen.getByRole("button", { name: "新建装配草稿" })).toBeDisabled();
    fireEvent.click(await screen.findByRole("button", { name: "继续装配" }));
    await screen.findByText("合成核验岗位");
    fireEvent.click(screen.getByText("职责边界"));
    expect(await screen.findByRole("textbox", { name: "可接受的职责" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "保存草稿" })).toBeDisabled();
  });

  it("preserves local edits and CAS revision when the server rejects a conflicting save", async () => {
    const fetch = fixture(
      () =>
        new Response(
          JSON.stringify({ error: { code: "GC-CONFLICT-VERSION", message: "conflict" } }),
          { status: 409 },
        ),
    );
    mount();
    await openEditor();
    const input = screen.getByRole("textbox", { name: "可接受的职责" });
    fireEvent.change(input, { target: { value: "保留我的未保存职责" } });
    fireEvent.change(screen.getByRole("textbox", { name: "本次修改或构建说明" }), {
      target: { value: "完善职责" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
    await screen.findByText("草稿已被其他人修改。本地内容已保留，请重新载入后合并修改。");
    expect(input).toHaveValue("保留我的未保存职责");
    expect(screen.getByRole("button", { name: "重新载入" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "返回草稿列表" })).toBeDisabled();
    const write = fetch.mock.calls.find(([, init]) => init?.method === "PATCH")?.[1];
    expect(write?.headers).toMatchObject({ "If-Match": "1", "X-CSRF-Token": "csrf-unit-test" });
  });

  it("reuses the same operation key after an unknown response and shows only server revision", async () => {
    let attempts = 0;
    const fetch = fixture((init) => {
      attempts++;
      if (attempts === 1) throw new TypeError("connection lost");
      const payload = body(init);
      return new Response(
        JSON.stringify({
          ...draft,
          current_revision: 2,
          snapshot: { ...draft.snapshot, revision: 2, content: payload.content },
        }),
        { status: 200 },
      );
    });
    mount();
    await openEditor();
    fireEvent.change(screen.getByRole("textbox", { name: "可接受的职责" }), {
      target: { value: " 第一项 \n\n 第二项 " },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "本次修改或构建说明" }), {
      target: { value: "完善职责" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
    await screen.findByText("connection lost");
    fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
    await screen.findByText("草稿修订 2 已保存");
    const writes = fetch.mock.calls.filter(([, init]) => init?.method === "PATCH");
    expect(writes).toHaveLength(2);
    expect(new Headers(writes[0]?.[1]?.headers).get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
    expect(writes[0]?.[1]?.headers).toEqual(writes[1]?.[1]?.headers);
    expect(body(writes[1]?.[1]).content.responsibilities).toEqual(["第一项", "第二项"]);
    fireEvent.click(screen.getByText("候选沙箱"));
    expect(screen.getByRole("button", { name: "构建候选" })).toBeDisabled();
    fireEvent.click(screen.getByText("评测与发布"));
    expect(screen.queryByRole("button", { name: "开始三轮评测" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "查看入职与空间版本" })).toHaveAttribute(
      "href",
      `#employee-workspace-governance-${employee.id}`,
    );
  });

  it("builds only the saved candidate and displays server metadata without evaluation qualification", async () => {
    const ref = draft.snapshot.content.position;
    const saved = {
      ...draft,
      snapshot: {
        ...draft.snapshot,
        content: {
          ...draft.snapshot.content,
          workflow: { reference: { ...ref, kind: "workflow" } },
          skills: [{ reference: { ...ref, kind: "skill" } }],
          model_policy: { ...ref, kind: "model_policy" },
          autonomy_policy: { ...ref, kind: "autonomy_policy" },
          memory_policy: { ...ref, kind: "memory_policy" },
          data_scope_policy: { ...ref, kind: "data_scope_policy" },
          prompt: { ...ref, kind: "prompt" },
          permission_policies: [{ ...ref, kind: "permission_policy" }],
        },
      },
    };
    const fetch = fixture(() => {
      throw new Error("No save expected");
    }, saved);
    mount();
    await openEditor();
    fireEvent.change(screen.getByRole("textbox", { name: "本次修改或构建说明" }), {
      target: { value: "构建隔离候选" },
    });
    fireEvent.click(screen.getByText("候选沙箱"));
    fireEvent.click(screen.getByRole("button", { name: "构建候选" }));
    await screen.findByText("候选版本 9");
    expect(screen.getByText("在评测与发布步骤查询已登记运行")).toBeInTheDocument();
    expect(screen.getByText("在评测与发布步骤核对发布回执")).toBeInTheDocument();
    const write = fetch.mock.calls.find(([url]) => url.endsWith("/candidates"))?.[1];
    expect(write?.headers).toMatchObject({ "If-Match": "1", "X-CSRF-Token": "csrf-unit-test" });
    expect(body(write)).toEqual({ reason: "构建隔离候选" });
  });
});

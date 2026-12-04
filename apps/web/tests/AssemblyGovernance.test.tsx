import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AssemblyGovernance, policySummary } from "../src/AssemblyGovernance";
import { loadAssemblyPolicyPreview, type AssetReference, type Employee } from "../src/assemblyApi";

type Schemas = components["schemas"];
const employee = {
  id: "synthetic-employee",
  tenant_id: "synthetic-tenant",
  organization_id: "synthetic-org",
} as Employee;
const principal = {
  principal_id: "synthetic-author",
  actor_type: "human" as const,
  display_name: "Author",
  selected_tenant_id: employee.tenant_id,
  tenants: [],
  csrf_token: "csrf-unit-test",
};
const model: Schemas["ModelPolicyDefinition"] = {
  kind: "model_policy",
  name: "受控模型配置",
  schema_version: 1,
  primary_target: "bailian.cn.flash.20260715",
  fallback_target: "ark.cn.lite.260915",
  primary_price_version: "bailian-cn-flash-reference-20261012-v1",
  fallback_price_version: "ark-cn-lite-standard-reference-20261012-v1",
  egress_scope: "synthetic_non_sensitive_acceptance",
  max_input_tokens: 1234,
  max_output_tokens: 567,
  max_case_tokens: 10000,
  max_model_calls: 2,
  request_timeout_seconds: 20,
  connect_timeout_seconds: 5,
  max_repairs: 0,
  budgets: {
    currency: "CNY",
    scale: 1000000,
    total: 100000000,
    daily: 50000000,
    round: 10000000,
    task: 1,
  },
};
const ref: AssetReference = {
  kind: "model_policy",
  object_id: "synthetic-policy",
  version: 1,
  checksum: "a".repeat(64),
  schema_version: 1,
  scope: { tenant_id: employee.tenant_id, organization_id: employee.organization_id },
};
const snapshot = {
  kind: model.kind,
  scope: ref.scope,
  object_id: ref.object_id,
  version: 1,
  definition: model,
};
const policy = { checksum: ref.checksum, snapshot };
const otherRules: {
  definition: Schemas["RuntimePolicySnapshot"]["definition"];
  label: string;
  text: string;
}[] = [
  {
    definition: {
      kind: "autonomy_policy",
      name: "合成自治规则",
      schema_version: 1,
      maximum_level: "L3",
      high_risk_requires_approval: true,
      max_steps: 3,
      max_model_calls: 2,
      max_tool_operations: 1,
      max_automatic_seconds: 40,
    },
    label: "步骤 / 模型调用 / 工具操作上限",
    text: "3 / 2 / 1",
  },
  {
    definition: {
      kind: "memory_policy",
      name: "合成会话规则",
      schema_version: 1,
      scope_mode: "task_and_explicit_session",
      long_term_write: false,
      reads_require_current_authorization: true,
      invalidate_task_context_on_terminal: true,
    },
    label: "记忆范围",
    text: "当前任务及明确关联的会话",
  },
  {
    definition: {
      kind: "data_scope_policy",
      name: "合成数据范围",
      schema_version: 1,
      classification: "synthetic_non_sensitive",
      workspace_ids: ["synthetic-space"],
      permission_policies: [
        { ...ref, kind: "permission_policy", scope: { tenant_id: employee.tenant_id } },
      ],
    },
    label: "策略列出的业务空间",
    text: "1 个",
  },
  {
    definition: {
      kind: "prompt",
      name: "合成职责指令",
      schema_version: 1,
      instructions: "核验资料；<script>不会执行</script>",
      input_variables: ["task_input"],
    },
    label: "职责指令",
    text: "核验资料；<script>不会执行</script>",
  },
];
const content: Schemas["AssemblyContent"] = {
  schema_version: 1,
  responsibilities: [],
  prohibited_goals: [],
  escalation_rules: [],
  skills: [],
  tools: [],
  connectors: [],
  knowledge: [],
  environments: [],
  permission_policies: [],
  position: { ...ref, kind: "position" },
  model_policy: ref,
};
function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Governance preview software boundaries (not real policy/permission execution)", () => {
  it.each(otherRules)(
    "reflects the saved $definition.kind rules",
    async ({ definition, label, text }) => {
      const selected = { ...ref, kind: definition.kind };
      vi.stubGlobal(
        "fetch",
        vi.fn(() =>
          Promise.resolve(
            json({
              checksum: ref.checksum,
              snapshot: { ...snapshot, kind: definition.kind, definition },
            }),
          ),
        ),
      );
      const preview = await loadAssemblyPolicyPreview(selected, employee);
      expect(policySummary(preview)).toContainEqual([label, text]);
      expect(preview.name).toBe(definition.name);
    },
  );

  it("reads the exact selected version and displays its caps without rounding a micro-unit to zero", async () => {
    const fetch = vi.fn((url: string) => {
      expect(url.endsWith("/model-policies/synthetic-policy/versions/1")).toBe(true);
      return Promise.resolve(json(policy));
    });
    vi.stubGlobal("fetch", fetch);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AssemblyGovernance
          content={content}
          employee={employee}
          principal={principal}
          actions={["model_policy:read"]}
        />
      </QueryClientProvider>,
    );
    await screen.findByText("总额 ¥100.00；每日 ¥50.00；每轮 ¥10.00；每任务 ¥0.000001");
    expect(screen.getByText("1234 / 567")).toBeInTheDocument();
    expect(screen.getByText("引用策略不会自动授予员工权限")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("makes no policy requests without its read action", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <AssemblyGovernance
          content={content}
          employee={employee}
          principal={principal}
          actions={[]}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByText("当前身份缺少此策略的读取权限")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("hides cached rules after the server withdraws access", async () => {
    let allowed = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(
          allowed
            ? json(policy)
            : json({ error: { code: "GC-AUTHORIZATION-DENIED", message: "read withdrawn" } }, 403),
        ),
      ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AssemblyGovernance
          content={content}
          employee={employee}
          principal={principal}
          actions={["model_policy:read"]}
        />
      </QueryClientProvider>,
    );
    await screen.findByText("1234 / 567");
    allowed = false;
    fireEvent.click(screen.getByRole("button", { name: "重新查询策略" }));
    await screen.findByText("read withdrawn");
    expect(screen.queryByText("1234 / 567")).not.toBeInTheDocument();
  });

  it("does not share cached rule bodies between principals", async () => {
    let allowed = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(
          allowed
            ? json(policy)
            : json(
                { error: { code: "GC-AUTHORIZATION-DENIED", message: "other author denied" } },
                403,
              ),
        ),
      ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = (author = principal) => (
      <QueryClientProvider client={client}>
        <AssemblyGovernance
          content={content}
          employee={employee}
          principal={author}
          actions={["model_policy:read"]}
        />
      </QueryClientProvider>
    );
    const rendered = render(view());
    await screen.findByText("1234 / 567");
    allowed = false;
    rendered.rerender(view({ ...principal, principal_id: "different-author" }));
    await screen.findByText("other author denied");
    await waitFor(() => expect(screen.queryByText("1234 / 567")).not.toBeInTheDocument());
  });

  it.each(["version", "object", "kind", "checksum", "scope", "schema"])(
    "rejects a response with a different %s",
    async (changed) => {
      const response = structuredClone(policy);
      if (changed === "version") response.snapshot.version = 2;
      if (changed === "object") response.snapshot.object_id = "another-object";
      if (changed === "kind") Object.assign(response.snapshot, { kind: "memory_policy" });
      if (changed === "checksum") response.checksum = "b".repeat(64);
      if (changed === "scope")
        response.snapshot.scope = { ...ref.scope, organization_id: "foreign" };
      vi.stubGlobal(
        "fetch",
        vi.fn(() => Promise.resolve(json(response))),
      );
      await expect(
        loadAssemblyPolicyPreview(
          changed === "schema" ? { ...ref, schema_version: 2 } : ref,
          employee,
        ),
      ).rejects.toThrow("运行策略固定版本、范围或摘要不匹配");
    },
  );

  it.each([
    { scope: { ...ref.scope, tenant_id: "foreign" } },
    { scope: { ...ref.scope, organization_id: "foreign" } },
    { scope: { ...ref.scope, workspace_id: "business-workspace" } },
  ])("rejects a foreign assembly scope before requesting its body: $scope", async ({ scope }) => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    await expect(loadAssemblyPolicyPreview({ ...ref, scope }, employee)).rejects.toThrow(
      "策略不属于员工当前可装配范围",
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("pins a historical permission version instead of the current version and shows conditions as rules", async () => {
    const permissionRef = {
      ...ref,
      kind: "permission_policy" as const,
      scope: { tenant_id: employee.tenant_id },
    };
    const version: Schemas["PolicyVersionView"] = {
      policy_id: ref.object_id,
      version: 1,
      effect: "deny",
      actions: ["artifact:download"],
      conditions: { resource_owner: "actor" },
      schema_version: 1,
      checksum: ref.checksum,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        Promise.resolve(
          url.endsWith("/versions")
            ? json({
                items: [
                  version,
                  { ...version, version: 2, effect: "allow", checksum: "b".repeat(64) },
                ],
                total: 2,
              })
            : json({
                id: ref.object_id,
                tenant_id: employee.tenant_id,
                business_key: "synthetic",
                current_version: 2,
              }),
        ),
      ),
    );
    const preview = await loadAssemblyPolicyPreview(permissionRef, employee);
    expect(policySummary(preview)).toContainEqual(["规则效果", "拒绝匹配动作"]);
    expect(policySummary(preview)).toContainEqual(["匹配条件", "资源责任人：当前操作者"]);
    expect(preview.reference.version).toBe(1);
  });

  it("does not invent a default budget when the response omitted it", () => {
    const definition = { ...model };
    delete definition.budgets;
    expect(
      policySummary({ kind: "model_policy", name: definition.name, reference: ref, definition }),
    ).toContainEqual(["策略上限（人民币）", "未提供预算上限"]);
  });
});

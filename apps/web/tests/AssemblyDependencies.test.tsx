import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AssemblyDependencies } from "../src/AssemblyDependencies";
import {
  loadAssemblyDependencyPreview,
  type AssemblyContent,
  type AssetReference,
  type Capability,
  type Employee,
} from "../src/assemblyApi";

type Schemas = components["schemas"];
// Structural software fixtures only; no registered assets or native execution assertion.
const employee = {
  id: "software-employee",
  tenant_id: "software-tenant",
  organization_id: "software-org",
} as Employee;
const principal = {
  principal_id: "software-author",
  actor_type: "human" as const,
  display_name: "Author",
  selected_tenant_id: employee.tenant_id,
  tenants: [],
  csrf_token: "software-only",
};
const ref: AssetReference = {
  kind: "skill",
  object_id: "software-skill",
  version: 1,
  checksum: "a".repeat(64),
  schema_version: 1,
  scope: { tenant_id: employee.tenant_id, organization_id: employee.organization_id },
};
const capability = {
  reference: ref,
  binding_id: "software.binding.v1",
  implementation_digest: "b".repeat(64),
  input_schema_checksum: "c".repeat(64),
  output_schema_checksum: "d".repeat(64),
} satisfies Capability;
const registry: Schemas["RegistryVersionView"] = {
  checksum: ref.checksum,
  snapshot: {
    kind: "skill",
    object_id: ref.object_id,
    version: 1,
    scope: ref.scope,
    definition: {
      name: "受控核验技能",
      schema_version: 1,
      binding_id: capability.binding_id,
      implementation_digest: capability.implementation_digest,
      input_schema_checksum: capability.input_schema_checksum,
      output_schema_checksum: capability.output_schema_checksum,
      input_schema: { type: "object", properties: { file: { type: "string" } } },
      output_schema: { type: "object" },
      workflow_type: null,
      workflow_build_id: null,
      workflow_contract_version: null,
      dependencies: [],
      details: {
        summary: "核验合成文件版本",
        responsibilities: ["核对文件字节"],
        forbidden_actions: ["禁止改写源文件"],
        required_actions: ["artifact:read"],
        risk_level: "medium",
        maximum_autonomy: "L1",
        timeout_seconds: 30,
      },
    },
  },
};
const knowledgeRef: AssetReference = {
  ...ref,
  kind: "knowledge_snapshot",
  object_id: "software-knowledge",
};
const knowledge: Schemas["KnowledgeSnapshotView"] = {
  id: knowledgeRef.object_id,
  tenant_id: employee.tenant_id,
  organization_id: employee.organization_id,
  workspace_id: null,
  owner_principal_id: principal.principal_id,
  name: "Current metadata",
  business_key: "software.knowledge",
  status: "active",
  revision: 1,
  checksum: knowledgeRef.checksum,
  snapshot: {
    kind: "knowledge_snapshot",
    object_id: knowledgeRef.object_id,
    scope: knowledgeRef.scope,
    version: 1,
    definition: {
      kind: "knowledge_snapshot",
      schema_version: 1,
      name: "固定知识来源",
      items: [
        {
          item_key: "software.artifact",
          kind: "artifact",
          artifact_id: "source-artifact",
          artifact_version: 2,
          read_purpose: "assembly_reference",
          checksum: "e".repeat(64),
          data_time: "2026-10-13T03:00:00Z",
        },
        {
          item_key: "software.evidence",
          kind: "evidence",
          evidence_id: "source-evidence",
          read_purpose: "evaluation_context",
          checksum: "f".repeat(64),
          data_time: "2026-10-13T03:01:00Z",
        },
      ],
    },
  },
};
const environmentRef: AssetReference = {
  ...ref,
  kind: "connector_environment",
  object_id: "software-environment",
};
const environment: Schemas["ConnectorEnvironmentView"] = {
  id: environmentRef.object_id,
  tenant_id: employee.tenant_id,
  organization_id: employee.organization_id,
  workspace_id: null,
  owner_principal_id: principal.principal_id,
  business_key: "software.environment",
  name: "固定环境详情",
  status: "active",
  revision: 2,
  current_version: 2,
  reference: environmentRef,
  connector: { ...capability, reference: { ...ref, kind: "connector" } },
  target_key: "software.target.v1",
  target_checksum: "1".repeat(64),
  protocol_profile: "gridcrew.synthetic.documents.http.v1",
  credential_reference_configured: true,
};
const content: AssemblyContent = {
  schema_version: 1,
  position: { ...ref, kind: "position" },
  responsibilities: [],
  prohibited_goals: [],
  escalation_rules: [],
  skills: [capability],
  tools: [],
  connectors: [],
  environments: [],
  knowledge: [],
  permission_policies: [],
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function mount(overrides: Partial<Parameters<typeof AssemblyDependencies>[0]> = {}) {
  const props = {
    content,
    employee,
    principal,
    actions: ["skill:read"],
    stage: "capabilities" as const,
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <AssemblyDependencies {...props} />
    </QueryClientProvider>,
  );
  return {
    update: (next: Partial<typeof props>) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <AssemblyDependencies {...props} {...next} />
        </QueryClientProvider>,
      ),
  };
}

describe("Pinned capability and source details (software UI only)", () => {
  it("shows the exact capability rules and optional schema without running it", async () => {
    const fetch = vi.fn(() => json(registry));
    vi.stubGlobal("fetch", fetch);
    mount();
    await screen.findByText("受控核验技能");
    expect(screen.getByText("禁止改写源文件")).toBeInTheDocument();
    expect(screen.getByText("30 秒")).toBeInTheDocument();
    fireEvent.click(screen.getByText("查看输入输出契约与版本凭证"));
    await screen.findByText(capability.binding_id);
    expect(fetch.mock.calls).toHaveLength(1);
  });

  it.each([
    ["workflow", "workflow-definitions"],
    ["skill", "skills"],
    ["tool", "tools"],
    ["connector", "connectors"],
  ] as const)("reads the actual %s version path", async (kind, route) => {
    const selected = { ...capability, reference: { ...ref, kind } };
    const fetch = vi.fn(() => json({ ...registry, snapshot: { ...registry.snapshot, kind } }));
    vi.stubGlobal("fetch", fetch);
    const value = await loadAssemblyDependencyPreview(selected, employee);
    expect(value.kind).toBe("registry");
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining(`/api/v1/${route}/${ref.object_id}/versions/1`),
      expect.anything(),
    );
  });

  it("requires the workflow read action rather than the skill action", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    mount({
      content: {
        ...content,
        skills: [],
        workflow: { ...capability, reference: { ...ref, kind: "workflow" } },
      },
    });
    expect(screen.getByText("当前身份缺少此依赖的读取权限")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("shows independently identified Artifact and Evidence references without loading source bodies", async () => {
    const fetch = vi.fn(() => json(knowledge));
    vi.stubGlobal("fetch", fetch);
    mount({
      stage: "resources",
      actions: ["knowledge_snapshot:read"],
      content: { ...content, knowledge: [knowledgeRef] },
    });
    await screen.findByText("固定知识来源");
    expect(screen.getByText("成果版本")).toBeInTheDocument();
    expect(screen.getByText("审计证据")).toBeInTheDocument();
    expect(screen.getByText("source-artifact · 版本 2")).toBeInTheDocument();
    expect(screen.getByText("source-evidence")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("queries the old environment version and reports configuration without claiming health", async () => {
    const fetch = vi.fn(() => json(environment));
    vi.stubGlobal("fetch", fetch);
    mount({
      stage: "resources",
      actions: ["connector:read"],
      content: { ...content, environments: [environmentRef] },
    });
    await screen.findByText("固定环境详情");
    expect(screen.getByText("尚未实际验证")).toBeInTheDocument();
    expect(screen.getByText("已配置引用")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("/connector-environment-bindings/software-environment/versions/1"),
      expect.anything(),
    );
    expect(screen.queryByText("连接成功")).not.toBeInTheDocument();
  });

  it.each([
    { ...ref, scope: { ...ref.scope, tenant_id: "foreign" } },
    { ...ref, scope: { ...ref.scope, organization_id: "foreign" } },
    { ...ref, scope: { ...ref.scope, workspace_id: "software-space" } },
  ])(
    "rejects a selection outside the employee assembly scope before requesting its body",
    async (reference) => {
      const fetch = vi.fn();
      vi.stubGlobal("fetch", fetch);
      await expect(
        loadAssemblyDependencyPreview({ ...capability, reference }, employee),
      ).rejects.toThrow("可装配范围");
      expect(fetch).not.toHaveBeenCalled();
    },
  );

  it.each([
    { ...registry, checksum: "f".repeat(64) },
    { ...registry, snapshot: { ...registry.snapshot, version: 2 } },
    { ...registry, snapshot: { ...registry.snapshot, kind: "tool" } },
    {
      ...registry,
      snapshot: { ...registry.snapshot, scope: { ...ref.scope, organization_id: "foreign" } },
    },
    ...(
      [
        "binding_id",
        "implementation_digest",
        "input_schema_checksum",
        "output_schema_checksum",
      ] as const
    ).map((field) => ({
      ...registry,
      snapshot: {
        ...registry.snapshot,
        definition: { ...registry.snapshot.definition, [field]: "changed" },
      },
    })),
  ])(
    "rejects changed capability identity, range, SHA or concrete implementation contract",
    async (changed) => {
      vi.stubGlobal(
        "fetch",
        vi.fn(() => json(changed)),
      );
      await expect(loadAssemblyDependencyPreview(capability, employee)).rejects.toThrow("不匹配");
    },
  );

  it.each([
    { ...environment, reference: { ...environmentRef, version: 2 } },
    { ...environment, reference: { ...environmentRef, checksum: "f".repeat(64) } },
    { ...environment, tenant_id: "foreign" },
  ])("never substitutes a changed/current environment for the saved pin", async (changed) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => json(changed)),
    );
    await expect(loadAssemblyDependencyPreview(environmentRef, employee)).rejects.toThrow("不匹配");
  });

  it("rejects changed knowledge SHA and keeps source content undisclosed on failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => json({ ...knowledge, checksum: "0".repeat(64) })),
    );
    mount({
      stage: "resources",
      actions: ["knowledge_snapshot:read"],
      content: { ...content, knowledge: [knowledgeRef] },
    });
    await screen.findByText("依赖版本读取失败");
    expect(screen.queryByText("source-artifact · 版本 2")).not.toBeInTheDocument();
  });

  it("hides cached details when a refreshed source/permission read is denied", async () => {
    let denied = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        denied
          ? json({ error: { code: "GC-FORBIDDEN", message: "source permission withdrawn" } }, 403)
          : json(registry),
      ),
    );
    mount();
    await screen.findByText("禁止改写源文件");
    denied = true;
    fireEvent.click(screen.getByRole("button", { name: "刷新依赖详情" }));
    await screen.findByText("依赖版本读取失败");
    expect(screen.queryByText("禁止改写源文件")).not.toBeInTheDocument();
  });

  it("hides cached content after its read grant is removed", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => json(registry)),
    );
    const view = mount();
    await screen.findByText("禁止改写源文件");
    view.update({ actions: [] });
    expect(screen.queryByText("禁止改写源文件")).not.toBeInTheDocument();
  });

  it("keeps capability preview caches isolated by actor", async () => {
    const fetch = vi.fn(() => json(registry));
    vi.stubGlobal("fetch", fetch);
    const view = mount();
    await screen.findByText("禁止改写源文件");
    fetch.mockImplementation(() =>
      json({ error: { code: "GC-FORBIDDEN", message: "another actor" } }, 403),
    );
    view.update({ principal: { ...principal, principal_id: "other-author" } });
    await screen.findByText("依赖版本读取失败");
    expect(screen.queryByText("禁止改写源文件")).not.toBeInTheDocument();
  });
});

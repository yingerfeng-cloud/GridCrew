import type { components } from "@gridcrew/contracts";

import { request } from "./api";

type Schemas = components["schemas"];
export type AssemblyContent = Schemas["AssemblyContent"];
export type DraftView = Schemas["AssemblyDraftView"];
export type CandidateView = Schemas["AssemblyCandidateView"];
export type CandidateHistoryView = Schemas["AssemblyCandidateHistoryView"];
export type AssetReference = Schemas["AssetVersionContract"];
export type Capability = Schemas["DependencyContract"];
export type Employee = Schemas["DigitalEmployeeView"];
export type EmployeeRelease = Schemas["EmployeeReleaseView"];
export type TemplateChoice = {
  template: Schemas["PositionTemplateView"];
  version: Schemas["PositionTemplateVersionView"];
};
export type PlatformTemplate = Schemas["PlatformPositionTemplate"];
export type Choice = { label: string; reference: AssetReference; dependency?: Capability };
export type AssemblyPolicyPreview = { name: string } & (
  | {
      kind: "permission_policy";
      reference: AssetReference;
      definition: Schemas["PolicyVersionView"];
    }
  | {
      kind: Schemas["RuntimePolicySnapshot"]["kind"];
      reference: AssetReference;
      definition: Schemas["RuntimePolicySnapshot"]["definition"];
    }
);
export type AssemblyDependency = Capability | AssetReference;
export type AssemblyDependencyPreview = { name: string; reference: AssetReference } & (
  | { kind: "registry"; definition: Schemas["StoredRegistryDefinition"] }
  | { kind: "connector_environment"; environment: Schemas["ConnectorEnvironmentView"] }
  | { kind: "knowledge_snapshot"; definition: Schemas["KnowledgeDefinition"] }
);
export type ChoiceField =
  | "workflow"
  | "skills"
  | "tools"
  | "connectors"
  | "environments"
  | "knowledge"
  | "model_policy"
  | "autonomy_policy"
  | "memory_policy"
  | "data_scope_policy"
  | "prompt"
  | "permission_policies";

const routes: Record<ChoiceField, string> = {
  workflow: "workflow-definitions",
  skills: "skills",
  tools: "tools",
  connectors: "connectors",
  environments: "connector-environment-bindings",
  knowledge: "knowledge-snapshots",
  model_policy: "model-policies",
  autonomy_policy: "autonomy-policies",
  memory_policy: "memory-policies",
  data_scope_policy: "data-scope-policies",
  prompt: "prompt-templates",
  permission_policies: "permission-policies",
};

async function collection<T>(path: string): Promise<T[]> {
  const items: T[] = [];
  const seen = new Set<string>();
  let cursor: string | null = null;
  for (let page = 0; page < 50; page++) {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const value = await request<{ items: T[]; next_cursor?: string | null }>(`${path}?${query}`);
    items.push(...value.items);
    cursor = value.next_cursor ?? null;
    if (!cursor) return items;
    if (seen.has(cursor)) throw new Error("资产列表分页异常，请重新载入");
    seen.add(cursor);
  }
  throw new Error("资产列表超过本次载入上限");
}

export function listAssemblyEmployees(): Promise<Employee[]> {
  return collection<Employee>("/api/v1/digital-employees");
}

export async function loadAssemblyEmployee(id: string, tenant: string): Promise<Employee> {
  const employee = await request<Employee>(`/api/v1/digital-employees/${encodeURIComponent(id)}`);
  if (employee.id !== id || employee.tenant_id !== tenant)
    throw new Error("员工详情与当前租户或员工不一致，请重新查询");
  return employee;
}

export async function loadEmployeeActiveRelease(employee: Employee): Promise<EmployeeRelease> {
  if (!employee.active_release_id) throw new Error("员工尚未关联启用版本");
  const release = await request<EmployeeRelease>(
    `/api/v1/employee-releases/${encodeURIComponent(employee.active_release_id)}`,
  );
  if (
    release.id !== employee.active_release_id ||
    release.employee_id !== employee.id ||
    release.tenant_id !== employee.tenant_id
  )
    throw new Error("关联版本与当前租户或员工不一致，请重新查询");
  return release;
}

export async function listAssemblyTemplates(): Promise<TemplateChoice[]> {
  const templates = await collection<Schemas["PositionTemplateView"]>("/api/v1/position-templates");
  return (
    await Promise.all(
      templates
        .filter((v) => v.status === "active")
        .map(async (template) => {
          const value = await request<Schemas["PositionTemplateVersionList"]>(
            `/api/v1/position-templates/${template.id}/versions`,
          );
          return value.items.map((version) => ({ template, version }));
        }),
    )
  ).flat();
}

export async function listPlatformTemplates(): Promise<PlatformTemplate[]> {
  return (
    await request<Schemas["PlatformPositionTemplateList"]>("/api/v1/platform-position-templates")
  ).items;
}

export function importPlatformTemplate(
  source: PlatformTemplate,
  businessKey: string,
  reason: string,
  csrf: string,
  key: string,
): Promise<Schemas["PositionTemplateImportReceipt"]> {
  return request("/api/v1/position-templates/platform-imports", {
    method: "POST",
    headers: headers(csrf, key),
    body: JSON.stringify({
      source: { key: source.key, version: source.version, checksum: source.checksum },
      business_key: businessKey,
      reason,
    }),
  });
}

export interface NewAssemblyEmployee {
  templateId: string;
  templateVersion: number;
  organizationId: string;
  ownerPrincipalId: string;
  businessKey: string;
  displayName: string;
  reason: string;
}

export class AssemblyCreationError extends Error {
  constructor(
    readonly stage: "position" | "employee" | "draft",
    cause: Error,
  ) {
    const previous =
      stage === "position" ? "" : stage === "employee" ? "岗位已保存。" : "岗位和员工已保存。";
    super(`${previous}${cause.message} 可重试完成同一操作。`, { cause });
  }
}

export async function createAssemblyEmployee(
  input: NewAssemblyEmployee,
  csrf: string,
  operation: string,
): Promise<{ employee: Employee; draft: DraftView }> {
  let position: Schemas["PositionView"];
  try {
    position = await request("/api/v1/positions", {
      method: "POST",
      headers: headers(csrf, `${operation}.position`),
      body: JSON.stringify({
        template_id: input.templateId,
        template_version: input.templateVersion,
        organization_id: input.organizationId,
        business_key: `${input.businessKey}.position`,
        reason: input.reason,
      }),
    });
  } catch (error) {
    throw new AssemblyCreationError(
      "position",
      error instanceof Error ? error : new Error("岗位创建失败"),
    );
  }
  let employee: Employee;
  try {
    employee = await request("/api/v1/digital-employees", {
      method: "POST",
      headers: headers(csrf, `${operation}.employee`),
      body: JSON.stringify({
        position_id: position.id,
        owner_principal_id: input.ownerPrincipalId,
        business_key: input.businessKey,
        display_name: input.displayName,
        reason: input.reason,
      }),
    });
  } catch (error) {
    throw new AssemblyCreationError(
      "employee",
      error instanceof Error ? error : new Error("员工创建失败"),
    );
  }
  try {
    return { employee, draft: await createAssemblyDraft(employee.id, csrf, `${operation}.draft`) };
  } catch (error) {
    throw new AssemblyCreationError(
      "draft",
      error instanceof Error ? error : new Error("草稿创建失败"),
    );
  }
}

export function listAssemblyDrafts(employeeId: string): Promise<DraftView[]> {
  return collection<DraftView>(`/api/v1/digital-employees/${employeeId}/assembly-drafts`);
}

export function listAssemblyCandidates(employeeId: string): Promise<CandidateHistoryView[]> {
  return collection<CandidateHistoryView>(
    `/api/v1/digital-employees/${employeeId}/assembly-candidates`,
  );
}

export function getAssemblyCandidate(releaseId: string): Promise<CandidateHistoryView> {
  return request(`/api/v1/employee-releases/${releaseId}/assembly-snapshot`);
}

export function loadAssemblyDraft(draftId: string): Promise<DraftView> {
  return request(`/api/v1/employee-assembly-drafts/${draftId}`);
}

function headers(csrf: string, key: string, revision?: number): Record<string, string> {
  return {
    "Content-Type": "application/json",
    "X-CSRF-Token": csrf,
    "Idempotency-Key": key,
    ...(revision === undefined ? {} : { "If-Match": String(revision) }),
  };
}

export function createAssemblyDraft(
  employeeId: string,
  csrf: string,
  key: string,
): Promise<DraftView> {
  return request(`/api/v1/digital-employees/${employeeId}/assembly-drafts`, {
    method: "POST",
    headers: headers(csrf, key),
    body: JSON.stringify({ reason: "开始员工装配" }),
  });
}

export function saveAssemblyDraft(
  draft: DraftView,
  content: AssemblyContent,
  reason: string,
  csrf: string,
  key: string,
): Promise<DraftView> {
  return request(`/api/v1/employee-assembly-drafts/${draft.snapshot.draft_id}`, {
    method: "PATCH",
    headers: headers(csrf, key, draft.current_revision),
    body: JSON.stringify({ content, reason }),
  });
}

export function buildAssemblyCandidate(
  draft: DraftView,
  reason: string,
  csrf: string,
  key: string,
): Promise<CandidateView> {
  return request(`/api/v1/employee-assembly-drafts/${draft.snapshot.draft_id}/candidates`, {
    method: "POST",
    headers: headers(csrf, key, draft.current_revision),
    body: JSON.stringify({ reason }),
  });
}

export async function loadAssemblyPosition(positionId: string) {
  const position = await request<Schemas["PositionView"]>(`/api/v1/positions/${positionId}`);
  const versions = await request<Schemas["PositionTemplateVersionList"]>(
    `/api/v1/position-templates/${position.template_id}/versions`,
  );
  const template = versions.items.find((v) => v.version === position.template_version);
  if (!template) throw new Error("岗位模板版本不存在");
  return { position, template };
}

export function referenceKey(ref: AssetReference): string {
  return `${ref.kind}:${ref.object_id}:${ref.version}:${ref.checksum}`;
}

function allowedScope(scope: Schemas["AssetScopeContract"], employee: Employee) {
  return (
    scope.tenant_id === employee.tenant_id &&
    !scope.workspace_id &&
    (!scope.organization_id || scope.organization_id === employee.organization_id)
  );
}

function sameReference(actual: AssetReference, expected: AssetReference): boolean {
  return (
    referenceKey(actual) === referenceKey(expected) &&
    actual.schema_version === expected.schema_version &&
    actual.scope.tenant_id === expected.scope.tenant_id &&
    (actual.scope.organization_id ?? null) === (expected.scope.organization_id ?? null) &&
    (actual.scope.workspace_id ?? null) === (expected.scope.workspace_id ?? null)
  );
}

export async function loadAssemblyDependencyPreview(
  selected: AssemblyDependency,
  employee: Employee,
): Promise<AssemblyDependencyPreview> {
  const reference = "reference" in selected ? selected.reference : selected;
  if (!allowedScope(reference.scope, employee)) throw new Error("依赖不属于员工当前可装配范围");
  const object = encodeURIComponent(reference.object_id);
  if (reference.kind === "connector_environment") {
    const environment = await request<Schemas["ConnectorEnvironmentView"]>(
      `/api/v1/connector-environment-bindings/${object}/versions/${reference.version}`,
    );
    if (
      environment.id !== reference.object_id ||
      environment.tenant_id !== employee.tenant_id ||
      !sameReference(environment.reference, reference) ||
      (environment.organization_id ?? null) !== (reference.scope.organization_id ?? null) ||
      (environment.workspace_id ?? null) !== (reference.scope.workspace_id ?? null)
    )
      throw new Error("连接环境固定版本、范围或摘要不匹配");
    return { kind: "connector_environment", name: environment.name, reference, environment };
  }
  if (reference.kind === "knowledge_snapshot") {
    const value = await request<Schemas["KnowledgeSnapshotView"]>(
      `/api/v1/knowledge-snapshots/${object}`,
    );
    const snapshot = value.snapshot;
    const actual: AssetReference = {
      kind: snapshot.kind,
      object_id: snapshot.object_id,
      version: snapshot.version,
      schema_version: snapshot.definition.schema_version,
      scope: snapshot.scope,
      checksum: value.checksum,
    };
    if (
      value.id !== reference.object_id ||
      value.tenant_id !== employee.tenant_id ||
      !sameReference(actual, reference) ||
      snapshot.definition.kind !== "knowledge_snapshot"
    )
      throw new Error("知识快照固定版本、范围或摘要不匹配");
    return {
      kind: "knowledge_snapshot",
      name: snapshot.definition.name,
      reference,
      definition: snapshot.definition,
    };
  }
  const route = {
    skill: "skills",
    workflow: "workflow-definitions",
    tool: "tools",
    connector: "connectors",
  };
  if (!(reference.kind in route) || !("reference" in selected))
    throw new Error("此依赖没有完整能力版本契约");
  const value = await request<Schemas["RegistryVersionView"]>(
    `/api/v1/${route[reference.kind as keyof typeof route]}/${object}/versions/${reference.version}`,
  );
  const snapshot = value.snapshot,
    definition = snapshot.definition;
  const actual: AssetReference = {
    kind: snapshot.kind,
    scope: snapshot.scope,
    object_id: snapshot.object_id,
    version: snapshot.version,
    schema_version: definition.schema_version,
    checksum: value.checksum,
  };
  if (
    !sameReference(actual, reference) ||
    definition.binding_id !== selected.binding_id ||
    definition.implementation_digest !== selected.implementation_digest ||
    definition.input_schema_checksum !== selected.input_schema_checksum ||
    definition.output_schema_checksum !== selected.output_schema_checksum
  )
    throw new Error("能力固定版本、范围、摘要或实现契约不匹配");
  return { kind: "registry", name: definition.name, reference, definition };
}

export async function loadAssemblyPolicyPreview(
  reference: AssetReference,
  employee: Employee,
): Promise<AssemblyPolicyPreview> {
  if (!allowedScope(reference.scope, employee)) throw new Error("策略不属于员工当前可装配范围");
  const object = encodeURIComponent(reference.object_id);
  if (reference.kind === "permission_policy") {
    if (reference.scope.organization_id || reference.scope.workspace_id)
      throw new Error("权限策略引用范围与版本不一致");
    const [parent, versions] = await Promise.all([
      request<Schemas["PermissionPolicyView"]>(`/api/v1/permission-policies/${object}`),
      request<Schemas["PolicyVersionList"]>(`/api/v1/permission-policies/${object}/versions`),
    ]);
    const version = versions.items.find((item) => item.version === reference.version);
    if (
      parent.id !== reference.object_id ||
      parent.tenant_id !== employee.tenant_id ||
      !version ||
      version.policy_id !== reference.object_id ||
      version.checksum !== reference.checksum ||
      version.schema_version !== reference.schema_version
    )
      throw new Error("权限策略固定版本或摘要不匹配");
    return { kind: "permission_policy", name: parent.business_key, reference, definition: version };
  }
  const field = reference.kind;
  if (
    !["model_policy", "autonomy_policy", "memory_policy", "data_scope_policy", "prompt"].includes(
      field,
    )
  )
    throw new Error("此引用不是运行治理策略");
  const route = routes[field as ChoiceField];
  const value = await request<Schemas["RuntimePolicyVersionView"]>(
    `/api/v1/${route}/${object}/versions/${reference.version}`,
  );
  const snapshot = value.snapshot;
  if (
    value.checksum !== reference.checksum ||
    reference.schema_version !== 1 ||
    snapshot.object_id !== reference.object_id ||
    snapshot.version !== reference.version ||
    snapshot.kind !== field ||
    snapshot.definition.kind !== field ||
    snapshot.scope.tenant_id !== reference.scope.tenant_id ||
    (snapshot.scope.organization_id ?? null) !== (reference.scope.organization_id ?? null) ||
    (snapshot.scope.workspace_id ?? null) !== (reference.scope.workspace_id ?? null)
  )
    throw new Error("运行策略固定版本、范围或摘要不匹配");
  return {
    kind: snapshot.kind,
    name: snapshot.definition.name,
    reference,
    definition: snapshot.definition,
  };
}

export async function loadAssemblyChoices(
  field: ChoiceField,
  employee: Employee,
): Promise<Choice[]> {
  const base = `/api/v1/${routes[field]}`;
  if (field === "environments") {
    return (await collection<Schemas["ConnectorEnvironmentView"]>(base))
      .filter((v) => v.status === "active" && allowedScope(v.reference.scope, employee))
      .map((v) => ({ label: `${v.name} · v${v.reference.version}`, reference: v.reference }));
  }
  if (field === "knowledge") {
    return (await collection<Schemas["KnowledgeSnapshotView"]>(base))
      .filter((v) => v.status === "active" && allowedScope(v.snapshot.scope, employee))
      .map((v) => ({
        label: `${v.name} · v${v.snapshot.version}`,
        reference: {
          kind: "knowledge_snapshot",
          object_id: v.id,
          version: v.snapshot.version,
          checksum: v.checksum,
          schema_version: 1,
          scope: v.snapshot.scope,
        },
      }));
  }
  if (field === "permission_policies") {
    const objects = await collection<Schemas["PermissionPolicyView"]>(base);
    const lists = await Promise.all(
      objects.map(async (object) => {
        const value = await request<Schemas["PolicyVersionList"]>(`${base}/${object.id}/versions`);
        return value.items.map(
          (v): Choice => ({
            label: `${object.business_key} · v${v.version}`,
            reference: {
              kind: "permission_policy",
              object_id: v.policy_id,
              version: v.version,
              checksum: v.checksum,
              schema_version: v.schema_version,
              scope: { tenant_id: object.tenant_id },
            },
          }),
        );
      }),
    );
    return lists.flat();
  }
  const registry = ["workflow", "skills", "tools", "connectors"].includes(field);
  const objects = await collection<
    Schemas["RegistryObjectView"] | Schemas["RuntimePolicyObjectView"]
  >(base);
  const lists = await Promise.all(
    objects
      .filter(
        (v) =>
          v.status === "active" &&
          v.current_version !== null &&
          allowedScope(
            {
              tenant_id: v.tenant_id,
              organization_id: v.organization_id,
              workspace_id: v.workspace_id,
            },
            employee,
          ),
      )
      .map(async (object) => {
        if (registry) {
          const value = await request<Schemas["RegistryVersionList"]>(
            `${base}/${object.id}/versions`,
          );
          return value.items
            .filter((v) => allowedScope(v.snapshot.scope, employee))
            .map((v): Choice => {
              const s = v.snapshot;
              const reference: AssetReference = {
                kind: s.kind,
                scope: s.scope,
                object_id: s.object_id,
                version: s.version,
                checksum: v.checksum,
                schema_version: 1,
              };
              return {
                label: `${s.definition.name} · v${s.version}`,
                reference,
                dependency: {
                  reference,
                  binding_id: s.definition.binding_id,
                  implementation_digest: s.definition.implementation_digest,
                  input_schema_checksum: s.definition.input_schema_checksum,
                  output_schema_checksum: s.definition.output_schema_checksum,
                },
              };
            });
        }
        const value = await request<Schemas["RuntimePolicyVersionList"]>(
          `${base}/${object.id}/versions`,
        );
        return value.items
          .filter((v) => allowedScope(v.snapshot.scope, employee))
          .map(
            (v): Choice => ({
              label: `${v.snapshot.definition.name} · v${v.snapshot.version}`,
              reference: {
                kind: v.snapshot.kind,
                scope: v.snapshot.scope,
                object_id: v.snapshot.object_id,
                version: v.snapshot.version,
                checksum: v.checksum,
                schema_version: 1,
              },
            }),
          );
      }),
  );
  return lists.flat();
}

import type { components } from "@gridcrew/contracts";

import { createArtifact, request, requestWithHeaders, uploadArtifactVersion } from "./api";

type Schemas = components["schemas"];
export type SourceEnvironment = Schemas["ConnectorEnvironmentView"];
export type SourceDocument = Schemas["DocumentReadOutput"];
export type SourceWorkspace = Schemas["WorkspaceView"];
export type SourceRead = {
  recordId: string;
  output: SourceDocument;
  bytes: Uint8Array<ArrayBuffer>;
  text: string;
};
export type SourceProvenance = Schemas["SourceRegistrationView"];
export type SourceReadHistory = Schemas["SourceReadList"];

export function sourceReadHistory(environmentId: string): Promise<SourceReadHistory> {
  const query = new URLSearchParams({ environment_id: environmentId, limit: "20" });
  return request(`/api/v1/connector-document-reads?${query}`);
}

export async function sourceEnvironments(workspace: SourceWorkspace): Promise<SourceEnvironment[]> {
  const items: SourceEnvironment[] = [];
  const seen = new Set<string>();
  let cursor: string | null = null;
  for (let page = 0; page < 50; page++) {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const result: Schemas["ConnectorEnvironmentList"] = await request(
      `/api/v1/connector-environment-bindings?${query}`,
    );
    items.push(...result.items);
    cursor = result.next_cursor ?? null;
    if (!cursor)
      return items.filter(
        (v) =>
          v.status === "active" &&
          v.id === v.reference.object_id &&
          v.reference.kind === "connector_environment" &&
          v.connector.reference.kind === "connector" &&
          v.connector.reference.scope.tenant_id === workspace.tenant_id &&
          v.tenant_id === workspace.tenant_id &&
          (v.organization_id ?? null) === (v.reference.scope.organization_id ?? null) &&
          (v.workspace_id ?? null) === (v.reference.scope.workspace_id ?? null) &&
          v.reference.scope.tenant_id === workspace.tenant_id &&
          (!v.reference.scope.organization_id ||
            v.reference.scope.organization_id === workspace.organization_id) &&
          (!v.reference.scope.workspace_id || v.reference.scope.workspace_id === workspace.id),
      );
    if (seen.has(cursor)) throw new Error("来源环境列表分页异常");
    seen.add(cursor);
  }
  throw new Error("来源环境列表超过载入上限");
}

export async function readSource(
  environment: SourceEnvironment,
  input: Schemas["DocumentReadInput"],
  operationKey: string,
  csrf: string,
): Promise<SourceRead> {
  const result = await requestWithHeaders<SourceDocument>("/api/v1/connector-document-reads", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify({
      purpose: "registry_diagnostic",
      operation_key: operationKey,
      connector: environment.connector.reference,
      environment: environment.reference,
      input,
    }),
  });
  const output = result.data;
  const recordId = result.headers.get("X-GridCrew-Source-Read-ID");
  if (
    !recordId ||
    !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(recordId)
  )
    throw new Error("来源读取记录尚未确认，请核对服务端回执");
  if (
    output.request_key !== operationKey ||
    output.document_key !== input.document_key ||
    output.document_version !== input.document_version ||
    output.checksum !== input.expected_checksum ||
    output.service_version !== "gridcrew.synthetic-document-service.v1" ||
    !Number.isInteger(output.size_bytes) ||
    output.size_bytes < 1 ||
    output.size_bytes > 65536 ||
    !["text/plain", "application/json"].includes(output.media_type) ||
    output.content_base64.length > 87384
  )
    throw new Error("来源回执与所选资料版本不匹配");
  let bytes: Uint8Array<ArrayBuffer>;
  try {
    bytes = Uint8Array.from(atob(output.content_base64), (c) => c.charCodeAt(0));
  } catch {
    throw new Error("来源字节编码不合法");
  }
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  if (bytes.length !== output.size_bytes || digest !== output.checksum)
    throw new Error("来源字节或摘要核验失败");
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw new Error("来源不是完整 UTF-8 文本");
  }
  return { recordId, output, bytes, text };
}

export async function associateSource(
  read: { recordId: string; output: Pick<SourceDocument, "checksum"> },
  uploaded: Schemas["ArtifactUploadView"],
  csrf: string,
): Promise<SourceProvenance> {
  const result = await request<SourceProvenance>("/api/v1/connector-source-registrations", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify({
      source_read_id: read.recordId,
      artifact: {
        artifact_id: uploaded.artifact.id,
        artifact_version: uploaded.artifact_version.version,
        checksum: read.output.checksum,
      },
    }),
  });
  if (
    result.source_read_id !== read.recordId ||
    result.artifact.artifact_id !== uploaded.artifact.id ||
    result.artifact.artifact_version !== uploaded.artifact_version.version ||
    result.artifact.checksum !== read.output.checksum ||
    result.tenant_id !== uploaded.artifact.tenant_id ||
    result.organization_id !== uploaded.artifact.organization_id ||
    result.workspace_id !== uploaded.artifact.workspace_id
  )
    throw new Error("来源关联回执与当前资料版本不匹配");
  return result;
}

export type SourceIntentProgress = Schemas["SourceIntentProgress"];
export type SourceIntentList = Schemas["SourceIntentList"];

export async function createSourceIntent(
  read: SourceRead,
  workspace: SourceWorkspace,
  businessKey: string,
  title: string,
  operationKey: string,
  actorId: string,
  csrf: string,
): Promise<Schemas["SourceIntentView"]> {
  const result = await request<Schemas["SourceIntentView"]>("/api/v1/connector-source-intents", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify({
      operation_key: operationKey,
      source_read_id: read.recordId,
      workspace_id: workspace.id,
      business_key: businessKey,
      title,
    }),
  });
  if (
    result.operation_key !== operationKey ||
    result.source_read_id !== read.recordId ||
    result.workspace_id !== workspace.id ||
    result.organization_id !== workspace.organization_id ||
    result.tenant_id !== workspace.tenant_id ||
    result.actor_id !== actorId ||
    result.business_key !== businessKey ||
    result.title !== title
  )
    throw new Error("登记意图回执与当前参数不匹配");
  return result;
}

export function sourceIntents(): Promise<SourceIntentList> {
  return request("/api/v1/connector-source-intents?limit=20");
}

export function validateIntentProgress(
  value: SourceIntentProgress,
  tenantId: string,
  actorId: string,
): void {
  const { intent, source, workspace, artifact, upload, provenance } = value;
  if (
    intent.tenant_id !== tenantId ||
    intent.actor_id !== actorId ||
    source.tenant_id !== tenantId ||
    source.actor_id !== actorId ||
    intent.source_read_id !== source.id ||
    intent.workspace_id !== workspace.id ||
    workspace.tenant_id !== tenantId ||
    intent.organization_id !== workspace.organization_id ||
    workspace.status !== "active" ||
    source.environment.scope.tenant_id !== tenantId ||
    (source.environment.scope.organization_id &&
      source.environment.scope.organization_id !== workspace.organization_id) ||
    (source.environment.scope.workspace_id &&
      source.environment.scope.workspace_id !== workspace.id)
  )
    throw new Error("登记记录与当前身份、来源或空间不匹配");
  if (
    artifact &&
    (artifact.tenant_id !== tenantId ||
      artifact.organization_id !== workspace.organization_id ||
      artifact.workspace_id !== workspace.id ||
      artifact.business_key !== intent.business_key)
  )
    throw new Error("登记记录与当前成果不匹配");
  if (
    upload &&
    (!artifact ||
      upload.artifact.id !== artifact.id ||
      upload.artifact.tenant_id !== tenantId ||
      upload.artifact.organization_id !== workspace.organization_id ||
      upload.artifact.workspace_id !== workspace.id ||
      upload.artifact_version.artifact_id !== artifact.id ||
      upload.artifact_version.checksum !== source.input.expected_checksum ||
      upload.artifact_version.size_bytes !== source.size_bytes ||
      upload.artifact_version.media_type !== source.media_type ||
      upload.evidence.tenant_id !== tenantId ||
      upload.evidence.workspace_id !== workspace.id ||
      upload.evidence.organization_id !== workspace.organization_id ||
      upload.evidence.checksum !== source.input.expected_checksum)
  )
    throw new Error("登记记录与真实上传回执不匹配");
  if (
    provenance &&
    (!upload ||
      provenance.source_read_id !== source.id ||
      provenance.tenant_id !== tenantId ||
      provenance.actor_id !== actorId ||
      provenance.artifact.artifact_id !== upload.artifact.id ||
      provenance.artifact.artifact_version !== upload.artifact_version.version ||
      provenance.artifact.checksum !== source.input.expected_checksum)
  )
    throw new Error("登记记录与来源关联不匹配");
}

export async function resumeSourceIntent(
  intentId: string,
  tenantId: string,
  actorId: string,
  actions: string[],
  csrf: string,
): Promise<SourceIntentProgress> {
  const value = await request<SourceIntentProgress>(
    `/api/v1/connector-source-intents/${encodeURIComponent(intentId)}`,
  );
  validateIntentProgress(value, tenantId, actorId);
  if (value.upload?.state === "committed") return value;
  if (value.upload?.state === "failed") throw new Error("原上传已失败，请核对服务端记录后处理");
  if (
    !actions.includes("connector:test") ||
    !actions.includes("artifact:create_version") ||
    (!value.artifact && !actions.includes("artifact:create"))
  )
    throw new Error("继续登记需要来源测试和对应成果写入权限");
  const ref = value.source.environment;
  const environment = await request<SourceEnvironment>(
    `/api/v1/connector-environment-bindings/${ref.object_id}/versions/${ref.version}`,
  );
  if (
    environment.reference.checksum !== ref.checksum ||
    environment.reference.object_id !== ref.object_id ||
    environment.reference.version !== ref.version ||
    environment.tenant_id !== tenantId
  )
    throw new Error("原来源环境版本尚未确认");
  const read = await readSource(environment, value.source.input, value.source.operation_key, csrf);
  if (read.recordId !== value.source.id) throw new Error("重读来源未返回原读取记录");
  const uploaded = await registerSource(
    read,
    value.workspace,
    value.intent.business_key,
    value.intent.title,
    { key: value.intent.operation_key, artifact: value.artifact ?? undefined },
    csrf,
  );
  const result = { ...value, artifact: uploaded.artifact, upload: uploaded };
  validateIntentProgress(result, tenantId, actorId);
  return result;
}

export type SourceRegistrationAttempt = {
  key: string;
  artifact?: Schemas["ArtifactView"];
};

export async function registerSource(
  read: SourceRead,
  workspace: SourceWorkspace,
  businessKey: string,
  title: string,
  attempt: SourceRegistrationAttempt,
  csrf: string,
): Promise<Schemas["ArtifactUploadView"]> {
  if (!attempt.artifact)
    attempt.artifact = await createArtifact(
      { workspace_id: workspace.id, business_key: businessKey, title },
      csrf,
      `${attempt.key}.artifact`,
    );
  const artifact = attempt.artifact;
  if (
    artifact.tenant_id !== workspace.tenant_id ||
    artifact.organization_id !== workspace.organization_id ||
    artifact.workspace_id !== workspace.id ||
    artifact.business_key !== businessKey
  )
    throw new Error("创建回执与当前空间或资料标识不匹配");
  const extension = read.output.media_type === "application/json" ? "json" : "txt";
  const file = new File(
    [read.bytes],
    `${read.output.document_key}.v${read.output.document_version}.${extension}`,
    { type: read.output.media_type },
  );
  const uploaded = await uploadArtifactVersion(artifact.id, file, csrf, `${attempt.key}.version`);
  if (
    uploaded.artifact.id !== artifact.id ||
    uploaded.artifact.tenant_id !== workspace.tenant_id ||
    uploaded.artifact.organization_id !== workspace.organization_id ||
    uploaded.artifact.workspace_id !== workspace.id ||
    uploaded.artifact_version.artifact_id !== artifact.id ||
    uploaded.artifact_version.checksum !== read.output.checksum ||
    uploaded.artifact_version.size_bytes !== read.bytes.length ||
    uploaded.artifact_version.media_type !== read.output.media_type ||
    uploaded.evidence.tenant_id !== workspace.tenant_id ||
    uploaded.evidence.workspace_id !== workspace.id ||
    uploaded.evidence.organization_id !== workspace.organization_id ||
    uploaded.evidence.checksum !== read.output.checksum
  )
    throw new Error("上传回执与来源字节、资料或空间不匹配；请核对已保存记录");
  return uploaded;
}

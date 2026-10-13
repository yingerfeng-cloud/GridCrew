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
  read: SourceRead,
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

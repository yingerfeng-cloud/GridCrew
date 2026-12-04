import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createHash, webcrypto } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SourceRegistrationRecovery } from "../src/SourceRegistrationRecovery";
import { resumeSourceIntent } from "../src/sourceRegistrationApi";

type Schemas = components["schemas"];
const bytes = new TextEncoder().encode("续办合成资料");
const sha = createHash("sha256").update(bytes).digest("hex");
const sourceId = "b383d83a-6365-4d35-a89c-ecf3bb98b316";
const principal = {
  principal_id: "actor",
  actor_type: "human" as const,
  display_name: "Fixture",
  selected_tenant_id: "tenant",
  tenants: [],
  csrf_token: "csrf-software",
};
const actions = [
  "workspace:read",
  "connector:read",
  "connector:test",
  "artifact:read",
  "artifact:download",
  "artifact:create",
  "artifact:create_version",
  "evidence:read",
  "evidence:create",
  "artifact_evidence:link",
];
const workspace: Schemas["WorkspaceView"] = {
  id: "workspace",
  tenant_id: "tenant",
  organization_id: "org",
  business_key: "fixture.workspace",
  name: "Fixture",
  status: "active",
  version: 1,
};
const ref: Schemas["AssetVersionContract"] = {
  kind: "connector_environment",
  object_id: "environment",
  version: 1,
  checksum: "a".repeat(64),
  schema_version: 1,
  scope: { tenant_id: "tenant", organization_id: "org" },
};
const source: Schemas["SourceReadView"] = {
  id: sourceId,
  tenant_id: "tenant",
  actor_id: "actor",
  purpose: "registry_diagnostic",
  operation_key: "original.read",
  environment: ref,
  connector: { ...ref, kind: "connector", object_id: "connector" },
  input: { document_key: "fixture.source", document_version: 1, expected_checksum: sha },
  request_checksum: "b".repeat(64),
  response_checksum: "c".repeat(64),
  receipt_id: "receipt",
  service_version: "gridcrew.synthetic-document-service.v1",
  size_bytes: bytes.length,
  media_type: "text/plain",
  data_time: "2026-10-13T00:00:00Z",
  observed_at: "2026-10-13T00:01:00Z",
};
const artifact: Schemas["ArtifactView"] = {
  id: "artifact",
  tenant_id: "tenant",
  organization_id: "org",
  workspace_id: "workspace",
  business_key: "fixture.source",
  title: "续办资料",
  status: "active",
  current_version: 1,
  version: 1,
};
const upload: Schemas["ArtifactUploadView"] = {
  upload_id: "upload",
  operation_id: "original-upload-operation",
  state: "committed",
  artifact,
  artifact_version: {
    artifact_id: "artifact",
    version: 1,
    checksum: sha,
    media_type: "text/plain",
    size_bytes: bytes.length,
    storage_status: "available",
    scan_status: "clean",
    created_by: "actor",
  },
  evidence: {
    id: "original-upload-evidence",
    tenant_id: "tenant",
    organization_id: "org",
    workspace_id: "workspace",
    actor_id: "actor",
    checksum: sha,
    source_kind: "artifact_upload",
    source: "fixture",
    request_id: null,
    service_or_model_version: null,
    data_time: null,
    correlation_id: "fixture",
    trace_id: "a".repeat(32),
    schema_version: 1,
    verification_status: "verified",
    verification_details: {},
    created_at: "2026-10-13T00:02:00Z",
  },
};
const progress: Schemas["SourceIntentProgress"] = {
  intent: {
    id: "intent",
    tenant_id: "tenant",
    actor_id: "actor",
    organization_id: "org",
    workspace_id: "workspace",
    source_read_id: sourceId,
    operation_key: "original.registration",
    business_key: artifact.business_key,
    title: artifact.title,
    purpose: "registry_diagnostic",
    created_at: "2026-10-13T00:01:00Z",
  },
  source,
  workspace,
  artifact,
  upload,
  provenance: null,
};
const environment: Schemas["ConnectorEnvironmentView"] = {
  id: "environment",
  tenant_id: "tenant",
  organization_id: "org",
  workspace_id: null,
  owner_principal_id: "actor",
  business_key: "fixture.environment",
  name: "Fixture",
  status: "active",
  revision: 1,
  current_version: 1,
  reference: ref,
  connector: { reference: source.connector },
  target_key: "fixture.target",
  target_checksum: "d".repeat(64),
  protocol_profile: "gridcrew.synthetic.documents.http.v1",
  credential_reference_configured: true,
};
const json = (value: unknown) =>
  new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json", "X-GridCrew-Source-Read-ID": sourceId },
  });
function responses(value = progress, visible = () => true) {
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    if (url.includes("/connector-source-intents?"))
      return json({ items: visible() ? [value] : [], has_more: false });
    if (url.endsWith("/connector-source-intents/intent")) return json(value);
    if (url.endsWith("/connector-environment-bindings/environment/versions/1"))
      return json(environment);
    if (url.endsWith("/connector-document-reads")) {
      const body = JSON.parse(init?.body as string) as { operation_key: string };
      return json({
        request_key: body.operation_key,
        receipt_id: source.receipt_id,
        service_version: source.service_version,
        document_key: source.input.document_key,
        document_version: 1,
        checksum: sha,
        size_bytes: bytes.length,
        media_type: "text/plain",
        content_base64: Buffer.from(bytes).toString("base64"),
        data_time: source.data_time,
      });
    }
    if (url.endsWith("/artifacts/artifact/versions")) return json(upload);
    throw new Error(`Unexpected software request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("crypto", webcrypto);
  return fetch;
}
function mount(grants = actions) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <SourceRegistrationRecovery principal={principal} actions={grants} />
    </QueryClientProvider>,
  );
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Registration recovery software boundaries; no native browser/database proof", () => {
  it("hides cached detailed receipts when a fresh listing no longer authorizes the intent", async () => {
    let permitted = true;
    responses(progress, () => permitted);
    mount();
    await screen.findByText("续办资料");
    fireEvent.click(screen.getByRole("button", { name: "查询并继续" }));
    await screen.findByText("original-upload-evidence");
    const refresh = await screen.findByRole("button", { name: "刷新登记记录" });
    permitted = false;
    fireEvent.click(refresh);
    await screen.findByText("暂无可读取的登记记录");
    expect(screen.queryByText("original-upload-evidence")).not.toBeInTheDocument();
  });
  it("queries committed receipts after remount without rereading or uploading source bytes", async () => {
    const fetch = responses();
    const first = mount();
    await screen.findByText("续办资料");
    first.unmount();
    mount();
    await screen.findByText("续办资料");
    fireEvent.click(screen.getByRole("button", { name: "查询并继续" }));
    await screen.findByText("original-upload-evidence");
    expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });
  it("continues pending upload with original read and upload keys, without creating another Artifact", async () => {
    const fetch = responses({
      ...progress,
      upload: {
        ...upload,
        state: "pending_storage",
        artifact_version: { ...upload.artifact_version, storage_status: "pending_storage" },
      },
    });
    const result = await resumeSourceIntent(
      "intent",
      "tenant",
      "actor",
      actions,
      principal.csrf_token,
    );
    expect(result.upload?.operation_id).toBe(upload.operation_id);
    const write = fetch.mock.calls.find(([url]) => url.endsWith("/artifacts/artifact/versions"));
    expect(new Headers(write?.[1]?.headers).get("Idempotency-Key")).toBe(
      "original.registration.version",
    );
    const read = fetch.mock.calls.find(([url]) => url.endsWith("/connector-document-reads"));
    const readBody = JSON.parse(read?.[1]?.body as string) as { operation_key: string };
    expect(readBody.operation_key).toBe("original.read");
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/artifacts"))).toBe(false);
  });
  it("blocks pending work after source test permission is removed", async () => {
    const fetch = responses({ ...progress, upload: null });
    await expect(
      resumeSourceIntent(
        "intent",
        "tenant",
        "actor",
        actions.filter((v) => v !== "connector:test"),
        principal.csrf_token,
      ),
    ).rejects.toThrow("权限");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("refuses another actor's projection before any source or storage write", async () => {
    const fetch = responses({ ...progress, intent: { ...progress.intent, actor_id: "other" } });
    await expect(
      resumeSourceIntent("intent", "tenant", "actor", actions, principal.csrf_token),
    ).rejects.toThrow("当前身份");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("does not query registration metadata without independent read grants", () => {
    const fetch = responses();
    mount(actions.filter((v) => v !== "evidence:read"));
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.queryByText("继续资料登记")).not.toBeInTheDocument();
  });
});

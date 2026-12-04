import type { components } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createHash, webcrypto } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SourceRegistration } from "../src/SourceRegistration";
import {
  readSource,
  registerSource,
  sourceEnvironments,
  type SourceRegistrationAttempt,
} from "../src/sourceRegistrationApi";

type Schemas = components["schemas"];
const bytes = new TextEncoder().encode("合成资料版本一");
const checksum = createHash("sha256").update(bytes).digest("hex");
const readRecordId = "33e5cb89-7934-4c3b-b83f-2c852560b2a3";
const workspace: Schemas["WorkspaceView"] = {
  id: "workspace",
  tenant_id: "tenant",
  organization_id: "organization",
  name: "验收空间",
  status: "active",
  business_key: "software.space",
  version: 1,
};
const ref: Schemas["AssetVersionContract"] = {
  kind: "connector_environment",
  object_id: "environment",
  version: 1,
  checksum: "a".repeat(64),
  schema_version: 1,
  scope: { tenant_id: workspace.tenant_id, organization_id: workspace.organization_id },
};
const environment: Schemas["ConnectorEnvironmentView"] = {
  id: "environment",
  tenant_id: "tenant",
  organization_id: "organization",
  workspace_id: null,
  owner_principal_id: "owner",
  business_key: "software.environment",
  name: "受控合成环境",
  status: "active",
  revision: 1,
  current_version: 1,
  reference: ref,
  connector: { reference: { ...ref, kind: "connector", object_id: "connector" } },
  target_key: "software.target",
  target_checksum: "b".repeat(64),
  protocol_profile: "gridcrew.synthetic.documents.http.v1",
  credential_reference_configured: true,
};
const output: Schemas["DocumentReadOutput"] = {
  request_key: "source.software",
  receipt_id: "service-receipt",
  service_version: "gridcrew.synthetic-document-service.v1",
  document_key: "source.alpha",
  document_version: 1,
  checksum,
  media_type: "text/plain",
  size_bytes: bytes.length,
  content_base64: Buffer.from(bytes).toString("base64"),
  data_time: "2026-10-13T00:00:00Z",
};
const artifact: Schemas["ArtifactView"] = {
  id: "artifact",
  tenant_id: "tenant",
  organization_id: "organization",
  workspace_id: "workspace",
  business_key: "source.alpha",
  title: "资料",
  status: "active",
  current_version: null,
  version: 1,
};
const uploaded: Schemas["ArtifactUploadView"] = {
  artifact,
  artifact_version: {
    artifact_id: artifact.id,
    version: 1,
    checksum,
    media_type: "text/plain",
    size_bytes: bytes.length,
    scan_status: "clean",
    storage_status: "available",
    created_by: "owner",
  },
  evidence: {
    id: "upload-evidence",
    tenant_id: "tenant",
    organization_id: "organization",
    workspace_id: "workspace",
    actor_id: "owner",
    checksum,
    source_kind: "artifact_upload",
    source: "software",
    request_id: null,
    service_or_model_version: null,
    data_time: null,
    correlation_id: "software",
    trace_id: "a".repeat(32),
    created_at: "2026-10-13T00:00:00Z",
    schema_version: 1,
    verification_status: "verified",
    verification_details: {},
  },
  operation_id: "upload-operation",
  upload_id: "upload",
  state: "committed",
};
const principal = {
  principal_id: "human",
  actor_type: "human" as const,
  display_name: "Author",
  selected_tenant_id: "tenant",
  tenants: [],
  csrf_token: "csrf-unit-test",
};
const history: Schemas["SourceReadView"] = {
  id: "persisted-read-record",
  tenant_id: "tenant",
  actor_id: "human",
  purpose: "registry_diagnostic",
  operation_key: output.request_key,
  connector: environment.connector.reference,
  environment: ref,
  input: { document_key: output.document_key, document_version: 1, expected_checksum: checksum },
  request_checksum: "c".repeat(64),
  response_checksum: "d".repeat(64),
  receipt_id: output.receipt_id,
  service_version: output.service_version,
  media_type: output.media_type,
  size_bytes: output.size_bytes,
  data_time: output.data_time,
  observed_at: "2026-10-13T00:01:00Z",
};
const actions = [
  "workspace:read",
  "connector:read",
  "connector:test",
  "artifact:create",
  "artifact:create_version",
  "artifact:read",
  "artifact:download",
  "evidence:create",
  "evidence:read",
  "artifact_evidence:link",
];
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json", "X-GridCrew-Source-Read-ID": readRecordId },
  });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function mount(grants = actions) {
  vi.stubGlobal("crypto", webcrypto);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <SourceRegistration principal={principal} actions={grants} />
    </QueryClientProvider>,
  );
  return {
    update: (next: string[]) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <SourceRegistration principal={principal} actions={next} />
        </QueryClientProvider>,
      ),
    client,
  };
}
function responses(uploadResponse: (init: RequestInit) => Response = () => json(uploaded)) {
  const fetch = vi.fn((url: string, init?: RequestInit) => {
    if (url.includes("/workspaces?"))
      return json({ items: [workspace], total: 1, next_cursor: null });
    if (url.includes("/connector-environment-bindings?"))
      return json({ items: [environment], total: 1, next_cursor: null });
    if (url.includes("/connector-document-reads?"))
      return json({ items: [history], has_more: true });
    if (url.includes("/connector-source-intents?")) return json({ items: [], has_more: false });
    if (url.endsWith("/connector-source-intents"))
      return json({
        ...JSON.parse(init?.body as string),
        id: "intent",
        tenant_id: "tenant",
        actor_id: "human",
        organization_id: "organization",
        purpose: "registry_diagnostic",
        created_at: "2026-10-13T00:04:00Z",
      });
    if (url.endsWith("/connector-document-reads")) {
      const body = JSON.parse(init?.body as string) as { operation_key: string };
      return json({ ...output, request_key: body.operation_key });
    }
    if (url.endsWith("/artifacts")) return json(artifact, 201);
    if (url.endsWith("/artifacts/artifact/versions")) return uploadResponse(init ?? {});
    if (url.endsWith("/connector-source-registrations"))
      return json({
        id: "source-registration",
        tenant_id: "tenant",
        organization_id: "organization",
        workspace_id: "workspace",
        actor_id: "human",
        purpose: "registry_diagnostic",
        source_read_id: readRecordId,
        artifact: { artifact_id: artifact.id, artifact_version: 1, checksum },
        evidence_id: "source-evidence",
        evidence_verification_status: "verified",
        link_id: "source-link",
        link_status: "active",
        created_at: "2026-10-13T00:05:00Z",
      });
    throw new Error(`Unexpected software request ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}
async function review() {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "资料登记空间" }));
  fireEvent.click(await screen.findByText("验收空间"));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "资料来源环境" }));
  fireEvent.click(await screen.findByText("受控合成环境 · 环境版本 1"));
  fireEvent.change(screen.getByRole("textbox", { name: "来源资料标识" }), {
    target: { value: "source.alpha" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "来源预期摘要" }), {
    target: { value: checksum },
  });
  fireEvent.click(screen.getByRole("button", { name: "读取并核对来源" }));
  await screen.findByText("合成资料版本一");
  fireEvent.change(screen.getByRole("textbox", { name: "登记资料标识" }), {
    target: { value: "source.alpha" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "登记资料标题" }), {
    target: { value: "资料" },
  });
}

describe("Source registration UI software boundaries (no native API/browser proof)", () => {
  it("requires a server read record before offering registration", async () => {
    vi.stubGlobal("crypto", webcrypto);
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Response(JSON.stringify(output), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    await expect(
      readSource(
        environment,
        { document_key: output.document_key, document_version: 1, expected_checksum: checksum },
        output.request_key,
        principal.csrf_token,
      ),
    ).rejects.toThrow("来源读取记录尚未确认");
  });
  it("separates source Evidence from upload Evidence and submits only exact server references", async () => {
    const fetch = responses();
    mount();
    await review();
    fireEvent.click(screen.getByRole("button", { name: "保存为资料版本" }));
    await screen.findByText("资料版本已保存");
    expect(screen.queryByText("来源证据已关联")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "核对并关联来源证据" }));
    await screen.findByText("来源证据已关联");
    expect(screen.getByText("upload-evidence")).toBeInTheDocument();
    expect(screen.getByText("source-evidence")).toBeInTheDocument();
    const call = fetch.mock.calls.find(([url]) => url.endsWith("/connector-source-registrations"));
    expect(JSON.parse(call?.[1]?.body as string)).toEqual({
      source_read_id: readRecordId,
      artifact: { artifact_id: artifact.id, artifact_version: 1, checksum },
    });
  });
  it("does not request a source association without independent evidence permissions", async () => {
    const fetch = responses();
    mount(actions.filter((v) => v !== "evidence:create"));
    await review();
    fireEvent.click(screen.getByRole("button", { name: "保存为资料版本" }));
    await screen.findByText("资料版本已保存");
    expect(screen.getByRole("button", { name: "核对并关联来源证据" })).toBeDisabled();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/connector-source-registrations"))).toBe(
      false,
    );
  });
  it("loads server metadata with read grants and never reads source bytes to display history", async () => {
    const fetch = responses();
    mount(actions.filter((v) => v !== "connector:test"));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "资料登记空间" }));
    fireEvent.click(await screen.findByText("验收空间"));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "资料来源环境" }));
    fireEvent.click(await screen.findByText("受控合成环境 · 环境版本 1"));
    await screen.findByText("persisted-read-record");
    expect(screen.getByText("还有更早的读取记录，本页仅展示最近记录。")).toBeInTheDocument();
    expect(
      fetch.mock.calls.some(
        ([url, init]) => url.endsWith("/connector-document-reads") && init?.method === "POST",
      ),
    ).toBe(false);
    expect(screen.queryByText("合成资料版本一")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Expand row" }));
    expect(await screen.findByText("service-receipt")).toBeInTheDocument();
  });
  it("hides server history after source read permission is removed", async () => {
    responses();
    const view = mount();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "资料登记空间" }));
    fireEvent.click(await screen.findByText("验收空间"));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "资料来源环境" }));
    fireEvent.click(await screen.findByText("受控合成环境 · 环境版本 1"));
    await screen.findByText("persisted-read-record");
    view.update(actions.filter((v) => v !== "connector:read"));
    expect(screen.queryByText("persisted-read-record")).not.toBeInTheDocument();
  });
  it("requires connector diagnostic permission before any source I/O", () => {
    const fetch = responses();
    mount(actions.filter((v) => v !== "connector:test"));
    expect(screen.getByRole("button", { name: "读取并核对来源" })).toBeDisabled();
    expect(screen.getByText("读取来源还需 connector:test 权限")).toBeInTheDocument();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/connector-document-reads"))).toBe(false);
  });
  it("hides read bytes after the corresponding permission is removed", async () => {
    responses();
    const view = mount();
    await review();
    view.update(actions.filter((v) => v !== "connector:test"));
    expect(screen.queryByText("合成资料版本一")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "保存为资料版本" })).not.toBeInTheDocument();
  });
  it("does not query workspaces or environments without independent read grants", () => {
    const fetch = responses();
    mount([]);
    expect(screen.getByText("当前身份缺少空间或连接器读取权限")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });
  it("shows actual returned Artifact/upload Evidence and preserves source receipt separately", async () => {
    responses();
    mount();
    await review();
    fireEvent.click(screen.getByRole("button", { name: "保存为资料版本" }));
    await screen.findByText("资料版本已保存");
    expect(screen.getByText("upload-evidence")).toBeInTheDocument();
    expect(screen.getByText("service-receipt")).toBeInTheDocument();
    expect(screen.queryByText("评测通过")).not.toBeInTheDocument();
  });
  it("keeps pending storage visible and resumes with the same create/upload identity", async () => {
    const keys: (string | null)[] = [];
    const fetch = responses((init) => {
      keys.push(new Headers(init.headers).get("Idempotency-Key"));
      return keys.length === 1
        ? json({
            ...uploaded,
            state: "pending_storage",
            artifact_version: { ...uploaded.artifact_version, storage_status: "pending_storage" },
          })
        : json(uploaded);
    });
    mount();
    await review();
    fireEvent.click(screen.getByRole("button", { name: "保存为资料版本" }));
    await screen.findByText("版本尚待存储确认");
    fireEvent.click(screen.getByRole("button", { name: "继续同一登记" }));
    await screen.findByText("资料版本已保存");
    expect(keys[0]).toBe(keys[1]);
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/artifacts"))).toHaveLength(1);
  });
  it("retains partial creation and upload key after a lost upload response", async () => {
    const keys: (string | null)[] = [];
    const fetch = responses((init) => {
      keys.push(new Headers(init.headers).get("Idempotency-Key"));
      if (keys.length === 1) throw new Error("response lost");
      return json(uploaded);
    });
    mount();
    await review();
    fireEvent.click(screen.getByRole("button", { name: "保存为资料版本" }));
    await screen.findByText("资料记录已创建。response lost");
    fireEvent.click(screen.getByRole("button", { name: "继续同一登记" }));
    await screen.findByText("资料版本已保存");
    expect(keys[0]).toBe(keys[1]);
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/artifacts"))).toHaveLength(1);
  });
  it("does not save without both Artifact creation and version permissions", async () => {
    const fetch = responses();
    mount(actions.filter((v) => v !== "artifact:create_version"));
    await review();
    expect(screen.getByRole("button", { name: "保存为资料版本" })).toBeDisabled();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/artifacts"))).toBe(false);
  });
  it("hides success when upload references or source checksum disagree", async () => {
    responses(() =>
      json({ ...uploaded, evidence: { ...uploaded.evidence, checksum: "0".repeat(64) } }),
    );
    mount();
    await review();
    fireEvent.click(screen.getByRole("button", { name: "保存为资料版本" }));
    await screen.findByText("资料登记未完成");
    expect(screen.queryByText("资料版本已保存")).not.toBeInTheDocument();
  });
  it("requires actual source bytes to match expected SHA before any Artifact write", async () => {
    vi.stubGlobal("crypto", webcrypto);
    const fetch = vi.fn(() =>
      json({ ...output, content_base64: Buffer.from("tampered").toString("base64") }),
    );
    vi.stubGlobal("fetch", fetch);
    await expect(
      readSource(
        environment,
        { document_key: output.document_key, document_version: 1, expected_checksum: checksum },
        output.request_key,
        principal.csrf_token,
      ),
    ).rejects.toThrow("字节或摘要");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("rejects another tenant's creation reply before uploading any bytes", async () => {
    const fetch = vi.fn(() => json({ ...artifact, tenant_id: "foreign" }));
    vi.stubGlobal("fetch", fetch);
    const attempt: SourceRegistrationAttempt = { key: "software.operation" };
    await expect(
      registerSource(
        { recordId: readRecordId, output, bytes, text: "合成资料版本一" },
        workspace,
        artifact.business_key,
        artifact.title,
        attempt,
        principal.csrf_token,
      ),
    ).rejects.toThrow("当前空间");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("crops environment candidates outside the chosen workspace or tenant", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        json({
          items: [
            environment,
            {
              ...environment,
              id: "foreign",
              reference: { ...ref, scope: { ...ref.scope, workspace_id: "other-space" } },
            },
          ],
          next_cursor: null,
          total: 2,
        }),
      ),
    );
    expect(await sourceEnvironments(workspace)).toEqual([environment]);
  });
});

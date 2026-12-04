import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  InputNumber,
  Select,
  Space,
  Table,
  Typography,
} from "antd";
import { useRef, useState } from "react";

import { listWorkspaces } from "./api";
import { SourceRegistrationRecovery } from "./SourceRegistrationRecovery";
import {
  associateSource,
  createSourceIntent,
  readSource,
  registerSource,
  sourceEnvironments,
  sourceReadHistory,
  type SourceRegistrationAttempt,
} from "./sourceRegistrationApi";

export function SourceRegistration({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const client = useQueryClient();
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [environmentId, setEnvironmentId] = useState<string>();
  const [documentKey, setDocumentKey] = useState("");
  const [documentVersion, setDocumentVersion] = useState<number>(1);
  const [checksum, setChecksum] = useState("");
  const [businessKey, setBusinessKey] = useState("");
  const [title, setTitle] = useState("");
  const readAttempt = useRef<{ payload: string; key: string } | null>(null);
  const registration = useRef<{ payload: string; attempt: SourceRegistrationAttempt } | null>(null);
  const readable =
    Boolean(principal.selected_tenant_id) &&
    actions.includes("workspace:read") &&
    actions.includes("connector:read");
  const canRead = readable && actions.includes("connector:test");
  const canRegister =
    readable && actions.includes("artifact:create") && actions.includes("artifact:create_version");
  const canAssociate =
    readable &&
    [
      "artifact:read",
      "artifact:download",
      "evidence:create",
      "evidence:read",
      "artifact_evidence:link",
    ].every((v) => actions.includes(v));
  const workspaces = useQuery({
    queryKey: ["source-workspaces", principal.selected_tenant_id, principal.principal_id],
    queryFn: listWorkspaces,
    enabled: readable,
  });
  const workspace = !workspaces.isError
    ? workspaces.data?.items.find(
        (v) => v.id === workspaceId && v.tenant_id === principal.selected_tenant_id,
      )
    : undefined;
  const environments = useQuery({
    queryKey: [
      "source-environments",
      principal.selected_tenant_id,
      principal.principal_id,
      workspaceId,
    ],
    queryFn: () => {
      if (!workspace) throw new Error("请先选择空间");
      return sourceEnvironments(workspace);
    },
    enabled: readable && Boolean(workspace),
  });
  const environment =
    workspace && !environments.isError
      ? environments.data?.find((v) => v.id === environmentId)
      : undefined;
  const history = useQuery({
    queryKey: [
      "source-read-history",
      principal.selected_tenant_id,
      principal.principal_id,
      environmentId,
    ],
    queryFn: () => {
      if (!environment) throw new Error("请先选择来源环境");
      return sourceReadHistory(environment.id);
    },
    enabled: readable && Boolean(environment),
  });
  const read = useMutation({
    mutationFn: async () => {
      if (
        !canRead ||
        !environment ||
        !/^[a-z][a-z0-9_.-]{0,127}$/.test(documentKey.trim()) ||
        !/^[0-9a-f]{64}$/.test(checksum.trim()) ||
        !Number.isInteger(documentVersion)
      )
        throw new Error("请完成环境、资料标识、版本和 SHA-256");
      const input = {
        document_key: documentKey.trim(),
        document_version: documentVersion,
        expected_checksum: checksum.trim(),
      };
      const payload = JSON.stringify({ reference: environment.reference, input });
      if (readAttempt.current?.payload !== payload)
        readAttempt.current = { payload, key: `source.${crypto.randomUUID()}` };
      return readSource(environment, input, readAttempt.current.key, principal.csrf_token);
    },
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [
          "source-read-history",
          principal.selected_tenant_id,
          principal.principal_id,
          environmentId,
        ],
      });
    },
  });
  const save = useMutation({
    mutationFn: async () => {
      if (!canRegister || !workspace || !read.data || !businessKey.trim() || !title.trim())
        throw new Error("请核对来源并填写资料标识与标题");
      const payload = JSON.stringify({
        workspace: workspace.id,
        receipt: read.data.output.receipt_id,
        businessKey: businessKey.trim(),
        title: title.trim(),
      });
      if (registration.current && registration.current.payload !== payload)
        throw new Error("已有部分登记记录，请继续同一操作或开始新的登记");
      if (!registration.current)
        registration.current = { payload, attempt: { key: `source.${crypto.randomUUID()}` } };
      await createSourceIntent(
        read.data,
        workspace,
        businessKey.trim(),
        title.trim(),
        registration.current.attempt.key,
        principal.principal_id,
        principal.csrf_token,
      );
      void client.invalidateQueries({
        queryKey: ["source-intents", principal.selected_tenant_id, principal.principal_id],
      });
      return registerSource(
        read.data,
        workspace,
        businessKey.trim(),
        title.trim(),
        registration.current.attempt,
        principal.csrf_token,
      );
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["artifacts", principal.selected_tenant_id] });
      void client.invalidateQueries({ queryKey: ["evidence", principal.selected_tenant_id] });
    },
  });
  const provenance = useMutation({
    mutationFn: () => {
      if (!canAssociate || !read.data || !save.data || save.data.state !== "committed")
        throw new Error("请先完成资料保存，并确认来源证据关联权限");
      return associateSource(read.data, save.data, principal.csrf_token);
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["evidence", principal.selected_tenant_id] });
    },
  });
  const busy = read.isPending || save.isPending || provenance.isPending;
  const pinned = Boolean(read.data) || Boolean(registration.current);
  const visibleRead =
    readable && canRead && workspace && environment && !read.isError ? read.data : undefined;
  const complete =
    save.data?.state === "committed" &&
    save.data.artifact_version.storage_status === "available" &&
    save.data.evidence.verification_status === "verified";
  return (
    <section className="platform-section platform-section--wide" aria-label="验收资料登记">
      <Card title="验收资料登记">
        <SourceRegistrationRecovery
          key={`${principal.selected_tenant_id}:${principal.principal_id}`}
          principal={principal}
          actions={actions}
        />
        <Typography.Paragraph>
          读取受控来源的固定版本，核对后保存完整资料字节。上传证据用于字节与存储核验；评测资格由后续服务端门禁判定。
        </Typography.Paragraph>
        {!readable ? (
          <Alert type="info" title="当前身份缺少空间或连接器读取权限" />
        ) : (
          <>
            <Space orientation="vertical" className="form-stack">
              <Select
                aria-label="资料登记空间"
                placeholder="选择空间"
                value={workspaceId}
                disabled={busy || pinned}
                options={(workspaces.isError ? undefined : workspaces.data)?.items
                  .filter((v) => v.tenant_id === principal.selected_tenant_id)
                  .map((v) => ({ value: v.id, label: v.name }))}
                onChange={(value) => {
                  setWorkspaceId(value);
                  setEnvironmentId(undefined);
                }}
              />
              <Select
                aria-label="资料来源环境"
                placeholder="选择已保存的受控环境"
                value={environmentId}
                disabled={busy || pinned || !workspace || environments.isError}
                options={(workspace && !environments.isError ? environments.data : undefined)?.map(
                  (v) => ({
                    value: v.id,
                    label: `${v.name} · 环境版本 ${v.reference.version}`,
                  }),
                )}
                onChange={setEnvironmentId}
              />
              <Input
                aria-label="来源资料标识"
                placeholder="来源资料标识"
                value={documentKey}
                onChange={(e) => setDocumentKey(e.target.value)}
                disabled={busy || pinned}
                maxLength={128}
              />
              <InputNumber
                aria-label="来源资料版本"
                value={documentVersion}
                min={1}
                max={2147483647}
                onChange={(value) => setDocumentVersion(value ?? 1)}
                disabled={busy || pinned}
              />
              <Input
                aria-label="来源预期摘要"
                placeholder="原件 SHA-256"
                value={checksum}
                onChange={(e) => setChecksum(e.target.value)}
                disabled={busy || pinned}
                maxLength={64}
              />
              <Button
                onClick={() => read.mutate()}
                loading={read.isPending}
                disabled={!canRead || busy || pinned || !environment}
              >
                读取并核对来源
              </Button>
              {!canRead ? <Alert type="info" title="读取来源还需 connector:test 权限" /> : null}
              {workspaces.isError ? (
                <Alert type="error" title="空间载入失败" description={workspaces.error.message} />
              ) : null}
              {environments.isError ? (
                <Alert
                  type="error"
                  title="来源环境载入失败"
                  description={environments.error.message}
                />
              ) : null}
              {read.isError ? (
                <Alert type="error" title="来源读取失败" description={read.error.message} />
              ) : null}
            </Space>
            {readable && environment ? (
              <Card
                title="最近来源读取记录"
                size="small"
                extra={
                  <Button onClick={() => void history.refetch()} loading={history.isFetching}>
                    刷新记录
                  </Button>
                }
              >
                <Typography.Paragraph type="secondary">
                  显示当前身份最近 20 次受控读取的回执摘要。资料登记与评测结果需单独核对。
                </Typography.Paragraph>
                {history.isError ? (
                  <Alert
                    type="error"
                    title="读取记录载入失败"
                    description={history.error.message}
                  />
                ) : (
                  <Table
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={history.isLoading}
                    scroll={{ x: 720 }}
                    dataSource={history.data?.items.filter(
                      (v) =>
                        v.tenant_id === principal.selected_tenant_id &&
                        v.actor_id === principal.principal_id &&
                        v.environment.object_id === environment.id &&
                        v.environment.scope.tenant_id === principal.selected_tenant_id,
                    )}
                    locale={{ emptyText: "此环境暂无可读取的历史记录" }}
                    columns={[
                      {
                        title: "来源资料",
                        key: "source",
                        render: (_, v) =>
                          `${v.input.document_key} · 版本 ${v.input.document_version}`,
                      },
                      {
                        title: "环境版本",
                        key: "environment",
                        render: (_, v) => v.environment.version,
                      },
                      { title: "读取时间", dataIndex: "observed_at", key: "observed_at" },
                      { title: "读取记录", dataIndex: "id", key: "id" },
                    ]}
                    expandable={{
                      expandedRowRender: (v) => (
                        <Descriptions column={1} size="small">
                          <Descriptions.Item label="来源摘要">
                            {v.input.expected_checksum}
                          </Descriptions.Item>
                          <Descriptions.Item label="原始服务回执">{v.receipt_id}</Descriptions.Item>
                          <Descriptions.Item label="完整字节数">{v.size_bytes}</Descriptions.Item>
                          <Descriptions.Item label="来源数据时间">{v.data_time}</Descriptions.Item>
                          <Descriptions.Item label="操作编号">{v.operation_key}</Descriptions.Item>
                        </Descriptions>
                      ),
                    }}
                  />
                )}
                {!history.isError && history.data?.has_more ? (
                  <Typography.Text type="secondary">
                    还有更早的读取记录，本页仅展示最近记录。
                  </Typography.Text>
                ) : null}
              </Card>
            ) : null}
            {visibleRead ? (
              <>
                <Descriptions column={1} title="已核对来源">
                  <Descriptions.Item label="来源读取记录">{visibleRead.recordId}</Descriptions.Item>
                  <Descriptions.Item label="原始服务回执">
                    {visibleRead.output.receipt_id}
                  </Descriptions.Item>
                  <Descriptions.Item label="来源版本">
                    {visibleRead.output.document_version}
                  </Descriptions.Item>
                  <Descriptions.Item label="完整字节数">
                    {visibleRead.bytes.length}
                  </Descriptions.Item>
                  <Descriptions.Item label="来源摘要">
                    {visibleRead.output.checksum}
                  </Descriptions.Item>
                </Descriptions>
                <Typography.Paragraph className="source-preview">
                  {visibleRead.text.slice(0, 2000)}
                </Typography.Paragraph>
                {visibleRead.text.length > 2000 ? (
                  <Typography.Text type="secondary">
                    仅预览前 2000 个字符，保存完整字节。
                  </Typography.Text>
                ) : null}
                <Input
                  aria-label="登记资料标识"
                  placeholder="登记资料标识"
                  value={businessKey}
                  onChange={(e) => setBusinessKey(e.target.value)}
                  disabled={busy || Boolean(registration.current)}
                  maxLength={128}
                />
                <Input
                  aria-label="登记资料标题"
                  placeholder="资料标题"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  disabled={busy || Boolean(registration.current)}
                  maxLength={512}
                />
                <Button
                  type="primary"
                  onClick={() => save.mutate()}
                  loading={save.isPending}
                  disabled={
                    !canRegister || busy || complete || !businessKey.trim() || !title.trim()
                  }
                >
                  {registration.current ? "继续同一登记" : "保存为资料版本"}
                </Button>
                {!canRegister ? (
                  <Alert type="info" title="资料登记还需成果创建与版本上传权限" />
                ) : null}
              </>
            ) : null}
            {save.isError ? (
              <Alert
                type="error"
                title="资料登记未完成"
                description={`${registration.current?.attempt.artifact ? "资料记录已创建。" : ""}${save.error.message}`}
              />
            ) : null}
            {save.data && readable && canRegister && workspace ? (
              <>
                <Alert
                  type={complete ? "success" : "warning"}
                  title={complete ? "资料版本已保存" : "版本尚待存储确认"}
                />
                <Descriptions column={1}>
                  <Descriptions.Item label="Artifact">
                    {save.data.artifact.id} · 版本 {save.data.artifact_version.version}
                  </Descriptions.Item>
                  <Descriptions.Item label="上传证据">{save.data.evidence.id}</Descriptions.Item>
                  <Descriptions.Item label="上传操作">{save.data.operation_id}</Descriptions.Item>
                  <Descriptions.Item label="上传状态">{save.data.state}</Descriptions.Item>
                </Descriptions>
                {complete ? (
                  <>
                    <Button
                      onClick={() => provenance.mutate()}
                      loading={provenance.isPending}
                      disabled={!canAssociate || busy || Boolean(provenance.data)}
                    >
                      核对并关联来源证据
                    </Button>
                    {!canAssociate ? (
                      <Alert
                        type="info"
                        title="来源关联还需成果读取/下载、证据创建/读取和关联权限"
                      />
                    ) : null}
                    {provenance.isError ? (
                      <Alert
                        type="error"
                        title="来源关联未完成"
                        description={provenance.error.message}
                      />
                    ) : null}
                    {canAssociate && provenance.data ? (
                      <>
                        <Alert
                          type={
                            provenance.data.link_status === "active" &&
                            provenance.data.evidence_verification_status === "verified"
                              ? "success"
                              : "warning"
                          }
                          title={
                            provenance.data.link_status === "active"
                              ? "来源证据已关联"
                              : "来源关联已撤销"
                          }
                          description="服务端已核对保存字节与来源回执；评测与发布门禁另行验证。"
                        />
                        <Descriptions column={1}>
                          <Descriptions.Item label="来源证据">
                            {provenance.data.evidence_id}
                          </Descriptions.Item>
                          <Descriptions.Item label="来源关联记录">
                            {provenance.data.id}
                          </Descriptions.Item>
                          <Descriptions.Item label="关联状态">
                            {provenance.data.link_status}
                          </Descriptions.Item>
                        </Descriptions>
                      </>
                    ) : null}
                  </>
                ) : null}
              </>
            ) : null}
            <Button
              disabled={busy}
              onClick={() => {
                read.reset();
                save.reset();
                provenance.reset();
                registration.current = null;
                readAttempt.current = null;
                setBusinessKey("");
                setTitle("");
              }}
            >
              开始另一项登记
            </Button>
          </>
        )}
      </Card>
    </section>
  );
}

import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Space, Table, Typography } from "antd";

import {
  associateSource,
  resumeSourceIntent,
  sourceIntents,
  validateIntentProgress,
} from "./sourceRegistrationApi";

export function SourceRegistrationRecovery({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const client = useQueryClient();
  const tenant = principal.selected_tenant_id;
  const readable =
    Boolean(tenant) &&
    ["workspace:read", "connector:read", "artifact:read", "evidence:read"].every((v) =>
      actions.includes(v),
    );
  const canAssociate =
    readable &&
    ["artifact:download", "evidence:create", "artifact_evidence:link"].every((v) =>
      actions.includes(v),
    );
  const records = useQuery({
    queryKey: ["source-intents", tenant, principal.principal_id],
    queryFn: sourceIntents,
    enabled: readable,
  });
  const resume = useMutation({
    mutationFn: (id: string) => {
      if (!readable || !tenant) throw new Error("当前身份不能读取登记记录");
      return resumeSourceIntent(id, tenant, principal.principal_id, actions, principal.csrf_token);
    },
    onSuccess: () =>
      void client.invalidateQueries({
        queryKey: ["source-intents", tenant, principal.principal_id],
      }),
  });
  const provenance = useMutation({
    mutationFn: () => {
      const value = resume.data;
      if (!canAssociate || !value?.upload || value.upload.state !== "committed")
        throw new Error("请先查询已保存版本并确认关联权限");
      return associateSource(
        { recordId: value.source.id, output: { checksum: value.source.input.expected_checksum } },
        value.upload,
        principal.csrf_token,
      );
    },
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: ["source-intents", tenant, principal.principal_id],
      });
      void client.invalidateQueries({ queryKey: ["evidence", tenant] });
    },
  });
  if (!readable) return null;
  const busy = resume.isPending || provenance.isPending;
  const items = records.isError
    ? []
    : records.data?.items.filter((v) => {
        try {
          validateIntentProgress(v, tenant ?? "", principal.principal_id);
          return true;
        } catch {
          return false;
        }
      });
  const current =
    !records.isError &&
    records.data?.items.some((v) => v.intent.id === resume.data?.intent.id) &&
    !resume.isError &&
    resume.data?.intent.tenant_id === tenant &&
    resume.data.intent.actor_id === principal.principal_id
      ? resume.data
      : undefined;
  const associated = provenance.data ?? current?.provenance;
  return (
    <Card
      title="继续资料登记"
      size="small"
      extra={
        <Button
          aria-label="刷新登记记录"
          onClick={() => void records.refetch()}
          loading={records.isFetching}
        >
          刷新登记记录
        </Button>
      }
    >
      <Typography.Paragraph type="secondary">
        刷新或重新登录后，从服务端查询原登记参数和实际上传状态，再继续同一操作。
      </Typography.Paragraph>
      {records.isError ? (
        <Alert type="error" title="登记记录载入失败" description={records.error.message} />
      ) : (
        <Table
          rowKey={(v) => v.intent.id}
          dataSource={items}
          size="small"
          pagination={false}
          loading={records.isLoading}
          scroll={{ x: 640 }}
          locale={{ emptyText: "暂无可读取的登记记录" }}
          columns={[
            { title: "资料", key: "title", render: (_, v) => v.intent.title },
            {
              title: "实际上传状态",
              key: "status",
              render: (_, v) =>
                v.upload?.state ?? (v.artifact ? "资料已创建，未见上传回执" : "未见资料创建回执"),
            },
            {
              title: "操作",
              key: "action",
              render: (_, v) => (
                <Button
                  disabled={busy}
                  onClick={() => {
                    provenance.reset();
                    resume.mutate(v.intent.id);
                  }}
                >
                  查询并继续
                </Button>
              ),
            },
          ]}
        />
      )}
      {records.data?.has_more && !records.isError ? (
        <Typography.Text type="secondary">仅展示当前身份最近 20 项登记。</Typography.Text>
      ) : null}
      {resume.isError ? (
        <Alert type="error" title="登记续办未完成" description={resume.error.message} />
      ) : null}
      {current ? (
        <Space orientation="vertical" className="form-stack">
          <Descriptions column={1} title="服务端登记回执">
            <Descriptions.Item label="登记意图">{current.intent.id}</Descriptions.Item>
            <Descriptions.Item label="来源读取记录">{current.source.id}</Descriptions.Item>
            <Descriptions.Item label="原操作编号">{current.intent.operation_key}</Descriptions.Item>
            <Descriptions.Item label="实际上传状态">
              {current.upload?.state ?? "暂无上传回执"}
            </Descriptions.Item>
            <Descriptions.Item label="上传证据">
              {current.upload?.evidence.id ?? "暂无上传证据"}
            </Descriptions.Item>
          </Descriptions>
          {current.upload?.state === "pending_storage" ? (
            <Alert type="warning" title="版本仍待存储确认，原操作编号已保留" />
          ) : null}
          {current.upload?.state === "committed" ? (
            <Button
              disabled={busy || !canAssociate || Boolean(associated)}
              loading={provenance.isPending}
              onClick={() => provenance.mutate()}
            >
              关联恢复后的来源证据
            </Button>
          ) : null}
          {provenance.isError ? (
            <Alert type="error" title="来源关联未完成" description={provenance.error.message} />
          ) : null}
          {associated ? (
            <Descriptions column={1}>
              <Descriptions.Item label="来源证据">{associated.evidence_id}</Descriptions.Item>
              <Descriptions.Item label="关联状态">{associated.link_status}</Descriptions.Item>
            </Descriptions>
          ) : null}
        </Space>
      ) : null}
    </Card>
  );
}

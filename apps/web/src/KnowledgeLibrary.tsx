import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useRef, useState } from "react";

import { ScopedObjectForm } from "./ScopedObjectForm";
import {
  createKnowledge,
  getKnowledge,
  knowledgeSourceChoices,
  listKnowledge,
  sourceAllowed,
  sourceIdentity,
  type Knowledge,
  type KnowledgeCreate,
  type SourceReference,
} from "./knowledgeApi";

const purposes = {
  assembly_reference: "装配引用",
  task_context: "任务上下文",
  evaluation_context: "评测上下文",
};
const canReadSources = (value: Knowledge, actions: string[]) =>
  value.snapshot.definition.items.every((item) => actions.includes(`${item.kind}:read`));
type Row = {
  id: string;
  itemKey: string;
  sourceKey?: string;
  purpose: NonNullable<SourceReference["read_purpose"]>;
};

export function CreateKnowledgeForm({
  principal,
  actions,
  onCreated,
}: {
  principal: CurrentPrincipal;
  actions: string[];
  onCreated: (value: Knowledge) => void;
}) {
  const tenant = principal.selected_tenant_id ?? "";
  const kinds = (["artifact", "evidence"] as const).filter((kind) =>
    actions.includes(`${kind}:read`),
  );
  const [rows, setRows] = useState<Row[]>([
    { id: "initial", itemKey: "source-1", purpose: "assembly_reference" },
  ]);
  const sequence = useRef(1);
  const frozen = useRef<{ operation: string; payload: KnowledgeCreate } | null>(null);
  const choices = useQuery({
    queryKey: ["knowledge-source-choices", tenant, principal.principal_id, kinds],
    queryFn: () => knowledgeSourceChoices(tenant, kinds),
    enabled: kinds.length > 0,
  });
  function sources(metadata: KnowledgeCreate["metadata"]): SourceReference[] {
    if (choices.isError || !choices.data || !kinds.length)
      throw new Error("请先完成知识来源的授权读取");
    const keys = new Set<string>(),
      identities = new Set<string>();
    return rows.map((row) => {
      if (!/^[a-z][a-z0-9_.-]{0,127}$/.test(row.itemKey.trim()) || keys.has(row.itemKey.trim()))
        throw new Error("来源名称须为唯一的英文标识");
      keys.add(row.itemKey.trim());
      const choice = choices.data?.find(
        (item) => item.key === row.sourceKey && kinds.includes(item.reference.kind),
      );
      if (
        !choice ||
        !sourceAllowed(
          {
            tenant_id: tenant,
            organization_id: metadata.organization_id,
            workspace_id: metadata.workspace_id,
          },
          choice.scope,
        )
      )
        throw new Error("请选择当前范围内的真实固定来源");
      const identity = sourceIdentity(choice.reference);
      if (identities.has(identity)) throw new Error("同一固定来源不能重复加入快照");
      identities.add(identity);
      return { ...choice.reference, item_key: row.itemKey.trim(), read_purpose: row.purpose };
    });
  }
  const update = (id: string, patch: Partial<Row>) =>
    setRows(rows.map((item) => (item.id === id ? { ...item, ...patch } : item)));
  return (
    <ScopedObjectForm
      noun="知识"
      label="知识快照"
      principal={principal}
      intro="一次保存快照及其固定来源。来源时间由服务端取得；后续读取仍逐项检查当前权限。"
      saveLabel="保存知识快照"
      validateConfiguration={(metadata) => {
        sources(metadata);
      }}
      onCreate={(metadata, csrf, operation) => {
        if (frozen.current?.operation !== operation)
          frozen.current = { operation, payload: { metadata, sources: sources(metadata) } };
        return createKnowledge(tenant, frozen.current.payload, csrf, operation);
      }}
      onCreated={onCreated}
      renderConfiguration={({ locked, organizationId, workspaceId }) => {
        const options = choices.isError
          ? []
          : (choices.data ?? []).filter(
              (item) =>
                kinds.includes(item.reference.kind) &&
                sourceAllowed(
                  { tenant_id: tenant, organization_id: organizationId, workspace_id: workspaceId },
                  item.scope,
                ),
            );
        return (
          <Space orientation="vertical" className="form-stack">
            <Alert
              type="info"
              title="选择 1—32 项成果版本或已核验证据"
              description="成果须已存储且扫描通过；这里只保存引用，不读取正文，也不会运行模型或自动扩大数据范围。空间来源只能加入同空间的快照。"
            />
            {!kinds.length ? <Alert type="warning" title="当前身份缺少成果或证据读取权限" /> : null}
            {choices.isError ? (
              <Alert type="error" title="知识来源读取失败" description={choices.error.message} />
            ) : null}
            <Button disabled={!kinds.length} onClick={() => void choices.refetch()}>
              刷新知识来源
            </Button>
            {rows.map((row, index) => (
              <Card key={row.id} size="small" title={`来源 ${index + 1}`}>
                <Space orientation="vertical" className="form-stack">
                  <Input
                    aria-label={`来源标识 ${index + 1}`}
                    value={row.itemKey}
                    maxLength={128}
                    disabled={locked}
                    onChange={(event) => update(row.id, { itemKey: event.target.value })}
                  />
                  <Select
                    key={`${organizationId ?? ""}:${workspaceId ?? ""}:${kinds.join(":")}:${choices.isError}`}
                    aria-label={`固定知识来源 ${index + 1}`}
                    showSearch
                    optionFilterProp="label"
                    placeholder="选择范围内成果版本或已核验证据"
                    value={
                      options.some((item) => item.key === row.sourceKey) ? row.sourceKey : undefined
                    }
                    disabled={locked || choices.isError || !kinds.length}
                    loading={choices.isLoading}
                    options={options.map((item) => ({ value: item.key, label: item.label }))}
                    onChange={(value) => update(row.id, { sourceKey: value })}
                  />
                  <Select
                    aria-label={`知识读取用途 ${index + 1}`}
                    value={row.purpose}
                    disabled={locked}
                    options={Object.entries(purposes).map(([value, label]) => ({ value, label }))}
                    onChange={(value) => update(row.id, { purpose: value })}
                  />
                  <Button
                    disabled={locked || rows.length === 1}
                    onClick={() => setRows(rows.filter((item) => item.id !== row.id))}
                  >
                    移除来源 {index + 1}
                  </Button>
                </Space>
              </Card>
            ))}
            <Button
              disabled={locked || rows.length >= 32}
              onClick={() => {
                sequence.current++;
                setRows([
                  ...rows,
                  {
                    id: crypto.randomUUID(),
                    itemKey: `source-${sequence.current}`,
                    purpose: "assembly_reference",
                  },
                ]);
              }}
            >
              增加知识来源
            </Button>
          </Space>
        );
      }}
    />
  );
}

function KnowledgeDetails({
  selected,
  principal,
  actions,
}: {
  selected: Knowledge;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const value = useQuery({
    queryKey: [
      "knowledge-library",
      selected.tenant_id,
      principal.principal_id,
      selected.id,
      selected.snapshot.version,
      selected.checksum,
    ],
    queryFn: () =>
      getKnowledge(selected.tenant_id, selected.id, {
        checksum: selected.checksum,
        version: selected.snapshot.version,
      }),
  });
  if (!canReadSources(selected, actions))
    return <Alert type="warning" title="读取此快照需要各项来源的当前读取权限" />;
  if (value.isError)
    return (
      <Alert
        type="error"
        title="知识快照详情读取失败"
        description={value.error.message}
        action={<Button onClick={() => void value.refetch()}>重试知识详情</Button>}
      />
    );
  if (!value.data) return <Card loading />;
  if (!canReadSources(value.data, actions))
    return <Alert type="warning" title="读取此快照需要各项来源的当前读取权限" />;
  const item = value.data;
  return (
    <Card title={`${item.name} · 固定版本 ${item.snapshot.version}`}>
      <Descriptions column={1} size="small">
        <Descriptions.Item label="快照标识">{item.business_key}</Descriptions.Item>
        <Descriptions.Item label="快照状态">
          {item.status === "active" ? "启用" : "停用"}
        </Descriptions.Item>
        <Descriptions.Item label="快照负责人">{item.owner_principal_id}</Descriptions.Item>
        <Descriptions.Item label="快照范围">
          {item.workspace_id
            ? `空间 ${item.workspace_id}`
            : item.organization_id
              ? `组织 ${item.organization_id}`
              : "当前租户"}
        </Descriptions.Item>
        <Descriptions.Item label="快照摘要">
          <Typography.Text copyable>{item.checksum}</Typography.Text>
        </Descriptions.Item>
      </Descriptions>
      <List
        dataSource={item.snapshot.definition.items}
        renderItem={(source) => (
          <List.Item>
            <Descriptions title={source.item_key} column={1} size="small">
              <Descriptions.Item label="来源类别">
                {source.kind === "artifact" ? "成果版本" : "审计证据"}
              </Descriptions.Item>
              <Descriptions.Item label="固定来源">
                {source.kind === "artifact"
                  ? `${source.artifact_id} · 版本 ${source.artifact_version}`
                  : source.evidence_id}
              </Descriptions.Item>
              <Descriptions.Item label="来源摘要">{source.checksum}</Descriptions.Item>
              <Descriptions.Item label="来源时间">{source.data_time}</Descriptions.Item>
              <Descriptions.Item label="读取用途">
                {purposes[source.read_purpose ?? "assembly_reference"]}
              </Descriptions.Item>
            </Descriptions>
          </List.Item>
        )}
      />
      <Typography.Paragraph type="secondary">
        这是来源清单。实际任务读取、内容校验和外发仍需通过运行时检查。
      </Typography.Paragraph>
    </Card>
  );
}

export function KnowledgeLibrary({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const tenant = principal.selected_tenant_id;
  if (!tenant || !actions.includes("knowledge_snapshot:read")) return null;
  return (
    <KnowledgeBrowser
      key={`${tenant}:${principal.principal_id}`}
      tenant={tenant}
      principal={principal}
      actions={actions}
    />
  );
}
function KnowledgeBrowser({
  tenant,
  principal,
  actions,
}: {
  tenant: string;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const client = useQueryClient();
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string>();
  const [created, setCreated] = useState<Knowledge>();
  const [creating, setCreating] = useState(false);
  const [savedName, setSavedName] = useState<string>();
  const cursor = cursors[cursors.length - 1];
  const page = useQuery({
    queryKey: ["knowledge-library", tenant, principal.principal_id, "objects", cursor],
    queryFn: () => listKnowledge(tenant, cursor),
  });
  const term = search.trim().toLocaleLowerCase();
  const visible = (page.isError ? [] : (page.data?.items ?? [])).filter(
    (item) =>
      canReadSources(item, actions) &&
      `${item.name} ${item.business_key}`.toLocaleLowerCase().includes(term),
  );
  const detail =
    !page.isError &&
    !term &&
    created?.id === selected &&
    created &&
    canReadSources(created, actions)
      ? created
      : visible.find((item) => item.id === selected);
  const next = page.isError ? null : page.data?.next_cursor;
  const repeated = next && cursors.includes(next);
  const canManage =
    principal.actor_type === "human" && actions.includes("knowledge_snapshot:manage");
  return (
    <section className="platform-section platform-section--wide" aria-label="知识快照库">
      <Typography.Title level={2}>知识快照库</Typography.Title>
      <Typography.Paragraph type="secondary">
        将可读取的成果版本或证据固定为装配引用。更新资料时创建新快照，已有员工和任务保留原引用。
      </Typography.Paragraph>
      <Space orientation="vertical" className="form-stack" size="middle">
        <Space wrap>
          <Input
            aria-label="搜索当前页知识"
            placeholder="搜索当前页名称或标识"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          <Button
            onClick={() =>
              void client.invalidateQueries({
                queryKey: ["knowledge-library", tenant, principal.principal_id],
              })
            }
          >
            刷新知识快照库
          </Button>
          {canManage ? (
            <Button onClick={() => setCreating(!creating)}>
              {creating ? "关闭新建知识" : "新建知识快照"}
            </Button>
          ) : null}
          <Typography.Text type="secondary">
            第 {cursors.length} 页 · 本页可见 {visible.length} 项
          </Typography.Text>
        </Space>
        {savedName && created && canReadSources(created, actions) && !page.isError ? (
          <Alert
            type="success"
            title={`知识快照 ${savedName} 已保存`}
            description="这是保存回执；来源详情仍需重新读取核对。"
          />
        ) : null}
        {canManage && creating ? (
          <CreateKnowledgeForm
            principal={principal}
            actions={actions}
            onCreated={(value) => {
              setCreating(false);
              setCreated(value);
              setSavedName(value.name);
              setSelected(value.id);
              setSearch("");
              void client.invalidateQueries({
                queryKey: ["knowledge-library", tenant, principal.principal_id],
              });
            }}
          />
        ) : null}
        {page.isError ? (
          <Alert type="error" title="知识快照列表读取失败" description={page.error.message} />
        ) : (
          <Card loading={page.isLoading}>
            <List
              dataSource={visible}
              locale={{ emptyText: term ? "本页没有匹配知识" : "本页没有可读取的知识快照" }}
              renderItem={(item) => (
                <List.Item
                  actions={[
                    <Button
                      key="read"
                      aria-label={`查看知识 ${item.name}`}
                      onClick={() => setSelected(item.id)}
                    >
                      核对来源
                    </Button>,
                  ]}
                >
                  <List.Item.Meta title={item.name} description={item.business_key} />
                  <Tag>{item.status === "active" ? "启用" : "停用"}</Tag>
                </List.Item>
              )}
            />
          </Card>
        )}
        <Space>
          <Button
            disabled={cursors.length === 1 || page.isFetching}
            onClick={() => {
              setSelected(undefined);
              setCursors(cursors.slice(0, -1));
            }}
          >
            上一页知识
          </Button>
          <Button
            disabled={!next || Boolean(repeated) || page.isFetching}
            onClick={() => {
              if (next) {
                setSelected(undefined);
                setCursors([...cursors, next]);
              }
            }}
          >
            下一页知识
          </Button>
        </Space>
        {repeated ? <Alert type="error" title="知识分页游标重复，请重新查询" /> : null}
        {detail ? (
          <KnowledgeDetails
            key={`${detail.id}:${detail.checksum}`}
            selected={detail}
            principal={principal}
            actions={actions}
          />
        ) : null}
      </Space>
    </section>
  );
}

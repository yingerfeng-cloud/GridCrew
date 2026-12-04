import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Collapse,
  Descriptions,
  Input,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useState } from "react";

import { policySummary } from "./AssemblyGovernance";
import { ScopedObjectForm } from "./ScopedObjectForm";
import { RuntimePolicyEditor } from "./RuntimePolicyEditor";
import {
  createRuntimePolicy,
  listRuntimePolicies,
  policyFamilies,
  runtimePolicyHistory,
  runtimePolicyVersion,
  type PolicyKind,
  type RuntimePolicyObject,
  type RuntimePolicyVersion,
} from "./runtimePolicyApi";

const manageAction = (kind: PolicyKind) => policyFamilies[kind].action.replace(":read", ":manage");

function FixedPolicy({
  object,
  selected,
  principal,
  actions,
  onSaved,
}: {
  object: RuntimePolicyObject;
  selected: RuntimePolicyVersion;
  principal: CurrentPrincipal;
  actions: string[];
  onSaved: () => Promise<unknown>;
}) {
  const [editing, setEditing] = useState(false);
  const version = useQuery({
    queryKey: [
      "runtime-policy-library",
      object.tenant_id,
      principal.principal_id,
      object.kind,
      object.id,
      selected.snapshot.version,
      selected.checksum,
    ],
    queryFn: () => runtimePolicyVersion(object, selected),
  });
  if (version.isError)
    return (
      <Alert
        type="error"
        title="策略固定版本读取失败"
        description={version.error.message}
        action={<Button onClick={() => void version.refetch()}>重新读取固定策略</Button>}
      />
    );
  if (!version.data) return <Card loading />;
  const definition = version.data.snapshot.definition;
  const canManage =
    principal.actor_type === "human" &&
    actions.includes(manageAction(object.kind)) &&
    object.status === "active";
  const reference = {
    kind: object.kind,
    object_id: object.id,
    version: selected.snapshot.version,
    checksum: selected.checksum,
    schema_version: definition.schema_version,
    scope: version.data.snapshot.scope,
  };
  return (
    <Card size="small" title={`${definition.name} · 固定版本 ${selected.snapshot.version}`}>
      <Descriptions column={1} size="small">
        {policySummary({ name: definition.name, kind: definition.kind, reference, definition }).map(
          ([label, content]) => (
            <Descriptions.Item key={label} label={label}>
              <span style={{ whiteSpace: "pre-wrap" }}>{content}</span>
            </Descriptions.Item>
          ),
        )}
      </Descriptions>
      <Typography.Paragraph copyable>固定版本摘要：{version.data.checksum}</Typography.Paragraph>
      <Collapse
        items={[
          {
            key: "body",
            label: "完整固定规则与引用",
            children: <pre className="assembly-schema">{JSON.stringify(definition, null, 2)}</pre>,
          },
        ]}
      />
      {canManage ? (
        <Button onClick={() => setEditing(!editing)}>
          {editing ? "关闭基于此版的编辑" : "以此版本为基础编辑"}
        </Button>
      ) : null}
      {canManage && editing ? (
        <RuntimePolicyEditor
          object={object}
          principal={principal}
          actions={actions}
          initial={definition}
          onSaved={onSaved}
        />
      ) : null}
    </Card>
  );
}

function PolicyObjectDetails({
  tenant,
  kind,
  id,
  principal,
  actions,
}: {
  tenant: string;
  kind: PolicyKind;
  id: string;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const [selected, setSelected] = useState<number>();
  const [editing, setEditing] = useState(false);
  const blockedReferences = kind === "data_scope_policy" && !actions.includes("policy:read");
  const history = useQuery({
    queryKey: ["runtime-policy-library", tenant, principal.principal_id, kind, id, "history"],
    queryFn: () => runtimePolicyHistory(tenant, kind, id),
    enabled: !blockedReferences,
  });
  if (blockedReferences)
    return <Alert type="warning" title="读取该策略版本需要关联权限规则的读取权限" />;
  if (history.isError)
    return (
      <Alert
        type="error"
        title="策略历史读取失败"
        description={history.error.message}
        action={<Button onClick={() => void history.refetch()}>重新读取策略历史</Button>}
      />
    );
  if (!history.data) return <Card loading />;
  const { object, versions } = history.data;
  const fixed = versions.find((item) => item.snapshot.version === selected);
  const canManage =
    principal.actor_type === "human" &&
    actions.includes(manageAction(kind)) &&
    object.status === "active";
  return (
    <Card title={object.name}>
      <Descriptions column={1} size="small">
        <Descriptions.Item label="策略标识">{object.business_key}</Descriptions.Item>
        <Descriptions.Item label="策略状态">
          {object.status === "active" ? "启用" : "停用"}
        </Descriptions.Item>
        <Descriptions.Item label="策略负责人">{object.owner_principal_id}</Descriptions.Item>
        <Descriptions.Item label="策略归属">
          {object.workspace_id
            ? `空间 ${object.workspace_id}`
            : object.organization_id
              ? `组织 ${object.organization_id}`
              : "当前租户"}
        </Descriptions.Item>
        <Descriptions.Item label="策略当前版本">
          {object.current_version ?? "尚无固定版本"}
        </Descriptions.Item>
      </Descriptions>
      <Select
        aria-label="策略历史版本"
        placeholder="选择固定版本"
        value={fixed?.snapshot.version}
        options={versions.map((item) => ({
          value: item.snapshot.version,
          label: `版本 ${item.snapshot.version} · ${item.snapshot.definition.name}${item.snapshot.version === object.current_version ? " · 当前" : ""}`,
        }))}
        onChange={setSelected}
        className="form-stack"
      />
      {!versions.length ? <Alert type="info" title="当前没有可读取的策略版本" /> : null}
      {object.status === "disabled" ? (
        <Alert type="warning" title="策略已停用，历史版本仅供核对" />
      ) : null}
      {canManage ? (
        <Button onClick={() => setEditing(!editing)}>
          {editing ? "关闭新策略版本编辑" : "新建策略版本"}
        </Button>
      ) : null}
      {canManage && editing ? (
        <RuntimePolicyEditor
          object={object}
          principal={principal}
          actions={actions}
          onSaved={() => history.refetch()}
        />
      ) : null}
      {fixed ? (
        <FixedPolicy
          key={`${fixed.snapshot.version}:${fixed.checksum}`}
          object={object}
          selected={fixed}
          principal={principal}
          actions={actions}
          onSaved={() => history.refetch()}
        />
      ) : null}
    </Card>
  );
}

function PolicyBrowser({
  tenant,
  principal,
  kind,
  actions,
}: {
  tenant: string;
  principal: CurrentPrincipal;
  kind: PolicyKind;
  actions: string[];
}) {
  const queryClient = useQueryClient();
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string>();
  const [created, setCreated] = useState<string>();
  const [creating, setCreating] = useState(false);
  const cursor = cursors[cursors.length - 1];
  const page = useQuery({
    queryKey: ["runtime-policy-library", tenant, principal.principal_id, kind, "objects", cursor],
    queryFn: () => listRuntimePolicies(tenant, kind, cursor),
  });
  const term = search.trim().toLocaleLowerCase();
  const items = (page.isError ? [] : (page.data?.items ?? [])).filter((item) =>
    `${item.name} ${item.business_key}`.toLocaleLowerCase().includes(term),
  );
  const detailId =
    !page.isError && !term && created === selected
      ? created
      : items.find((item) => item.id === selected)?.id;
  const next = page.isError ? null : page.data?.next_cursor;
  const repeated = next && cursors.includes(next);
  const canManage = principal.actor_type === "human" && actions.includes(manageAction(kind));
  return (
    <Space orientation="vertical" className="form-stack" size="middle">
      <Space wrap>
        <Input
          aria-label="搜索当前页策略"
          placeholder="搜索当前页名称或标识"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <Button
          onClick={() =>
            void queryClient.invalidateQueries({
              queryKey: ["runtime-policy-library", tenant, principal.principal_id, kind],
            })
          }
        >
          刷新策略库
        </Button>
        {canManage ? (
          <Button onClick={() => setCreating(!creating)}>
            {creating ? "关闭新建策略" : "新建策略档案"}
          </Button>
        ) : null}
        <Typography.Text type="secondary">
          第 {cursors.length} 页 · 本页 {page.isError ? 0 : (page.data?.items.length ?? 0)} 项
        </Typography.Text>
      </Space>
      {canManage && creating ? (
        <ScopedObjectForm
          noun="策略"
          label={policyFamilies[kind].label}
          principal={principal}
          onCreate={(payload, csrf, operation) =>
            createRuntimePolicy(kind, tenant, payload, csrf, operation)
          }
          onCreated={(object) => {
            setCreating(false);
            setSearch("");
            setCreated(object.id);
            setSelected(object.id);
            void queryClient.invalidateQueries({
              queryKey: ["runtime-policy-library", tenant, principal.principal_id, kind],
            });
          }}
        />
      ) : null}
      {page.isError ? (
        <Alert type="error" title="策略列表读取失败" description={page.error.message} />
      ) : (
        <Card loading={page.isLoading}>
          <List
            dataSource={items}
            locale={{ emptyText: term ? "本页没有匹配策略" : "本页没有可读取的策略" }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  <Button
                    key="read"
                    aria-label={`查看策略 ${item.name}`}
                    onClick={() => setSelected(item.id)}
                  >
                    查看版本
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
          上一页策略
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
          下一页策略
        </Button>
      </Space>
      {repeated ? <Alert type="error" title="策略分页游标重复，请重新查询" /> : null}
      {detailId ? (
        <PolicyObjectDetails
          key={detailId}
          tenant={tenant}
          kind={kind}
          id={detailId}
          principal={principal}
          actions={actions}
        />
      ) : null}
    </Space>
  );
}

export function RuntimePolicyLibrary({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const [selectedKind, setSelectedKind] = useState<PolicyKind>();
  const kinds = (Object.keys(policyFamilies) as PolicyKind[]).filter((kind) =>
    actions.includes(policyFamilies[kind].action),
  );
  const kind = kinds.find((value) => value === selectedKind) ?? kinds[0];
  const tenant = principal.selected_tenant_id;
  if (!tenant || !kind) return null;
  return (
    <section className="platform-section platform-section--wide" aria-label="运行治理策略库">
      <Typography.Title level={2}>运行治理策略库</Typography.Title>
      <Typography.Paragraph type="secondary">
        保存版本后，可在员工装配中选择对应规则。策略引用不会授予员工权限，运行与发布仍需满足各自条件。
      </Typography.Paragraph>
      <Select
        aria-label="运行策略类别"
        value={kind}
        options={kinds.map((value) => ({ value, label: policyFamilies[value].label }))}
        onChange={setSelectedKind}
      />
      <PolicyBrowser
        key={`${tenant}:${principal.principal_id}:${kind}`}
        tenant={tenant}
        principal={principal}
        kind={kind}
        actions={actions}
      />
    </section>
  );
}

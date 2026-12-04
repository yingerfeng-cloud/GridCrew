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

import {
  NewRegistryObjectForm,
  RegistryVersionEditor,
  registryManageAction,
} from "./RegistryAuthoring";

import {
  getRegistryVersion,
  listRegistryObjects,
  listRegistryVersions,
  registryFamilies,
  type RegistryKind,
  type RegistryObject,
  type RegistryVersion,
} from "./registryApi";

const risks = { low: "低", medium: "中", high: "高", critical: "极高" };

function VersionDetails({ value }: { value: RegistryVersion }) {
  const { definition, version } = value.snapshot;
  const rule = definition.details;
  return (
    <Card size="small" title={`${definition.name} · 版本 ${version}`}>
      <Descriptions column={1} size="small">
        <Descriptions.Item label="用途">{rule.summary}</Descriptions.Item>
        <Descriptions.Item label="职责">
          {rule.responsibilities?.join("；") || "未声明"}
        </Descriptions.Item>
        <Descriptions.Item label="禁止动作">
          {rule.forbidden_actions?.join("；") || "未声明"}
        </Descriptions.Item>
        <Descriptions.Item label="要求的权限">
          {rule.required_actions?.join("、") || "未声明附加权限"}
        </Descriptions.Item>
        <Descriptions.Item label="风险等级">{risks[rule.risk_level ?? "low"]}</Descriptions.Item>
        <Descriptions.Item label="最高自治等级">{rule.maximum_autonomy}</Descriptions.Item>
        <Descriptions.Item label="执行时限">{rule.timeout_seconds} 秒</Descriptions.Item>
        <Descriptions.Item label="版本摘要">
          <Typography.Text copyable>{value.checksum}</Typography.Text>
        </Descriptions.Item>
      </Descriptions>
      <Collapse
        items={[
          {
            key: "dependencies",
            label: `固定依赖 · ${definition.dependencies.length} 项`,
            children: (
              <List
                size="small"
                dataSource={definition.dependencies}
                locale={{ emptyText: "未声明直接依赖" }}
                renderItem={(item) => (
                  <List.Item>
                    <Space orientation="vertical" size={0}>
                      <Typography.Text>
                        {registryFamilies[item.reference.kind as RegistryKind]?.label ??
                          item.reference.kind}{" "}
                        · {item.reference.object_id} · 版本 {item.reference.version}
                      </Typography.Text>
                      <Typography.Text type="secondary">{item.reference.checksum}</Typography.Text>
                    </Space>
                  </List.Item>
                )}
              />
            ),
          },
          {
            key: "contract",
            label: "输入输出要求与实现凭证",
            children: (
              <>
                <Descriptions column={1} size="small">
                  <Descriptions.Item label="实现绑定">{definition.binding_id}</Descriptions.Item>
                  <Descriptions.Item label="实现摘要">
                    {definition.implementation_digest}
                  </Descriptions.Item>
                  <Descriptions.Item label="输入要求摘要">
                    {definition.input_schema_checksum}
                  </Descriptions.Item>
                  <Descriptions.Item label="输出要求摘要">
                    {definition.output_schema_checksum}
                  </Descriptions.Item>
                  {definition.workflow_type ? (
                    <Descriptions.Item label="流程类型">
                      {definition.workflow_type}
                    </Descriptions.Item>
                  ) : null}
                  {definition.workflow_build_id ? (
                    <Descriptions.Item label="流程构建">
                      {definition.workflow_build_id}
                    </Descriptions.Item>
                  ) : null}
                </Descriptions>
                <Typography.Title level={5}>输入要求</Typography.Title>
                <pre className="assembly-schema">
                  {JSON.stringify(definition.input_schema, null, 2)}
                </pre>
                <Typography.Title level={5}>输出要求</Typography.Title>
                <pre className="assembly-schema">
                  {JSON.stringify(definition.output_schema, null, 2)}
                </pre>
              </>
            ),
          },
        ]}
      />
    </Card>
  );
}

function FixedVersion({
  object,
  selected,
  identity,
}: {
  object: RegistryObject;
  selected: RegistryVersion;
  identity: string;
}) {
  const detail = useQuery({
    queryKey: [
      "registry-library",
      identity,
      object.kind,
      object.id,
      "version",
      selected.snapshot.version,
      selected.checksum,
    ],
    queryFn: () => getRegistryVersion(object, selected),
  });
  if (detail.isError)
    return (
      <Alert
        type="error"
        title="固定版本读取失败"
        description={detail.error.message}
        action={<Button onClick={() => void detail.refetch()}>重试版本</Button>}
      />
    );
  return (
    <Card loading={detail.isLoading}>
      {detail.data ? <VersionDetails value={detail.data} /> : null}
    </Card>
  );
}

function ObjectVersions({
  tenant,
  kind,
  id,
  identity,
  principal,
  canManage,
}: {
  tenant: string;
  kind: RegistryKind;
  id: string;
  identity: string;
  principal: CurrentPrincipal;
  canManage: boolean;
}) {
  const [selectedVersion, setSelectedVersion] = useState<number>();
  const [editing, setEditing] = useState(false);
  const history = useQuery({
    queryKey: ["registry-library", identity, kind, id, "versions"],
    queryFn: () => listRegistryVersions(tenant, kind, id),
  });
  if (history.isError)
    return (
      <Alert
        type="error"
        title="能力历史读取失败"
        description={history.error.message}
        action={<Button onClick={() => void history.refetch()}>重试历史</Button>}
      />
    );
  if (!history.data) return <Card loading />;
  const { object, versions } = history.data;
  const selected = versions.find((v) => v.snapshot.version === selectedVersion);
  return (
    <Card title={object.name}>
      <Descriptions column={1} size="small">
        <Descriptions.Item label="状态">
          <Tag>{object.status === "active" ? "启用" : "停用"}</Tag>
        </Descriptions.Item>
        <Descriptions.Item label="标识">{object.business_key}</Descriptions.Item>
        <Descriptions.Item label="负责人">{object.owner_principal_id}</Descriptions.Item>
        <Descriptions.Item label="范围">
          {object.workspace_id
            ? `空间 ${object.workspace_id}`
            : object.organization_id
              ? `组织 ${object.organization_id}`
              : "当前租户"}
        </Descriptions.Item>
        <Descriptions.Item label="当前版本">
          {object.current_version ?? "尚未创建版本"}
        </Descriptions.Item>
      </Descriptions>
      {object.status === "disabled" ? (
        <Alert type="warning" title="此能力已停用，历史版本仅供核对" />
      ) : null}
      <Select
        aria-label="能力历史版本"
        placeholder="选择固定版本"
        value={selected?.snapshot.version}
        options={versions.map((v) => ({
          value: v.snapshot.version,
          label: `版本 ${v.snapshot.version} · ${v.snapshot.definition.name}${v.snapshot.version === object.current_version ? " · 当前" : ""}`,
        }))}
        onChange={setSelectedVersion}
        className="form-stack"
      />
      {!versions.length ? <Alert type="info" title="当前没有可读取的版本" /> : null}
      {canManage && object.status === "active" ? (
        <Space orientation="vertical" className="form-stack">
          <Button onClick={() => setEditing(!editing)}>
            {editing ? "关闭版本编辑" : "配置新版本"}
          </Button>
          {editing ? (
            <RegistryVersionEditor
              object={object}
              principal={principal}
              onSaved={() => history.refetch()}
            />
          ) : null}
        </Space>
      ) : null}
      {selected ? (
        <FixedVersion
          key={`${selected.snapshot.version}:${selected.checksum}`}
          object={object}
          selected={selected}
          identity={identity}
        />
      ) : null}
    </Card>
  );
}

function RegistryBrowser({
  tenant,
  kind,
  identity,
  principal,
  canManage,
}: {
  tenant: string;
  kind: RegistryKind;
  identity: string;
  principal: CurrentPrincipal;
  canManage: boolean;
}) {
  const queryClient = useQueryClient();
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string>();
  const [createdId, setCreatedId] = useState<string>();
  const [creating, setCreating] = useState(false);
  const cursor = cursors[cursors.length - 1];
  const page = useQuery({
    queryKey: ["registry-library", identity, kind, "objects", cursor],
    queryFn: () => listRegistryObjects(tenant, kind, cursor),
  });
  const items = page.isError ? [] : (page.data?.items ?? []);
  const term = search.trim().toLocaleLowerCase();
  const filtered = items.filter((item) =>
    `${item.name} ${item.business_key}`.toLocaleLowerCase().includes(term),
  );
  const selected = filtered.find((item) => item.id === selectedId);
  const detailId = !page.isError && !term && createdId === selectedId ? createdId : selected?.id;
  const next = page.isError ? null : page.data?.next_cursor;
  const repeatedCursor = next && cursors.includes(next);
  return (
    <Space orientation="vertical" className="form-stack" size="middle">
      <Space wrap>
        <Input
          aria-label="搜索当前页能力"
          placeholder="搜索当前页名称或标识"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <Button
          onClick={() =>
            void queryClient.invalidateQueries({ queryKey: ["registry-library", identity, kind] })
          }
        >
          刷新能力库
        </Button>
        {canManage ? (
          <Button onClick={() => setCreating(!creating)}>
            {creating ? "关闭新建能力" : "新建能力档案"}
          </Button>
        ) : null}
        <Typography.Text type="secondary">
          第 {cursors.length} 页 · 本页 {items.length} 项
        </Typography.Text>
      </Space>
      {canManage && creating ? (
        <NewRegistryObjectForm
          principal={principal}
          kind={kind}
          onCreated={(object) => {
            setCreating(false);
            setSearch("");
            setCreatedId(object.id);
            setSelectedId(object.id);
            void queryClient.invalidateQueries({ queryKey: ["registry-library", identity, kind] });
          }}
        />
      ) : null}
      {page.isError ? (
        <Alert type="error" title="能力列表读取失败" description={page.error.message} />
      ) : null}
      <Card loading={page.isLoading}>
        <List
          dataSource={filtered}
          locale={{ emptyText: term ? "本页没有匹配能力" : "当前页没有可读取的能力" }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Button
                  key="details"
                  onClick={() => setSelectedId(item.id)}
                  aria-label={`查看能力 ${item.name}`}
                >
                  查看版本
                </Button>,
              ]}
            >
              <List.Item.Meta title={item.name} description={item.business_key} />
              <Tag>{item.status === "active" ? "启用" : "停用"}</Tag>
              <Typography.Text>
                {item.current_version === null ? "无版本" : `当前 v${item.current_version}`}
              </Typography.Text>
            </List.Item>
          )}
        />
      </Card>
      <Space>
        <Button
          disabled={cursors.length === 1 || page.isFetching}
          onClick={() => {
            setSelectedId(undefined);
            setCursors(cursors.slice(0, -1));
          }}
        >
          上一页能力
        </Button>
        <Button
          disabled={!next || Boolean(repeatedCursor) || page.isFetching}
          onClick={() => {
            if (next) {
              setSelectedId(undefined);
              setCursors([...cursors, next]);
            }
          }}
        >
          下一页能力
        </Button>
      </Space>
      {repeatedCursor ? <Alert type="error" title="分页游标重复，请刷新能力库" /> : null}
      {detailId ? (
        <ObjectVersions
          key={detailId}
          tenant={tenant}
          kind={kind}
          id={detailId}
          identity={identity}
          principal={principal}
          canManage={canManage}
        />
      ) : null}
    </Space>
  );
}

export function RegistryLibrary({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const [selectedKind, setSelectedKind] = useState<RegistryKind>();
  const kinds = (Object.keys(registryFamilies) as RegistryKind[]).filter((kind) =>
    actions.includes(registryFamilies[kind].action),
  );
  const tenant = principal.selected_tenant_id;
  const kind = kinds.find((value) => value === selectedKind) ?? kinds[0];
  if (!tenant || !kind) return null;
  const identity = `${tenant}:${principal.principal_id}`;
  return (
    <section className="platform-section platform-section--wide" aria-label="能力版本库">
      <Typography.Title level={2}>能力版本库</Typography.Title>
      <Typography.Paragraph type="secondary">
        查看当前授权范围内的能力及固定版本。版本配置不代表已完成运行验证，装配和执行仍需通过服务端检查。
      </Typography.Paragraph>
      <Select
        aria-label="能力类别"
        value={kind}
        options={kinds.map((value) => ({ value, label: registryFamilies[value].label }))}
        onChange={setSelectedKind}
      />
      <RegistryBrowser
        key={`${identity}:${kind}`}
        tenant={tenant}
        kind={kind}
        identity={identity}
        principal={principal}
        canManage={principal.actor_type === "human" && actions.includes(registryManageAction(kind))}
      />
    </section>
  );
}

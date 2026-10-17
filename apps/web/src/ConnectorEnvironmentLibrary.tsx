import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  InputNumber,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useRef, useState } from "react";

import { ScopedObjectForm } from "./ScopedObjectForm";
import {
  connectorTargetChoices,
  createConnectorEnvironment,
  environmentConnectorChoices,
  environmentScopeAllows,
  getConnectorEnvironment,
  listConnectorEnvironments,
  reviseConnectorEnvironment,
  scopeOfEnvironment,
  type Environment,
  type EnvironmentCreate,
  type EnvironmentScope,
  type TargetChoice,
} from "./connectorEnvironmentApi";

const connectorKey = (value: Environment["connector"]) =>
  `${value.reference.object_id}:${value.reference.version}:${value.reference.checksum}`;
const profileName = (profile: TargetChoice["protocol_profile"]) =>
  profile === "gridcrew.synthetic.document-publication.http.v1" ? "隔离文档发布" : "只读资料";
function useEnvironmentSelection(
  scope: EnvironmentScope,
  principal: CurrentPrincipal,
  initial?: Environment,
) {
  const [targetKey, setTargetKey] = useState(initial?.target_key);
  const [connectorId, setConnectorId] = useState(
    initial ? connectorKey(initial.connector) : undefined,
  );
  const identity = `${scope.tenant_id}:${principal.principal_id}`;
  const targets = useQuery({
    queryKey: ["environment-authoring-targets", identity, scope],
    queryFn: () => connectorTargetChoices(scope),
  });
  const connectors = useQuery({
    queryKey: ["environment-authoring-connectors", identity],
    queryFn: () => environmentConnectorChoices(scope.tenant_id),
  });
  const target = targets.isError
    ? undefined
    : targets.data?.find((item) => item.target_key === targetKey);
  const eligible = (connectors.isError ? [] : (connectors.data ?? [])).filter(
    (item) =>
      environmentScopeAllows(scope, item.dependency.reference.scope) &&
      item.dependency.binding_id === target?.binding_id,
  );
  const connector = eligible.find((item) => connectorKey(item.dependency) === connectorId);
  function selection() {
    if (targets.isError || connectors.isError || !target || !connector)
      throw new Error("请选择当前范围内的受控目标及可读取连接器固定版本");
    return { target, connector: connector.dependency };
  }
  function fields(locked: boolean) {
    return (
      <Space orientation="vertical" className="form-stack">
        <Alert
          type="info"
          title="只选择服务端已登记的合成资料或隔离发布目标"
          description="不输入端点、密钥或凭据引用。保存配置不会验证连通性或发起资料读取；连接器部署和权限仍由服务端在保存时检查。"
        />
        {targets.isError ? (
          <Alert type="error" title="受控目标读取失败" description={targets.error.message} />
        ) : !targets.isLoading && !targets.data?.length ? (
          <Alert type="warning" title="当前范围尚无已登记目标，需由管理员在服务端登记" />
        ) : null}
        {connectors.isError ? (
          <Alert
            type="error"
            title="环境连接器版本读取失败"
            description={connectors.error.message}
          />
        ) : null}
        <Button
          onClick={() => {
            void targets.refetch();
            void connectors.refetch();
          }}
        >
          刷新环境配置选项
        </Button>
        <Select
          key={`targets:${JSON.stringify(scope)}:${targets.isError}`}
          aria-label="环境受控目标"
          placeholder="选择受控目标标识"
          value={target?.target_key}
          disabled={locked || targets.isError}
          loading={targets.isLoading}
          options={(targets.isError ? [] : (targets.data ?? [])).map((item) => ({
            value: item.target_key,
            label: `${item.target_key} · ${profileName(item.protocol_profile)}`,
          }))}
          onChange={setTargetKey}
        />
        <Select
          key={`connectors:${JSON.stringify(scope)}:${connectors.isError}:${target?.binding_id ?? ""}`}
          aria-label="环境连接器固定版本"
          placeholder="选择同范围或更广的连接器固定版本"
          value={connector ? connectorId : undefined}
          disabled={locked || connectors.isError || !target}
          loading={connectors.isLoading}
          options={eligible.map((item) => ({
            value: connectorKey(item.dependency),
            label: item.label,
          }))}
          onChange={setConnectorId}
        />
        {target ? (
          <Descriptions column={1} size="small">
            <Descriptions.Item label="环境用途">
              {profileName(target.protocol_profile)}
            </Descriptions.Item>
            <Descriptions.Item label="目标配置摘要">{target.target_checksum}</Descriptions.Item>
            <Descriptions.Item label="凭据引用状态">
              {target.credential_reference_configured
                ? "已登记引用，未验证凭据可用性"
                : "未登记凭据引用"}
            </Descriptions.Item>
            <Descriptions.Item label="目标连通性">未验证</Descriptions.Item>
          </Descriptions>
        ) : null}
        {target?.protocol_profile === "gridcrew.synthetic.document-publication.http.v1" ? (
          <Alert
            type="info"
            title="登记环境不会执行发布"
            description="正式任务仍需完成预览与独立审批；当前保存只登记受控目标和固定连接器版本。"
          />
        ) : null}
      </Space>
    );
  }
  return { selection, fields };
}

export function CreateEnvironmentForm({
  principal,
  onCreated,
}: {
  principal: CurrentPrincipal;
  onCreated: (value: Environment) => void;
}) {
  const tenant = principal.selected_tenant_id ?? "";
  const [scope, setScope] = useState<EnvironmentScope>({
    tenant_id: tenant,
    organization_id: null,
    workspace_id: null,
  });
  const picker = useEnvironmentSelection(scope, principal);
  const frozen = useRef<{
    operation: string;
    payload: EnvironmentCreate;
    target: TargetChoice;
  } | null>(null);
  return (
    <ScopedObjectForm
      noun="环境"
      label="连接环境"
      principal={principal}
      intro="先选择归属范围，再选择连接器版本和受控目标；一次保存环境配置。负责人为当前登录人。"
      saveLabel="保存连接环境"
      onScopeChange={({ organizationId, workspaceId }) =>
        setScope({
          tenant_id: tenant,
          organization_id: organizationId ?? null,
          workspace_id: workspaceId ?? null,
        })
      }
      validateConfiguration={() => {
        picker.selection();
      }}
      renderConfiguration={({ locked }) => picker.fields(locked)}
      onCreate={(metadata, csrf, operation) => {
        if (frozen.current?.operation !== operation) {
          const value = picker.selection();
          frozen.current = {
            operation,
            payload: { metadata, connector: value.connector, target_key: value.target.target_key },
            target: value.target,
          };
        }
        return createConnectorEnvironment(
          tenant,
          frozen.current.payload,
          frozen.current.target,
          csrf,
          operation,
        );
      }}
      onCreated={onCreated}
    />
  );
}

export function ReviseEnvironmentForm({
  object,
  principal,
  onSaved,
}: {
  object: Environment;
  principal: CurrentPrincipal;
  onSaved: (value: Environment) => Promise<unknown>;
}) {
  const picker = useEnvironmentSelection(scopeOfEnvironment(object), principal, object);
  const [reason, setReason] = useState("");
  const frozen = useRef<{
    object: Environment;
    connector: Environment["connector"];
    target: TargetChoice;
    reason: string;
    operation: string;
  } | null>(null);
  const save = useMutation({
    mutationFn: () => {
      if (!frozen.current) {
        if (!reason.trim()) throw new Error("请填写环境修订说明");
        const selected = picker.selection();
        frozen.current = {
          object,
          connector: selected.connector,
          target: selected.target,
          reason: reason.trim(),
          operation: crypto.randomUUID(),
        };
      }
      const value = frozen.current;
      return reviseConnectorEnvironment(
        value.object,
        value.connector,
        value.target,
        value.reason,
        principal.csrf_token,
        value.operation,
      );
    },
    onSuccess: async (value) => {
      await onSaved(value);
    },
  });
  const locked = save.isPending || frozen.current !== null;
  return (
    <Card size="small" title="保存连接环境新版本">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph type="secondary">
          历史配置保持原值，修订按当前环境版本检查并发。当前版本 {object.current_version}。
        </Typography.Paragraph>
        {picker.fields(locked)}
        <Input.TextArea
          aria-label="环境修订说明"
          placeholder="本次修订说明"
          maxLength={512}
          value={reason}
          disabled={locked}
          onChange={(event) => setReason(event.target.value)}
        />
        <Button
          type="primary"
          loading={save.isPending}
          disabled={save.isSuccess}
          onClick={() => save.mutate()}
        >
          {frozen.current && !save.isSuccess ? "重试保存同一环境版本" : "保存环境新版本"}
        </Button>
        {save.isError ? (
          <Alert
            type="error"
            title="环境修订尚未确认保存"
            description={`${save.error.message}。可按原参数重试；调整配置需关闭编辑并重新读取。`}
          />
        ) : null}
        {save.isSuccess ? (
          <Alert
            type="success"
            title={`连接环境版本 ${save.data.reference.version} 已保存`}
            description="这是配置保存回执，连通性和运行资格另行检查。"
          />
        ) : null}
      </Space>
    </Card>
  );
}

function EnvironmentSummary({ value }: { value: Environment }) {
  return (
    <Card size="small" title={`${value.name} · 固定环境版本 ${value.reference.version}`}>
      <Descriptions column={1} size="small">
        <Descriptions.Item label="环境标识">{value.business_key}</Descriptions.Item>
        <Descriptions.Item label="环境状态">
          {value.status === "active" ? "启用" : "停用"}
        </Descriptions.Item>
        <Descriptions.Item label="环境负责人">{value.owner_principal_id}</Descriptions.Item>
        <Descriptions.Item label="环境范围">
          {value.workspace_id
            ? `空间 ${value.workspace_id}`
            : value.organization_id
              ? `组织 ${value.organization_id}`
              : "当前租户"}
        </Descriptions.Item>
        <Descriptions.Item label="环境版本摘要">{value.reference.checksum}</Descriptions.Item>
        <Descriptions.Item label="连接器固定版本">
          {value.connector.reference.object_id} · 版本 {value.connector.reference.version}
        </Descriptions.Item>
        <Descriptions.Item label="连接器版本摘要">
          {value.connector.reference.checksum}
        </Descriptions.Item>
        <Descriptions.Item label="受控目标标识">{value.target_key}</Descriptions.Item>
        <Descriptions.Item label="环境用途">
          {profileName(value.protocol_profile)}
        </Descriptions.Item>
        <Descriptions.Item label="目标配置摘要">{value.target_checksum}</Descriptions.Item>
        <Descriptions.Item label="凭据引用">
          {value.credential_reference_configured
            ? "已登记引用，未验证凭据可用性"
            : "未登记凭据引用"}
        </Descriptions.Item>
        <Descriptions.Item label="目标连通性">未验证</Descriptions.Item>
      </Descriptions>
    </Card>
  );
}
function HistoricalEnvironment({
  object,
  version,
  principal,
}: {
  object: Environment;
  version: number;
  principal: CurrentPrincipal;
}) {
  const value = useQuery({
    queryKey: [
      "connector-environment-library",
      object.tenant_id,
      principal.principal_id,
      object.id,
      "version",
      version,
    ],
    queryFn: () => getConnectorEnvironment(object.tenant_id, object.id, version),
  });
  if (value.isError)
    return (
      <Alert
        type="error"
        title="指定环境版本读取失败"
        description={value.error.message}
        action={<Button onClick={() => void value.refetch()}>重试指定环境版本</Button>}
      />
    );
  return (
    <Card loading={value.isLoading}>
      {value.data ? <EnvironmentSummary value={value.data} /> : null}
    </Card>
  );
}
function EnvironmentDetails({
  selected,
  principal,
  actions,
}: {
  selected: Environment;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const [number, setNumber] = useState<number>();
  const [requested, setRequested] = useState<number>();
  const [editing, setEditing] = useState(false);
  const current = useQuery({
    queryKey: [
      "connector-environment-library",
      selected.tenant_id,
      principal.principal_id,
      selected.id,
      "current",
    ],
    queryFn: () => getConnectorEnvironment(selected.tenant_id, selected.id),
  });
  if (current.isError)
    return (
      <Alert
        type="error"
        title="连接环境详情读取失败"
        description={current.error.message}
        action={<Button onClick={() => void current.refetch()}>重试环境详情</Button>}
      />
    );
  if (!current.data) return <Card loading />;
  const object = current.data;
  const canManage =
    principal.actor_type === "human" &&
    actions.includes("connector:manage") &&
    object.status === "active";
  return (
    <Space orientation="vertical" className="form-stack">
      <EnvironmentSummary value={object} />
      <Space>
        <InputNumber
          aria-label="指定环境版本号"
          min={1}
          max={2147483647}
          precision={0}
          value={number ?? object.current_version}
          onChange={(value) => setNumber(value ?? undefined)}
        />
        <Button onClick={() => setRequested(number ?? object.current_version)}>
          读取指定环境版本
        </Button>
      </Space>
      {requested ? (
        <HistoricalEnvironment
          key={requested}
          object={object}
          version={requested}
          principal={principal}
        />
      ) : null}
      {canManage ? (
        <Button onClick={() => setEditing(!editing)}>
          {editing ? "关闭环境修订" : "修订当前环境"}
        </Button>
      ) : null}
      {canManage && editing ? (
        <ReviseEnvironmentForm
          object={object}
          principal={principal}
          onSaved={() => current.refetch()}
        />
      ) : null}
    </Space>
  );
}

export function ConnectorEnvironmentLibrary({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const tenant = principal.selected_tenant_id;
  if (!tenant || !actions.includes("connector:read")) return null;
  return (
    <EnvironmentBrowser
      key={`${tenant}:${principal.principal_id}`}
      tenant={tenant}
      principal={principal}
      actions={actions}
    />
  );
}
function EnvironmentBrowser({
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
  const [created, setCreated] = useState<Environment>();
  const [creating, setCreating] = useState(false);
  const [saved, setSaved] = useState<string>();
  const cursor = cursors[cursors.length - 1];
  const page = useQuery({
    queryKey: ["connector-environment-library", tenant, principal.principal_id, "objects", cursor],
    queryFn: () => listConnectorEnvironments(tenant, cursor),
  });
  const term = search.trim().toLocaleLowerCase();
  const items = (page.isError ? [] : (page.data?.items ?? [])).filter((item) =>
    `${item.name} ${item.business_key}`.toLocaleLowerCase().includes(term),
  );
  const detail =
    !page.isError && !term && created?.id === selected
      ? created
      : items.find((item) => item.id === selected);
  const next = page.isError ? null : page.data?.next_cursor;
  const repeated = next && cursors.includes(next);
  const canManage = principal.actor_type === "human" && actions.includes("connector:manage");
  return (
    <section className="platform-section platform-section--wide" aria-label="连接环境配置">
      <Typography.Title level={2}>连接环境配置</Typography.Title>
      <Typography.Paragraph type="secondary">
        将连接器固定版本关联至受控目标。环境版本可供员工装配，配置保存不代表目标可用或获得运行资格。
      </Typography.Paragraph>
      <Space orientation="vertical" className="form-stack" size="middle">
        <Space wrap>
          <Input
            aria-label="搜索当前页环境"
            placeholder="搜索当前页名称或标识"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          <Button
            onClick={() =>
              void client.invalidateQueries({
                queryKey: ["connector-environment-library", tenant, principal.principal_id],
              })
            }
          >
            刷新连接环境
          </Button>
          {canManage ? (
            <Button onClick={() => setCreating(!creating)}>
              {creating ? "关闭新建环境" : "新建连接环境"}
            </Button>
          ) : null}
          <Typography.Text type="secondary">
            第 {cursors.length} 页 · 本页 {page.isError ? 0 : (page.data?.items.length ?? 0)} 项
          </Typography.Text>
        </Space>
        {saved && !page.isError ? (
          <Alert
            type="success"
            title={`连接环境 ${saved} 已保存`}
            description="这是保存回执，详情需重新读取核对。"
          />
        ) : null}
        {canManage && creating ? (
          <CreateEnvironmentForm
            principal={principal}
            onCreated={(value) => {
              setCreating(false);
              setCreated(value);
              setSaved(value.name);
              setSelected(value.id);
              setSearch("");
              void client.invalidateQueries({
                queryKey: ["connector-environment-library", tenant, principal.principal_id],
              });
            }}
          />
        ) : null}
        {page.isError ? (
          <Alert type="error" title="连接环境列表读取失败" description={page.error.message} />
        ) : (
          <Card loading={page.isLoading}>
            <List
              dataSource={items}
              locale={{ emptyText: term ? "本页没有匹配环境" : "本页没有可读取的连接环境" }}
              renderItem={(item) => (
                <List.Item
                  actions={[
                    <Button
                      key="read"
                      aria-label={`查看环境 ${item.name}`}
                      onClick={() => setSelected(item.id)}
                    >
                      查看配置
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
            上一页环境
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
            下一页环境
          </Button>
        </Space>
        {repeated ? <Alert type="error" title="环境分页游标重复，请重新查询" /> : null}
        {detail ? (
          <EnvironmentDetails
            key={detail.id}
            selected={detail}
            principal={principal}
            actions={actions}
          />
        ) : null}
      </Space>
    </section>
  );
}

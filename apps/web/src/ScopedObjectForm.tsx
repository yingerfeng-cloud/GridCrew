import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Input, Select, Space, Typography } from "antd";
import { useRef, useState } from "react";
import type { ReactNode } from "react";

import { listAuthoringOrganizations, listAuthoringWorkspaces } from "./authoringScopeApi";
type Metadata = components["schemas"]["CreateRegistryObjectRequest"];

export function ScopedObjectForm<T>({
  principal,
  noun,
  label,
  onCreate,
  onCreated,
  intro,
  saveLabel,
  validateConfiguration,
  renderConfiguration,
  onScopeChange,
}: {
  principal: CurrentPrincipal;
  noun: "能力" | "策略" | "知识" | "环境";
  label: string;
  onCreate: (payload: Metadata, csrf: string, operation: string) => Promise<T>;
  onCreated: (object: T) => void;
  intro?: string;
  saveLabel?: string;
  validateConfiguration?: (metadata: Metadata) => void;
  onScopeChange?: (scope: { organizationId?: string; workspaceId?: string }) => void;
  renderConfiguration?: (state: {
    locked: boolean;
    organizationId?: string;
    workspaceId?: string;
  }) => ReactNode;
}) {
  const tenant = principal.selected_tenant_id ?? "";
  const identity = `${tenant}:${principal.principal_id}`;
  const [businessKey, setBusinessKey] = useState("");
  const [name, setName] = useState("");
  const [organizationId, setOrganizationId] = useState<string>();
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [reason, setReason] = useState("");
  const attempt = useRef<{ payload: Metadata; operation: string } | null>(null);
  const organizations = useQuery({
    queryKey: ["scoped-authoring-organizations", identity],
    queryFn: () => listAuthoringOrganizations(tenant),
  });
  const workspaces = useQuery({
    queryKey: ["scoped-authoring-workspaces", identity],
    queryFn: () => listAuthoringWorkspaces(tenant),
  });
  const create = useMutation({
    mutationFn: () => {
      if (!attempt.current) {
        if (!/^[a-z][a-z0-9_.-]{0,127}$/.test(businessKey.trim()) || !name.trim() || !reason.trim())
          throw new Error("请填写合法的标识、名称和创建说明");
        const org = organizations.data?.items.find(
          (item) =>
            item.id === organizationId && item.tenant_id === tenant && item.status === "active",
        );
        const workspace = workspaces.data?.items.find(
          (item) =>
            item.id === workspaceId &&
            item.organization_id === organizationId &&
            item.tenant_id === tenant &&
            item.status === "active",
        );
        if (
          (organizationId && (!org || organizations.isError)) ||
          (workspaceId && (!workspace || workspaces.isError))
        )
          throw new Error("所选组织或空间已不可用，请重新查询");
        const payload: Metadata = {
          business_key: businessKey.trim(),
          name: name.trim(),
          organization_id: organizationId ?? null,
          workspace_id: workspaceId ?? null,
          owner_principal_id: principal.principal_id,
          reason: reason.trim(),
        };
        validateConfiguration?.(payload);
        attempt.current = {
          payload,
          operation: crypto.randomUUID(),
        };
      }
      return onCreate(attempt.current.payload, principal.csrf_token, attempt.current.operation);
    },
    onSuccess: (object) => {
      onCreated(object);
    },
  });
  const locked = create.isPending || attempt.current !== null;
  return (
    <Card size="small" title={`新建${label}档案`}>
      <Space orientation="vertical" className="form-stack">
        <Typography.Text type="secondary">
          {intro ?? "先保存名称与归属，再配置固定版本。负责人为当前登录人。"}
        </Typography.Text>
        <Input
          aria-label={`新${noun}标识`}
          placeholder="英文标识，例如 document-check"
          maxLength={128}
          value={businessKey}
          disabled={locked}
          onChange={(event) => setBusinessKey(event.target.value)}
        />
        <Input
          aria-label={`新${noun}名称`}
          placeholder={`${noun}名称`}
          maxLength={256}
          value={name}
          disabled={locked}
          onChange={(event) => setName(event.target.value)}
        />
        <Select
          key={`organizations:${organizations.isError}`}
          aria-label={`新${noun}所属组织`}
          allowClear
          placeholder="租户范围（可选择组织）"
          value={organizations.isError ? undefined : organizationId}
          disabled={locked}
          loading={organizations.isLoading}
          options={(organizations.isError ? [] : (organizations.data?.items ?? []))
            .filter((item) => item.tenant_id === tenant && item.status === "active")
            .map((item) => ({ value: item.id, label: item.name }))}
          onChange={(value: string | undefined) => {
            setOrganizationId(value);
            setWorkspaceId(undefined);
            onScopeChange?.({ organizationId: value });
          }}
        />
        <Select
          key={`workspaces:${organizationId ?? ""}:${workspaces.isError}`}
          aria-label={`新${noun}所属空间`}
          allowClear
          placeholder="组织范围（可选择空间）"
          value={workspaces.isError ? undefined : workspaceId}
          disabled={locked || !organizationId}
          loading={workspaces.isLoading}
          options={(workspaces.isError ? [] : (workspaces.data?.items ?? []))
            .filter(
              (item) =>
                item.tenant_id === tenant &&
                item.organization_id === organizationId &&
                item.status === "active",
            )
            .map((item) => ({ value: item.id, label: item.name }))}
          onChange={(value: string | undefined) => {
            setWorkspaceId(value);
            onScopeChange?.({ organizationId, workspaceId: value });
          }}
        />
        {organizations.isError || workspaces.isError ? (
          <Alert type="warning" title="部分范围选项读取失败，可刷新后重试" />
        ) : null}
        {renderConfiguration?.({ locked, organizationId, workspaceId })}
        <Input.TextArea
          aria-label={`${noun}创建说明`}
          placeholder="创建说明"
          maxLength={512}
          value={reason}
          disabled={locked}
          onChange={(event) => setReason(event.target.value)}
        />
        <Button type="primary" loading={create.isPending} onClick={() => create.mutate()}>
          {attempt.current ? "重试保存同一档案" : (saveLabel ?? `保存${noun}档案`)}
        </Button>
        {create.isError ? (
          <Alert
            type="error"
            title={`${noun}档案尚未确认保存`}
            description={`${create.error.message}。已发出的提交保留原参数和操作标识，可重试同一操作；关闭后重新打开会重新读取。`}
          />
        ) : null}
      </Space>
    </Card>
  );
}

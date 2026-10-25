import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Input, List, Select, Space, Typography } from "antd";
import { useRef, useState } from "react";

import { listOrganizations } from "./api";
import {
  createAssemblyEmployee,
  importPlatformTemplate,
  listAssemblyTemplates,
  listPlatformTemplates,
  type DraftView,
  type Employee,
  type NewAssemblyEmployee,
} from "./assemblyApi";

export function CreateAssemblyEmployee({
  principal,
  actions,
  onCreated,
}: {
  principal: CurrentPrincipal;
  actions: string[];
  onCreated: (value: { employee: Employee; draft: DraftView }) => void;
}) {
  const queryClient = useQueryClient();
  const tenant = principal.selected_tenant_id;
  const [templateKey, setTemplateKey] = useState<string>();
  const [organizationId, setOrganizationId] = useState<string>();
  const [businessKey, setBusinessKey] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [reason, setReason] = useState("");
  const [platformVersionKey, setPlatformVersionKey] = useState<string>();
  const [importKey, setImportKey] = useState("");
  const createAttempt = useRef<{ payload: string; operation: string } | null>(null);
  const importAttempt = useRef<{ payload: string; operation: string } | null>(null);
  const templates = useQuery({
    queryKey: ["assembly-templates", tenant],
    queryFn: listAssemblyTemplates,
  });
  const platform = useQuery({
    queryKey: ["platform-position-templates", tenant],
    queryFn: listPlatformTemplates,
  });
  const organizations = useQuery({
    queryKey: ["organizations", tenant],
    queryFn: listOrganizations,
  });
  const selected = templates.data?.find(
    (v) => `${v.template.id}:${v.version.version}` === templateKey,
  );
  const platformSource = platform.data?.find((v) => `${v.key}:${v.version}` === platformVersionKey);
  const canCreate =
    principal.actor_type === "human" &&
    ["position:manage", "digital_employee:manage", "employee_assembly:manage"].every((v) =>
      actions.includes(v),
    );
  const importSource = useMutation({
    mutationFn: () => {
      if (!platformSource || !importKey.trim() || !reason.trim())
        throw new Error("请选择平台模板并填写模板标识和说明");
      const payload = JSON.stringify({
        source: platformSource.checksum,
        key: importKey.trim(),
        reason: reason.trim(),
      });
      if (importAttempt.current?.payload !== payload)
        importAttempt.current = { payload, operation: crypto.randomUUID() };
      return importPlatformTemplate(
        platformSource,
        importKey.trim(),
        reason.trim(),
        principal.csrf_token,
        importAttempt.current.operation,
      );
    },
    onSuccess: (value) => {
      setTemplateKey(`${value.template_id}:${value.version}`);
      void queryClient.invalidateQueries({ queryKey: ["assembly-templates", tenant] });
    },
  });
  const create = useMutation({
    mutationFn: () => {
      if (
        !selected ||
        !organizationId ||
        !businessKey.trim() ||
        !displayName.trim() ||
        !reason.trim()
      )
        throw new Error("请完成模板、组织和员工身份配置");
      const input: NewAssemblyEmployee = {
        templateId: selected.template.id,
        templateVersion: selected.version.version,
        organizationId,
        ownerPrincipalId: principal.principal_id,
        businessKey: businessKey.trim(),
        displayName: displayName.trim(),
        reason: reason.trim(),
      };
      const payload = JSON.stringify(input);
      if (createAttempt.current?.payload !== payload)
        createAttempt.current = { payload, operation: crypto.randomUUID() };
      return createAssemblyEmployee(input, principal.csrf_token, createAttempt.current.operation);
    },
    onSuccess: (value) => {
      void queryClient.invalidateQueries({ queryKey: ["assembly-employees", tenant] });
      onCreated(value);
    },
  });
  const frozen = create.isPending || create.isError;

  return (
    <Card title="从岗位模板创建员工" className="assembly-editor">
      {templates.isError ? (
        <Alert type="error" title="租户模板载入失败" description={templates.error.message} />
      ) : null}
      {platform.isError ? (
        <Alert type="error" title="平台模板载入失败" description={platform.error.message} />
      ) : null}
      {actions.includes("position_template:manage") ? (
        <>
          <Typography.Paragraph>
            选择平台模板及版本后复制到当前租户。模板只提供职责与装配要求，不授予权限。
          </Typography.Paragraph>
          <div className="assembly-field">
            <label htmlFor="assembly-platform-source">平台岗位模板</label>
            <Select
              id="assembly-platform-source"
              value={platformVersionKey}
              onChange={setPlatformVersionKey}
              disabled={frozen || importSource.isPending}
              options={platform.data?.map((v) => ({
                value: `${v.key}:${v.version}`,
                label: `${v.name} · V${v.version}`,
              }))}
            />
          </div>
          {platformSource ? (
            <List
              size="small"
              dataSource={platformSource.responsibilities}
              renderItem={(v) => <List.Item>{v}</List.Item>}
            />
          ) : null}
          <div className="assembly-field">
            <label htmlFor="assembly-template-key">租户模板标识</label>
            <Input
              id="assembly-template-key"
              value={importKey}
              onChange={(e) => setImportKey(e.target.value)}
              maxLength={128}
              disabled={frozen || importSource.isPending}
            />
          </div>
          <Button
            onClick={() => importSource.mutate()}
            loading={importSource.isPending}
            disabled={frozen || !platformSource || !importKey.trim() || !reason.trim()}
          >
            复制到当前租户
          </Button>
          {importSource.isError ? (
            <Alert type="error" title="模板复制失败" description={importSource.error.message} />
          ) : null}
          {importSource.isSuccess ? (
            <Alert type="success" title={`租户模板版本 ${importSource.data.version} 已保存`} />
          ) : null}
        </>
      ) : null}
      <div className="assembly-field">
        <label htmlFor="assembly-new-template">岗位模板版本</label>
        <Select
          id="assembly-new-template"
          value={templateKey}
          onChange={setTemplateKey}
          loading={templates.isLoading}
          disabled={frozen || importSource.isPending}
          options={templates.data?.map((v) => ({
            value: `${v.template.id}:${v.version.version}`,
            label: `${v.version.name} · v${v.version.version}`,
          }))}
        />
      </div>
      {selected?.version.blueprint ? (
        <List
          size="small"
          header="岗位禁区"
          dataSource={selected.version.blueprint.prohibited_goals}
          renderItem={(v) => <List.Item>{v}</List.Item>}
        />
      ) : null}
      <div className="assembly-field">
        <label htmlFor="assembly-new-organization">所属组织</label>
        <Select
          id="assembly-new-organization"
          value={organizationId}
          onChange={setOrganizationId}
          disabled={frozen}
          loading={organizations.isLoading}
          options={organizations.data?.items
            .filter((v) => v.status === "active")
            .map((v) => ({ value: v.id, label: v.name }))}
        />
      </div>
      {organizations.isError ? (
        <Alert type="error" title="组织载入失败" description={organizations.error.message} />
      ) : null}
      <div className="assembly-field">
        <label htmlFor="assembly-new-name">员工名称</label>
        <Input
          id="assembly-new-name"
          value={displayName}
          onChange={(e) => setDisplayName(e.target.value)}
          maxLength={256}
          disabled={frozen}
        />
      </div>
      <div className="assembly-field">
        <label htmlFor="assembly-new-key">员工标识</label>
        <Input
          id="assembly-new-key"
          value={businessKey}
          onChange={(e) => setBusinessKey(e.target.value)}
          maxLength={110}
          disabled={frozen}
        />
      </div>
      <Typography.Paragraph>责任人：{principal.display_name}</Typography.Paragraph>
      <div className="assembly-field">
        <label htmlFor="assembly-create-reason">创建或复制说明</label>
        <Input
          id="assembly-create-reason"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={512}
          disabled={frozen || importSource.isPending}
        />
      </div>
      <Space wrap>
        <Button
          type="primary"
          onClick={() => create.mutate()}
          loading={create.isPending}
          disabled={
            !canCreate ||
            importSource.isPending ||
            !selected ||
            !organizationId ||
            !displayName.trim() ||
            !businessKey.trim() ||
            !reason.trim()
          }
        >
          创建员工并开始装配
        </Button>
        {create.isError ? (
          <Button
            onClick={() => {
              create.reset();
              createAttempt.current = null;
            }}
          >
            退出本次配置
          </Button>
        ) : null}
      </Space>
      {create.isError ? (
        <Alert type="error" title="创建尚未完成" description={create.error.message} />
      ) : null}
      {!canCreate ? <Alert type="info" title="当前身份缺少创建岗位、员工或装配草稿的权限" /> : null}
    </Card>
  );
}

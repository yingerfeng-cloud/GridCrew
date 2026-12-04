import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Input, InputNumber, Select, Space, Typography } from "antd";
import { useRef, useState } from "react";

import { listAuthoringWorkspaces } from "./authoringScopeApi";
import {
  appendRuntimePolicy,
  dataScopePermissionChoices,
  type PolicyDefinition,
  type RuntimePolicyObject,
} from "./runtimePolicyApi";
import {
  budgetFields,
  checkedDefinition,
  newPolicyDefinition,
  yuan,
  type BudgetText,
} from "./runtimePolicyForm";

const refKey = (reference: { object_id: string; version: number; checksum: string }) =>
  `${reference.object_id}:${reference.version}:${reference.checksum}`;
function NumberField({
  label,
  value,
  maximum,
  minimum = 1,
  locked,
  onChange,
}: {
  label: string;
  value: number;
  maximum: number;
  minimum?: number;
  locked: boolean;
  onChange: (value: number) => void;
}) {
  return (
    <label>
      <Typography.Text>{label}</Typography.Text>
      <InputNumber
        aria-label={label}
        min={minimum}
        max={maximum}
        precision={0}
        value={value}
        disabled={locked}
        onChange={(next) => {
          if (next !== null) onChange(next);
        }}
      />
    </label>
  );
}

export function RuntimePolicyEditor({
  object,
  principal,
  actions,
  initial,
  onSaved,
}: {
  object: RuntimePolicyObject;
  principal: CurrentPrincipal;
  actions: string[];
  initial?: PolicyDefinition;
  onSaved: () => Promise<unknown>;
}) {
  const identity = `${object.tenant_id}:${principal.principal_id}`;
  const [definition, setDefinition] = useState<PolicyDefinition>(
    () => initial ?? newPolicyDefinition(object.kind, object.name),
  );
  const [amounts, setAmounts] = useState<BudgetText>(() =>
    definition.kind === "model_policy" && definition.budgets
      ? {
          total: yuan(definition.budgets.total),
          daily: yuan(definition.budgets.daily),
          round: yuan(definition.budgets.round),
          task: yuan(definition.budgets.task),
        }
      : { total: "500", daily: "100", round: "30", task: "1" },
  );
  const [variables, setVariables] = useState(
    definition.kind === "prompt" ? definition.input_variables.join("\n") : "",
  );
  const [reason, setReason] = useState("");
  const attempt = useRef<{
    object: RuntimePolicyObject;
    definition: PolicyDefinition;
    reason: string;
    operation: string;
  } | null>(null);
  const canReadRules = actions.includes("policy:read");
  const permissionChoices = useQuery({
    queryKey: ["runtime-policy-permission-choices", identity],
    queryFn: () => dataScopePermissionChoices(object.tenant_id),
    enabled: definition.kind === "data_scope_policy" && canReadRules,
  });
  const workspaces = useQuery({
    queryKey: ["runtime-policy-workspace-choices", identity],
    queryFn: () => listAuthoringWorkspaces(object.tenant_id),
    enabled: definition.kind === "data_scope_policy",
  });
  const allowedWorkspaces = (workspaces.isError ? [] : (workspaces.data?.items ?? [])).filter(
    (item) =>
      item.tenant_id === object.tenant_id &&
      item.status === "active" &&
      (!object.organization_id || item.organization_id === object.organization_id) &&
      (!object.workspace_id || item.id === object.workspace_id),
  );
  const save = useMutation({
    mutationFn: () => {
      if (!attempt.current) {
        if (!reason.trim()) throw new Error("请填写策略版本修改说明");
        let current = definition;
        if (current.kind === "data_scope_policy") {
          if (
            !canReadRules ||
            permissionChoices.isError ||
            !permissionChoices.data ||
            workspaces.isError ||
            !workspaces.data
          )
            throw new Error("请先完成权限规则与空间的授权读取");
          const available = new Set(permissionChoices.data.map((item) => refKey(item.reference)));
          if (
            current.permission_policies.some((item) => !available.has(refKey(item))) ||
            current.workspace_ids.some((id) => !allowedWorkspaces.some((item) => item.id === id))
          )
            throw new Error("所选权限规则或空间已不可用，请重新查询");
        }
        if (current.kind === "prompt")
          current = {
            ...current,
            input_variables: variables
              .split("\n")
              .map((item) => item.trim())
              .filter(Boolean),
          };
        attempt.current = {
          object,
          definition: checkedDefinition(current, amounts),
          reason: reason.trim(),
          operation: crypto.randomUUID(),
        };
      }
      const value = attempt.current;
      return appendRuntimePolicy(
        value.object,
        value.definition,
        value.reason,
        principal.csrf_token,
        value.operation,
      );
    },
    onSuccess: async () => {
      await onSaved();
    },
  });
  const locked = save.isPending || attempt.current !== null;
  const dataUnready =
    definition.kind === "data_scope_policy" &&
    (!canReadRules ||
      permissionChoices.isLoading ||
      permissionChoices.isError ||
      workspaces.isLoading ||
      workspaces.isError);
  return (
    <Card size="small" title="编辑新的策略固定版本">
      <Space orientation="vertical" className="form-stack">
        <Input
          aria-label="策略版本名称"
          value={definition.name}
          maxLength={256}
          disabled={locked}
          onChange={(event) => setDefinition({ ...definition, name: event.target.value })}
        />
        {definition.kind === "model_policy" ? (
          <>
            <Alert
              type="info"
              title="千问 Flash 主模型 · 豆包 Lite 备用"
              description="仅允许合成非敏感验收文本。以下是配置上限；账户、价格及实际调用需另行验证，保存策略不会启用模型。"
            />
            {budgetFields.map((field) => (
              <label key={field}>
                <Typography.Text>
                  {
                    {
                      total: "总预算（元）",
                      daily: "每日预算（元）",
                      round: "每轮预算（元）",
                      task: "每任务预算（元）",
                    }[field]
                  }
                </Typography.Text>
                <Input
                  aria-label={`策略${field}预算`}
                  inputMode="decimal"
                  value={amounts[field]}
                  disabled={locked}
                  onChange={(event) => setAmounts({ ...amounts, [field]: event.target.value })}
                />
              </label>
            ))}
            <NumberField
              label="单次输入 Token 上限"
              value={definition.max_input_tokens}
              maximum={8000}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_input_tokens: value })}
            />
            <NumberField
              label="单次输出 Token 上限"
              value={definition.max_output_tokens}
              maximum={2000}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_output_tokens: value })}
            />
            <NumberField
              label="每案例 Token 上限"
              value={definition.max_case_tokens}
              maximum={60000}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_case_tokens: value })}
            />
            <NumberField
              label="模型调用次数上限"
              value={definition.max_model_calls}
              maximum={6}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_model_calls: value })}
            />
            <NumberField
              label="请求时限秒数"
              value={definition.request_timeout_seconds}
              maximum={60}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, request_timeout_seconds: value })}
            />
            <NumberField
              label="连接时限秒数"
              value={definition.connect_timeout_seconds}
              maximum={5}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, connect_timeout_seconds: value })}
            />
            <NumberField
              label="输出修复次数上限"
              value={definition.max_repairs}
              maximum={1}
              minimum={0}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_repairs: value })}
            />
          </>
        ) : definition.kind === "autonomy_policy" ? (
          <>
            <Alert type="info" title="高风险动作始终需要审批" />
            <Select
              aria-label="策略最高自治等级"
              value={definition.maximum_level}
              disabled={locked}
              options={[
                { value: "L0", label: "L0 · 查询" },
                { value: "L1", label: "L1 · 生成草稿" },
                { value: "L2", label: "L2 · 受控低风险执行" },
                { value: "L3", label: "L3 · 审批后外部写入" },
              ]}
              onChange={(value) => setDefinition({ ...definition, maximum_level: value })}
            />
            <NumberField
              label="智能步骤上限"
              value={definition.max_steps}
              maximum={8}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_steps: value })}
            />
            <NumberField
              label="自治模型调用上限"
              value={definition.max_model_calls}
              maximum={6}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_model_calls: value })}
            />
            <NumberField
              label="工具操作上限"
              value={definition.max_tool_operations}
              maximum={4}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_tool_operations: value })}
            />
            <NumberField
              label="自动执行时限秒数"
              value={definition.max_automatic_seconds}
              maximum={300}
              locked={locked}
              onChange={(value) => setDefinition({ ...definition, max_automatic_seconds: value })}
            />
          </>
        ) : definition.kind === "memory_policy" ? (
          <>
            <Select
              aria-label="策略记忆范围"
              value={definition.scope_mode}
              disabled={locked}
              options={[
                { value: "task", label: "仅当前任务" },
                { value: "task_and_explicit_session", label: "当前任务及明确关联的会话" },
              ]}
              onChange={(value) => setDefinition({ ...definition, scope_mode: value })}
            />
            <Alert type="info" title="长期写入关闭；每次读取检查当前权限；任务结束后上下文失效" />
          </>
        ) : definition.kind === "data_scope_policy" ? (
          <>
            <Alert
              type="info"
              title="仅合成非敏感资料"
              description="选择空间和权限规则不会授予身份权限或激活空间资格。不选空间时，使用策略档案的范围并接受当前权限检查。"
            />
            {!canReadRules ? (
              <Alert type="warning" title="当前身份缺少权限规则读取权限" />
            ) : permissionChoices.isError ? (
              <Alert
                type="error"
                title="权限规则读取失败"
                description={permissionChoices.error.message}
              />
            ) : null}
            {workspaces.isError ? (
              <Alert
                type="error"
                title="策略可选空间读取失败"
                description={workspaces.error.message}
              />
            ) : null}
            <Button
              onClick={() => {
                void permissionChoices.refetch();
                void workspaces.refetch();
              }}
              disabled={!canReadRules}
            >
              重新查询策略范围选项
            </Button>
            <Select
              key={`workspaces:${workspaces.isError}`}
              mode="multiple"
              aria-label="策略数据空间"
              value={workspaces.isError ? [] : definition.workspace_ids}
              disabled={locked || workspaces.isError}
              options={allowedWorkspaces.map((item) => ({ value: item.id, label: item.name }))}
              onChange={(value: string[]) => setDefinition({ ...definition, workspace_ids: value })}
            />
            <Select
              key={`permission-policies:${canReadRules}:${permissionChoices.isError}`}
              mode="multiple"
              aria-label="策略权限规则固定版本"
              value={
                !canReadRules || permissionChoices.isError
                  ? []
                  : definition.permission_policies.map(refKey)
              }
              disabled={locked || !canReadRules || permissionChoices.isError}
              options={(permissionChoices.isError ? [] : (permissionChoices.data ?? [])).map(
                (item) => ({ value: refKey(item.reference), label: item.label }),
              )}
              onChange={(value: string[]) =>
                setDefinition({
                  ...definition,
                  permission_policies: value
                    .map(
                      (key) =>
                        permissionChoices.data?.find((item) => refKey(item.reference) === key)
                          ?.reference,
                    )
                    .filter((item): item is NonNullable<typeof item> => Boolean(item)),
                })
              }
            />
          </>
        ) : (
          <>
            <Input.TextArea
              aria-label="策略职责指令"
              placeholder="填写合成验收职责和工作边界"
              rows={8}
              maxLength={16000}
              value={definition.instructions}
              disabled={locked}
              onChange={(event) =>
                setDefinition({ ...definition, instructions: event.target.value })
              }
            />
            <Input.TextArea
              aria-label="策略输入变量"
              placeholder="输入变量，每行一个英文标识"
              value={variables}
              disabled={locked}
              onChange={(event) => setVariables(event.target.value)}
            />
          </>
        )}
        <Input.TextArea
          aria-label="策略版本修改说明"
          placeholder="本次修改说明"
          maxLength={512}
          value={reason}
          disabled={locked}
          onChange={(event) => setReason(event.target.value)}
        />
        <Button
          type="primary"
          disabled={save.isSuccess || (!attempt.current && dataUnready)}
          loading={save.isPending}
          onClick={() => save.mutate()}
        >
          {attempt.current && !save.isSuccess ? "重试保存同一策略版本" : "保存策略固定版本"}
        </Button>
        {save.isError ? (
          <Alert
            type="error"
            title="策略版本尚未确认保存"
            description={`${save.error.message}。提交后保留原参数供同次重试；调整配置需关闭编辑并重新读取。`}
          />
        ) : null}
        {save.isSuccess ? (
          <Alert
            type="success"
            title={`策略版本 ${save.data.snapshot.version} 已保存`}
            description="这是配置保存回执，不代表获得权限、模型可用或评测通过。"
          />
        ) : null}
      </Space>
    </Card>
  );
}

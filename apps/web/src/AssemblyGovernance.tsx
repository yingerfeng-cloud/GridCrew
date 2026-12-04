import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, List, Typography } from "antd";

import {
  loadAssemblyPolicyPreview,
  referenceKey,
  type AssemblyContent,
  type AssemblyPolicyPreview,
  type AssetReference,
  type Employee,
} from "./assemblyApi";

const labels: Record<string, string> = {
  model_policy: "模型与费用策略",
  autonomy_policy: "自治策略",
  memory_policy: "记忆策略",
  data_scope_policy: "数据范围策略",
  prompt: "职责指令",
  permission_policy: "权限规则",
};
const levels = {
  L0: "L0 · 查询",
  L1: "L1 · 生成草稿",
  L2: "L2 · 受控低风险可逆执行",
  L3: "L3 · 审批后外部写入",
};
const conditionLabels: Record<string, string> = {
  tenant: "租户",
  organization: "组织",
  workspace: "空间",
  actor_type: "身份类型",
  resource_owner: "资源责任人",
  resource_status: "资源状态",
};
const currency = new Intl.NumberFormat("zh-CN", {
  style: "currency",
  currency: "CNY",
  maximumFractionDigits: 6,
});

export function policySummary(value: AssemblyPolicyPreview): [string, string][] {
  if (value.kind === "permission_policy") {
    const rule = value.definition;
    const conditions = Object.entries(rule.conditions).map(([key, condition]) => {
      const text =
        condition === "actor"
          ? "当前操作者"
          : condition === "assignment"
            ? "授权关系指定范围"
            : JSON.stringify(condition);
      return `${conditionLabels[key] ?? key}：${text}`;
    });
    return [
      ["规则效果", rule.effect === "allow" ? "允许匹配动作" : "拒绝匹配动作"],
      ["匹配动作", rule.actions.join("、")],
      ["匹配条件", conditions.length ? conditions.join("；") : "没有附加条件"],
    ];
  }
  const policy = value.definition;
  switch (policy.kind) {
    case "model_policy":
      return [
        ["主 / 备用配置目标", `${policy.primary_target} / ${policy.fallback_target}`],
        ["计价参考版本", `${policy.primary_price_version} / ${policy.fallback_price_version}`],
        [
          "策略上限（人民币）",
          policy.budgets
            ? `总额 ${currency.format(policy.budgets.total / policy.budgets.scale)}；每日 ${currency.format(policy.budgets.daily / policy.budgets.scale)}；每轮 ${currency.format(policy.budgets.round / policy.budgets.scale)}；每任务 ${currency.format(policy.budgets.task / policy.budgets.scale)}`
            : "未提供预算上限",
        ],
        ["外发数据", "仅合成非敏感验收文本"],
        ["单次输入 / 输出 Token 上限", `${policy.max_input_tokens} / ${policy.max_output_tokens}`],
        ["每案例 Token / 模型调用上限", `${policy.max_case_tokens} / ${policy.max_model_calls}`],
        ["请求时限 / 最多修复", `${policy.request_timeout_seconds} 秒 / ${policy.max_repairs} 次`],
      ];
    case "autonomy_policy":
      return [
        ["最高自治等级", levels[policy.maximum_level]],
        ["高风险动作", "必须审批"],
        [
          "步骤 / 模型调用 / 工具操作上限",
          `${policy.max_steps} / ${policy.max_model_calls} / ${policy.max_tool_operations}`,
        ],
        ["自动执行时限", `${policy.max_automatic_seconds} 秒`],
      ];
    case "memory_policy":
      return [
        ["记忆范围", policy.scope_mode === "task" ? "仅当前任务" : "当前任务及明确关联的会话"],
        ["跨任务长期写入", "关闭"],
        ["读取检查", "每次按当前权限检查"],
        ["任务结束", "任务上下文失效"],
      ];
    case "data_scope_policy":
      return [
        ["数据类别", "合成非敏感资料"],
        ["策略列出的业务空间", `${policy.workspace_ids?.length ?? 0} 个`],
        ["空间资格", "引用策略不会激活或授予空间资格"],
        ["关联权限规则", `${policy.permission_policies.length} 个固定版本`],
      ];
    case "prompt":
      return [
        ["职责指令", policy.instructions],
        ["输入变量", policy.input_variables?.join("、") || "无"],
      ];
  }
}

function PolicyCard({
  reference,
  employee,
  principal,
  actions,
}: {
  reference: AssetReference;
  employee: Employee;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const action =
    reference.kind === "permission_policy"
      ? "policy:read"
      : reference.kind === "prompt"
        ? "prompt_template:read"
        : `${reference.kind}:read`;
  const canRead = actions.includes(action);
  const value = useQuery({
    queryKey: [
      "assembly-policy-preview",
      employee.tenant_id,
      employee.organization_id,
      principal.principal_id,
      referenceKey(reference),
      reference.scope,
    ],
    queryFn: () => loadAssemblyPolicyPreview(reference, employee),
    enabled: canRead,
  });
  return (
    <Card
      size="small"
      title={`${labels[reference.kind] ?? "策略"} · 固定版本 ${reference.version}`}
      loading={canRead && value.isLoading}
    >
      {!canRead ? (
        <Alert type="info" title="当前身份缺少此策略的读取权限" />
      ) : value.isError ? (
        <Alert
          type="error"
          title="策略版本读取失败"
          description={value.error.message}
          action={<Button onClick={() => void value.refetch()}>重新查询</Button>}
        />
      ) : value.data ? (
        <>
          <Typography.Paragraph strong>{value.data.name}</Typography.Paragraph>
          <Button onClick={() => void value.refetch()}>重新查询策略</Button>
          <Descriptions column={1} size="small">
            {policySummary(value.data).map(([label, content]) => (
              <Descriptions.Item key={label} label={label}>
                {content}
              </Descriptions.Item>
            ))}
          </Descriptions>
        </>
      ) : null}
    </Card>
  );
}

export function AssemblyGovernance({
  content,
  employee,
  principal,
  actions,
}: {
  content: AssemblyContent;
  employee: Employee;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const refs = [
    content.model_policy,
    content.autonomy_policy,
    content.memory_policy,
    content.data_scope_policy,
    content.prompt,
    ...(content.permission_policies ?? []),
  ].filter((ref): ref is AssetReference => Boolean(ref));
  return (
    <section aria-label="所选运行治理规则">
      <Typography.Title level={4}>核对所选运行治理规则</Typography.Title>
      <Alert
        type="info"
        title="引用策略不会自动授予员工权限"
        description="实际操作由服务端权限、空间成员资格、风险和审批共同控制。以下为所选版本的配置，运行用量与评测尚未产生。L4 仅辅助决策，不自动执行。"
      />
      <List
        locale={{ emptyText: "选择策略后，可核对对应的固定版本规则" }}
        dataSource={refs}
        renderItem={(ref) => (
          <List.Item key={referenceKey(ref)}>
            <PolicyCard
              reference={ref}
              employee={employee}
              principal={principal}
              actions={actions}
            />
          </List.Item>
        )}
      />
    </section>
  );
}

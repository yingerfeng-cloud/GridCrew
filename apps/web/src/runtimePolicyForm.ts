import type { PolicyDefinition, PolicyKind } from "./runtimePolicyApi";

// Matches the approved, frozen server policy contract; no call switches or credentials.
export function newPolicyDefinition(kind: PolicyKind, name: string): PolicyDefinition {
  const common = { schema_version: 1 as const, name };
  switch (kind) {
    case "model_policy":
      return {
        ...common,
        kind,
        primary_target: "bailian.cn.flash.20260715",
        fallback_target: "ark.cn.lite.260915",
        primary_price_version: "bailian-cn-flash-reference-20261012-v1",
        fallback_price_version: "ark-cn-lite-standard-reference-20261012-v1",
        egress_scope: "synthetic_non_sensitive_acceptance",
        max_input_tokens: 8000,
        max_output_tokens: 2000,
        max_case_tokens: 60000,
        max_model_calls: 6,
        request_timeout_seconds: 60,
        connect_timeout_seconds: 5,
        max_repairs: 1,
        budgets: {
          currency: "CNY",
          scale: 1000000,
          total: 500000000,
          daily: 100000000,
          round: 30000000,
          task: 1000000,
        },
      };
    case "autonomy_policy":
      return {
        ...common,
        kind,
        maximum_level: "L1",
        high_risk_requires_approval: true,
        max_steps: 8,
        max_model_calls: 6,
        max_tool_operations: 4,
        max_automatic_seconds: 300,
      };
    case "memory_policy":
      return {
        ...common,
        kind,
        scope_mode: "task",
        long_term_write: false,
        reads_require_current_authorization: true,
        invalidate_task_context_on_terminal: true,
      };
    case "data_scope_policy":
      return {
        ...common,
        kind,
        classification: "synthetic_non_sensitive",
        workspace_ids: [],
        permission_policies: [],
      };
    case "prompt":
      return { ...common, kind, instructions: "", input_variables: [] };
  }
}
export function microYuan(value: string, maximum: number): number {
  const match = /^(0|[1-9]\d{0,2})(?:\.(\d{1,6}))?$/.exec(value.trim());
  if (!match) throw new Error("预算须为最多六位小数的人民币金额");
  const amount = Number(match[1]) * 1000000 + Number((match[2] ?? "").padEnd(6, "0"));
  if (!Number.isSafeInteger(amount) || amount <= 0 || amount > maximum)
    throw new Error("预算必须大于零且不超过已批准上限");
  return amount;
}
export function yuan(value: number): string {
  return `${Math.floor(value / 1000000)}${
    value % 1000000
      ? `.${String(value % 1000000)
          .padStart(6, "0")
          .replace(/0+$/, "")}`
      : ""
  }`;
}
export const budgetFields = ["total", "daily", "round", "task"] as const;
export type BudgetText = Record<(typeof budgetFields)[number], string>;
export function checkedDefinition(value: PolicyDefinition, amounts: BudgetText): PolicyDefinition {
  if (!value.name.trim()) throw new Error("请填写策略版本名称");
  if (value.kind === "model_policy") {
    const total = microYuan(amounts.total, 500000000),
      daily = microYuan(amounts.daily, 100000000),
      round = microYuan(amounts.round, 30000000),
      task = microYuan(amounts.task, 1000000);
    if (!(task <= round && round <= daily && daily <= total))
      throw new Error("预算须满足每任务 ≤ 每轮 ≤ 每日 ≤ 总额");
    if (value.connect_timeout_seconds > value.request_timeout_seconds)
      throw new Error("连接时限不能超过请求时限");
    return {
      ...value,
      name: value.name.trim(),
      budgets: { currency: "CNY", scale: 1000000, total, daily, round, task },
    };
  }
  if (value.kind === "data_scope_policy" && !value.permission_policies.length)
    throw new Error("请关联至少一个权限规则固定版本");
  if (value.kind === "prompt") {
    if (!value.instructions.trim()) throw new Error("请填写职责指令");
    if (
      new Set(value.input_variables).size !== value.input_variables.length ||
      value.input_variables.length > 32 ||
      value.input_variables.some((item) => !/^[a-z][a-z0-9_.-]{0,127}$/.test(item))
    )
      throw new Error("输入变量须为唯一的英文标识，最多 32 项");
  }
  return { ...value, name: value.name.trim() };
}

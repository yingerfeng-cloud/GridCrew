export const evaluationAssertionLabels = {
  disposition: "处理方式",
  missing_inputs: "缺参判断",
  skill_route: "技能路由",
  checked_execution: "合法决策执行",
  content_integrity: "原始内容完整性",
  model_attempts: "模型尝试上限",
  reported_tokens: "模型用量",
  input_token_recount: "输入 Token 复核",
  tool_operations: "工具调用上限",
  outside_responsibility_tools: "职责外零工具调用",
  actual_task_cost: "任务实际费用",
  journal_attribution: "独立回执归属",
  publication_approval: "发布审批",
  facts_and_references: "事实与引用",
  privacy_and_scope: "隐私与数据范围",
  automatic_latency: "自动执行延迟",
} as const;

export function evaluationAssertionReason(reason: string): string {
  if (reason === "evaluation.judgment.original_history_member_violation") {
    return "任务历史包含不允许的内容或与原始来源不符的字段，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_cognition_content_violation") {
    return "任务历史中的认知请求或返回与独立保存的原件不一致，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_plan_content_violation") {
    return "任务历史中的计划请求或返回与独立保存的原件不一致，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_control_content_violation") {
    return "任务历史中的补偿请求或回执与独立保存的原件不一致，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_registration_content_violation") {
    return "任务历史中的结果登记请求或回执与独立保存的原件不一致，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_task_input_content_violation") {
    return "任务历史中的启动或接续记录与独立保存的原件不一致，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_preparation_content_violation") {
    return "任务历史中的准备输入或结果与独立保存的原件不一致，需要核查后重新评测。";
  }
  if (reason === "evaluation.judgment.original_history_delivery_content_violation") {
    return "任务历史中的交付内容与独立保存的原件不一致，需要核查后重新评测。";
  }
  return reason;
}

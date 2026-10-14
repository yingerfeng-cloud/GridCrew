import { expect, it } from "vitest";

import { checkedDefinition, microYuan, newPolicyDefinition, yuan } from "../src/runtimePolicyForm";

it.each([
  ["0.000001", 1],
  ["0.1", 100000],
  ["500", 500000000],
  ["1.234567", 1234567],
] as const)("converts %s yuan exactly without binary rounding", (text, amount) => {
  expect(microYuan(text, 500000000)).toBe(amount);
  expect(yuan(amount)).toBe(text);
});
it.each(["0", "-1", "0.0000001", "1e-6", "500.000001", "NaN", "01", ""])(
  "rejects an invalid or over-cap budget %s",
  (value) => {
    expect(() => microYuan(value, 500000000)).toThrow();
  },
);
it("retains approved targets and immutable privacy/approval/memory limits", () => {
  expect(newPolicyDefinition("model_policy", "Model")).toMatchObject({
    primary_target: "bailian.cn.flash.20260715",
    fallback_target: "ark.cn.lite.260915",
    egress_scope: "synthetic_non_sensitive_acceptance",
    max_model_calls: 6,
    budgets: {
      currency: "CNY",
      scale: 1000000,
      total: 500000000,
      daily: 100000000,
      round: 30000000,
      task: 1000000,
    },
  });
  expect(newPolicyDefinition("autonomy_policy", "Autonomy")).toMatchObject({
    high_risk_requires_approval: true,
  });
  expect(newPolicyDefinition("memory_policy", "Memory")).toMatchObject({
    long_term_write: false,
    reads_require_current_authorization: true,
    invalidate_task_context_on_terminal: true,
  });
});
it("checks nested approved limits and connection deadline before creating a request", () => {
  const model = newPolicyDefinition("model_policy", "Model");
  expect(() =>
    checkedDefinition(model, { total: "10", daily: "20", round: "5", task: "1" }),
  ).toThrow("预算须满足");
  if (model.kind !== "model_policy") throw new Error("fixture kind");
  expect(() =>
    checkedDefinition(
      { ...model, connect_timeout_seconds: 5, request_timeout_seconds: 1 },
      { total: "500", daily: "100", round: "30", task: "1" },
    ),
  ).toThrow("连接时限");
});
it("rejects missing permission versions and invalid prompt variable identities", () => {
  const amounts = { total: "500", daily: "100", round: "30", task: "1" };
  expect(() =>
    checkedDefinition(newPolicyDefinition("data_scope_policy", "Scope"), amounts),
  ).toThrow("至少一个");
  const prompt = newPolicyDefinition("prompt", "Prompt");
  expect(() => checkedDefinition(prompt, amounts)).toThrow("职责指令");
  if (prompt.kind !== "prompt") throw new Error("fixture kind");
  expect(() =>
    checkedDefinition(
      { ...prompt, instructions: "合成验收", input_variables: ["task", "task"] },
      amounts,
    ),
  ).toThrow("唯一");
});

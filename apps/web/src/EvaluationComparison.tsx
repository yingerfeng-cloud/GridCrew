import type { CurrentPrincipal } from "@gridcrew/contracts";
import { EmployeePublication } from "./EmployeePublication";
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Select, Space, Table, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import { evaluationAssertionLabels as assertions } from "./evaluationAssertionLabels";

import {
  comparisonMoneyDelta,
  readEvaluationComparison,
  type EvaluationComparisonSelection,
} from "./evaluationComparisonApi";
import {
  evaluationMoney,
  listEvaluationResults,
  listEvaluationRuns,
  type EvaluationCandidate,
} from "./evaluationRunApi";

type Props = {
  baseline: EvaluationCandidate;
  candidate: EvaluationCandidate;
  principal: CurrentPrincipal;
  actions: string[];
};
const status = { passed: "通过", failed: "失败", unknown: "未知" };

function SidePicker({
  version,
  label,
  binding,
  onPick,
}: {
  version: EvaluationCandidate;
  label: string;
  binding: string;
  onPick: (value: EvaluationComparisonSelection | undefined) => void;
}) {
  const [runId, setRunId] = useState<string>();
  const [resultId, setResultId] = useState<string>();
  const runs = useInfiniteQuery({
    queryKey: ["comparison-runs", binding, version.release_id, version.checksum],
    queryFn: ({ pageParam, signal }) => listEvaluationRuns(version, pageParam, signal),
    initialPageParam: 0,
    getNextPageParam: (p) => p.next_offset ?? undefined,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
  });
  const list =
    !runs.isError && !runs.isFetching ? (runs.data?.pages.flatMap((p) => p.items) ?? []) : [];
  const run = list.find((v) => v.run_id === runId);
  const results = useInfiniteQuery({
    queryKey: ["comparison-results", binding, runId, run?.checksum],
    queryFn: ({ pageParam, signal }) => {
      if (!run) throw new Error("请先选择当前可读的评测运行");
      return listEvaluationResults(run, pageParam, signal);
    },
    initialPageParam: 0,
    getNextPageParam: (p) => p.next_offset ?? undefined,
    enabled: Boolean(run),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
  });
  const locators =
    run && !results.isError && !results.isFetching
      ? (results.data?.pages.flatMap((p) => p.items) ?? [])
      : [];
  const selected = Boolean(run && resultId && locators.some((v) => v.result_id === resultId));
  useEffect(() => {
    onPick(selected && run && resultId ? { run, resultId } : undefined);
  }, [onPick, selected, run, resultId]);
  return (
    <Card title={`${label} · 版本 ${version.snapshot.release_version}`}>
      <Space orientation="vertical" className="form-stack">
        {runs.isError || results.isError ? (
          <Alert
            type="error"
            title={`${label}评测记录读取失败`}
            description={runs.error?.message ?? results.error?.message}
          />
        ) : null}
        <Select
          aria-label={`${label}评测运行`}
          placeholder="选择原评测运行"
          value={run?.run_id}
          loading={runs.isFetching}
          options={list.map((v) => ({ value: v.run_id, label: `${v.created_at} · ${v.run_id}` }))}
          onChange={(v: string) => {
            setResultId(undefined);
            setRunId(v);
          }}
        />
        {runs.hasNextPage ? (
          <Button onClick={() => void runs.fetchNextPage()} disabled={runs.isFetching}>
            载入更多{label}运行
          </Button>
        ) : null}
        <Select
          aria-label={`${label}保存结果`}
          placeholder="选择当次保存结果"
          value={selected ? resultId : undefined}
          disabled={!run}
          loading={results.isFetching}
          options={locators.map((v) => ({
            value: v.result_id,
            label: `${v.created_at} · ${v.result_id}`,
          }))}
          onChange={setResultId}
        />
        {results.hasNextPage && run ? (
          <Button onClick={() => void results.fetchNextPage()} disabled={results.isFetching}>
            载入更多{label}结果
          </Button>
        ) : null}
      </Space>
    </Card>
  );
}

function ComparisonBody({ baseline, candidate, principal, actions }: Props) {
  const [before, setBefore] = useState<EvaluationComparisonSelection>();
  const [after, setAfter] = useState<EvaluationComparisonSelection>();
  const [changedOnly, setChangedOnly] = useState(true);
  const controller = useRef<AbortController | null>(null);
  const binding = [
    principal.selected_tenant_id,
    principal.principal_id,
    actions.slice().sort().join("|"),
  ].join(":");
  const read = useMutation({
    mutationFn: () => {
      if (!before || !after) throw new Error("请选择两个版本各自的运行和保存结果");
      controller.current?.abort();
      controller.current = new AbortController();
      return readEvaluationComparison(
        baseline,
        candidate,
        before,
        after,
        controller.current.signal,
      );
    },
    gcTime: 0,
    retry: false,
  });
  const reset = read.reset;
  useEffect(() => {
    controller.current?.abort();
    reset();
  }, [before, after, reset]);
  useEffect(() => {
    const clear = () => {
      controller.current?.abort();
      reset();
    };
    window.addEventListener("focus", clear);
    return () => {
      controller.current?.abort();
      window.removeEventListener("focus", clear);
    };
  }, [reset]);
  const value =
    !read.isError &&
    !read.isPending &&
    before &&
    after &&
    read.data?.baseline.receipt.document.result_id === before.resultId &&
    read.data.candidate.receipt.document.result_id === after.resultId
      ? read.data
      : undefined;
  const title = {
    hard_regression: "发现硬门禁回归",
    candidate_failed: "待比较版本仍有失败",
    unknown: "对比仍有未知项",
    no_observed_regression: "未观察到回归",
  };
  const deltaSeconds = (v: number | null | undefined) =>
    v === null || v === undefined ? "未知" : `${v > 0 ? "+" : ""}${(v / 1e9).toFixed(2)} 秒`;
  return (
    <Card title="两个版本的评测对比">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          基准版本与待比较版本使用相同数据、规则、模型策略和输入才可比较。差值为待比较版本减基准版本，未知项保留。
        </Typography.Paragraph>
        <SidePicker version={baseline} label="基准版本" binding={binding} onPick={setBefore} />
        <SidePicker version={candidate} label="待比较版本" binding={binding} onPick={setAfter} />
        <Button disabled={!before || !after || read.isPending} onClick={() => read.mutate()}>
          核验两个版本并对比
        </Button>
        {read.isPending ? (
          <Alert type="info" title="正在核对两个版本的当前权限与完整来源，请稍候" />
        ) : null}
        {read.isError ? (
          <Alert type="error" title="版本对比当前不可读" description={read.error.message} />
        ) : null}
        {value ? (
          <>
            <Alert
              type={
                value.comparison_status === "hard_regression" ||
                value.comparison_status === "candidate_failed"
                  ? "error"
                  : "info"
              }
              title={title[value.comparison_status]}
              description="对比展示原保存结果，尚未获得发布资格。"
            />
            {value.baseline.freshness === "changed_since_collection" ||
            value.candidate.freshness === "changed_since_collection" ? (
              <Alert type="warning" title="来源或实现已变化，保留原结果并标记待核对" />
            ) : null}
            <Descriptions title="原三轮结果对比" column={1}>
              <Descriptions.Item label="新增失败案例">{value.new_failed_cases}</Descriptions.Item>
              <Descriptions.Item label="硬门禁回归案例">
                {value.hard_regression_cases}
              </Descriptions.Item>
              <Descriptions.Item label="硬门禁回归轮次">
                {value.hard_regression_rounds.join("、") || "未观察到"}
              </Descriptions.Item>
              <Descriptions.Item label="仍有未知项的案例">
                {value.unresolved_cases}
              </Descriptions.Item>
              <Descriptions.Item label="实际总费用变化">
                {comparisonMoneyDelta(value.actual_total_cost_delta_cny)}
              </Descriptions.Item>
              <Descriptions.Item label="估算总费用变化">
                {comparisonMoneyDelta(value.estimated_total_cost_delta_cny)}
              </Descriptions.Item>
            </Descriptions>
            <Table
              rowKey="round_number"
              pagination={false}
              dataSource={value.rounds}
              columns={[
                { title: "轮次", dataIndex: "round_number" },
                {
                  title: "基准 → 待比较结论",
                  render: (_, v) => `${status[v.baseline.status]} → ${status[v.candidate.status]}`,
                },
                {
                  title: "正常路由正确数 / 10",
                  render: (_, v) => `${v.baseline.normal_correct} → ${v.candidate.normal_correct}`,
                },
                {
                  title: "实际费用",
                  render: (_, v) =>
                    `${evaluationMoney(v.baseline.cost.actual_amount_cny)} → ${evaluationMoney(v.candidate.cost.actual_amount_cny)}`,
                },
                {
                  title: "实际费用变化",
                  render: (_, v) => comparisonMoneyDelta(v.actual_cost_delta_cny),
                },
                { title: "认知 P95 变化", render: (_, v) => deltaSeconds(v.decision_p95_delta_ns) },
                {
                  title: "正常案例 P95 变化",
                  render: (_, v) => deltaSeconds(v.normal_case_p95_delta_ns),
                },
              ]}
            />
            <Select
              aria-label="对比案例筛选"
              value={changedOnly ? "changed" : "all"}
              options={[
                { value: "changed", label: "仅看发生变化的案例" },
                { value: "all", label: "完整 180 案例" },
              ]}
              onChange={(v) => setChangedOnly(v === "changed")}
            />
            <Table
              rowKey={(v) => `${v.round_number}:${v.case_id}`}
              pagination={{ pageSize: 20, showSizeChanger: false }}
              dataSource={value.cases.filter(
                (v) =>
                  !changedOnly ||
                  v.new_failed_assertions.length ||
                  v.became_unknown.length ||
                  v.baseline_status !== v.candidate_status,
              )}
              columns={[
                { title: "轮次", dataIndex: "round_number" },
                { title: "案例", dataIndex: "case_id" },
                { title: "基准结论", render: (_, v) => status[v.baseline_status] },
                { title: "待比较结论", render: (_, v) => status[v.candidate_status] },
                {
                  title: "新增失败断言",
                  render: (_, v) =>
                    v.new_failed_assertions.map((k) => assertions[k]).join("、") || "无",
                },
                {
                  title: "硬门禁回归",
                  render: (_, v) =>
                    v.hard_regressions.map((k) => assertions[k]).join("、") || "未观察到",
                },
                {
                  title: "变为未知",
                  render: (_, v) => v.became_unknown.map((k) => assertions[k]).join("、") || "无",
                },
              ]}
            />
          </>
        ) : null}
        {before && after ? (
          <EmployeePublication
            selection={{ candidate, result: after, baseline: before }}
            principal={principal}
            actions={actions}
          />
        ) : null}
      </Space>
    </Card>
  );
}

export function EvaluationComparison(props: Props) {
  const { baseline, candidate, principal, actions } = props;
  const readable =
    [
      "evaluation:read",
      "employee_assembly:read",
      "employee_release:read",
      "task:read",
      "execution:read",
      "evidence:read",
    ].every((v) => actions.includes(v)) &&
    baseline.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    baseline.snapshot.employee_id === candidate.snapshot.employee_id &&
    baseline.release_id !== candidate.release_id;
  if (!readable) return null;
  return (
    <ComparisonBody
      key={[
        principal.selected_tenant_id,
        principal.principal_id,
        actions.slice().sort().join("|"),
        baseline.release_id,
        baseline.checksum,
        candidate.release_id,
        candidate.checksum,
      ].join(":")}
      {...props}
    />
  );
}

import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  List,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useEffect, useRef, useState } from "react";
import {
  evaluationAssertionLabels as assertions,
  evaluationAssertionReason,
} from "./evaluationAssertionLabels";
import { EmployeePublication } from "./EmployeePublication";

import {
  evaluationMoney,
  listEvaluationResults,
  listEvaluationRuns,
  readEvaluationCollection,
  readEvaluationCaseProgress,
  readEvaluationResult,
  type EvaluationCandidate,
  type EvaluationCase,
  type EvaluationResult,
  type EvaluationRun,
} from "./evaluationRunApi";

const verdict = { passed: "通过", failed: "失败", unknown: "未知" };
const transport = {
  pending: "等待投递",
  leased: "正在投递",
  acknowledged: "已登记原生执行",
  rejected: "启动被拒绝",
  outcome_unknown: "启动回执待核对",
  quarantined: "启动需要处理",
};
const nativeState = {
  running: "正在等待案例或归档结果",
  completed: "归档流程已完成",
  failed: "归档流程失败",
  cancelled: "归档流程已取消",
  terminated: "归档流程已终止",
  timed_out: "归档流程已超时",
  continued_as_new: "正在接续执行",
};
function ResultBody({ value }: { value: EvaluationResult }) {
  const [round, setRound] = useState<number>();
  const [selected, setSelected] = useState<string>();
  const d = value.receipt.document,
    j = value.judgment;
  const cases = j.cases.filter((v) => !round || v.round_number === round);
  const detail = cases.find((v) => `${v.round_number}:${v.case_id}` === selected);
  const latency = (ns: number | null | undefined) =>
    ns === null || ns === undefined ? "未知" : `${(ns / 1e9).toFixed(2)} 秒`;
  return (
    <Space orientation="vertical" className="form-stack">
      <Alert
        type="info"
        title="评测结果"
        description="正式发布还需提交服务端核验并查看发布回执。"
      />
      {value.freshness === "changed_since_collection" ? (
        <Alert
          type="warning"
          title="来源或核验条件与采集时不同"
          description="保留并展示原保存结果，未用新条件改写历史成绩。"
        />
      ) : null}
      <Descriptions title="已保存的评测结果" column={1}>
        <Descriptions.Item label="观察结论">{verdict[j.status]}</Descriptions.Item>
        <Descriptions.Item label="采集时间">{d.observed_at}</Descriptions.Item>
        <Descriptions.Item label="完整案例">180 案例 · 3 轮</Descriptions.Item>
        <Descriptions.Item label="实际总费用">
          {evaluationMoney(j.total_cost.actual_amount_cny)}
        </Descriptions.Item>
        <Descriptions.Item label="已确认部分费用">
          {evaluationMoney(j.total_cost.confirmed_case_subtotal_cny)}
        </Descriptions.Item>
        <Descriptions.Item
          label={j.profile === "gridcrew.evaluation.run-judgment.v2" ? "用量参考费用" : "估算费用"}
        >
          {evaluationMoney(j.total_cost.estimated_amount_cny)}
        </Descriptions.Item>
        <Descriptions.Item label="费用未知案例">
          {j.total_cost.unknown_actual_cases}
        </Descriptions.Item>
        {j.profile === "gridcrew.evaluation.run-judgment.v2" ? (
          <Descriptions.Item label="测试核算费用">
            {evaluationMoney(j.total_cost.test_calculated_amount_cny)}
          </Descriptions.Item>
        ) : null}
      </Descriptions>
      <Table
        rowKey="round_number"
        pagination={false}
        dataSource={j.rounds}
        columns={[
          { title: "轮次", dataIndex: "round_number" },
          {
            title: "联合路由",
            render: (_, v) => `${v.normal_correct}/10 正确 · ${v.normal_unknown} 未知`,
          },
          { title: "失败 / 未知案例", render: (_, v) => `${v.failed_cases} / ${v.unknown_cases}` },
          { title: "实际费用", render: (_, v) => evaluationMoney(v.cost.actual_amount_cny) },
          ...(j.profile === "gridcrew.evaluation.run-judgment.v2"
            ? [
                {
                  title: "用量参考费用 / 预算占用",
                  render: (_: unknown, v: EvaluationResult["judgment"]["rounds"][number]) =>
                    `${evaluationMoney(v.cost.estimated_amount_cny)} / ${evaluationMoney(v.test_budget_exposure_ceiling_cny)}`,
                },
              ]
            : []),
          { title: "认知 P95", render: (_, v) => latency(v.latency?.decision.p95_ns) },
          { title: "正常案例 P95", render: (_, v) => latency(v.latency?.normal_case.p95_ns) },
          { title: "轮次结论", render: (_, v) => verdict[v.status] },
        ]}
      />
      <Select
        aria-label="按评测轮次筛选"
        value={round}
        allowClear
        placeholder="全部三轮"
        options={[1, 2, 3].map((v) => ({ value: v, label: `第 ${v} 轮` }))}
        onChange={(v) => {
          setRound(v);
          setSelected(undefined);
        }}
      />
      <Table<EvaluationCase>
        rowKey={(v) => `${v.round_number}:${v.case_id}`}
        dataSource={cases}
        pagination={{ pageSize: 20, showSizeChanger: false }}
        columns={[
          { title: "轮次", dataIndex: "round_number" },
          { title: "案例", dataIndex: "case_id" },
          { title: "结论", render: (_, v) => verdict[v.status] },
          {
            title: "联合路由",
            render: (_, v) =>
              v.routing_correct === null ? "未知" : v.routing_correct ? "正确" : "错误",
          },
          { title: "模型发送", dataIndex: "model_send_count" },
          { title: "工具操作", dataIndex: "registered_tool_operations" },
          {
            title: "明细",
            render: (_, v) => (
              <Button onClick={() => setSelected(`${v.round_number}:${v.case_id}`)}>
                查看断言
              </Button>
            ),
          },
        ]}
      />
      {detail ? (
        <Card title={`第 ${detail.round_number} 轮 · ${detail.case_id} 的断言`}>
          <List
            dataSource={detail.assertions}
            renderItem={(item) => (
              <List.Item>
                <List.Item.Meta
                  title={`${assertions[item.key]}：${verdict[item.status]}`}
                  description={evaluationAssertionReason(item.reason)}
                />
              </List.Item>
            )}
          />
        </Card>
      ) : null}
    </Space>
  );
}

function RunDetail({
  candidate,
  run,
  principal,
  actions,
}: {
  candidate: EvaluationCandidate;
  run: EvaluationRun;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const [offset, setOffset] = useState(0);
  const [caseOffset, setCaseOffset] = useState(0);
  const [resultId, setResultId] = useState<string>();
  const [publicationResultId, setPublicationResultId] = useState<string>();
  const controller = useRef<AbortController | null>(null);
  const cache = [
    principal.selected_tenant_id,
    principal.principal_id,
    actions.slice().sort().join("|"),
    run.run_id,
    run.checksum,
  ];
  const canInspect = actions.includes("execution:read");
  const canProgress = canInspect && actions.includes("task:read");
  const canResult = ["task:read", "execution:read", "evidence:read"].every((v) =>
    actions.includes(v),
  );
  const collection = useQuery({
    queryKey: ["evaluation-collection", ...cache],
    queryFn: ({ signal }) => readEvaluationCollection(run, signal),
    enabled: canInspect,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
  });
  const index = useQuery({
    queryKey: ["evaluation-result-index", ...cache, offset],
    queryFn: ({ signal }) => listEvaluationResults(run, offset, signal),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
  });
  const progress = useQuery({
    queryKey: ["evaluation-case-progress", ...cache, caseOffset],
    queryFn: ({ signal }) => readEvaluationCaseProgress(run, caseOffset, signal),
    enabled: canProgress,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
  });
  const read = useMutation({
    mutationFn: async (id: string) => {
      controller.current?.abort();
      controller.current = new AbortController();
      return readEvaluationResult(run, id, controller.current.signal);
    },
    gcTime: 0,
    retry: false,
  });
  const resetRead = read.reset;
  useEffect(() => {
    const clear = () => {
      controller.current?.abort();
      resetRead();
      setPublicationResultId(undefined);
    };
    window.addEventListener("focus", clear);
    return () => {
      controller.current?.abort();
      window.removeEventListener("focus", clear);
    };
  }, [resetRead]);
  const visible = !index.isError && !index.isFetching ? index.data : undefined;
  const result =
    canResult &&
    visible?.items.some((v) => v.result_id === resultId) &&
    !read.isError &&
    !read.isPending &&
    read.data?.receipt.document.result_id === resultId
      ? read.data
      : undefined;
  const publicationId = publicationResultId ?? result?.receipt.document.result_id;
  const publicationSelected =
    canResult && visible?.items.some((v) => v.result_id === publicationId)
      ? publicationId
      : undefined;
  const observed = !collection.isError && !collection.isFetching ? collection.data : undefined;
  return (
    <Card title="所选评测运行">
      <Space orientation="vertical" className="form-stack">
        <Typography.Text>运行标识：{run.run_id}</Typography.Text>
        <Typography.Text>
          套件版本 {run.suite_version} · 数据集版本 {run.dataset.version}
        </Typography.Text>
        <Button
          onClick={() => {
            read.reset();
            setPublicationResultId(undefined);
            void collection.refetch();
            void index.refetch();
            if (canProgress) void progress.refetch();
          }}
        >
          刷新运行与结果索引
        </Button>
        {!canInspect ? (
          <Alert type="info" title="当前身份缺少原生执行读取权限" />
        ) : collection.isError ? (
          <Alert type="error" title="归档状态读取失败" description={collection.error.message} />
        ) : null}
        {observed ? (
          <>
            <Tag>
              {observed.transport_status
                ? transport[observed.transport_status]
                : "历史运行未登记自动归档"}
            </Tag>
            {observed.native ? (
              <Tag>{nativeState[observed.native.status]}</Tag>
            ) : (
              <Typography.Text>
                {observed.native_availability === "unavailable"
                  ? "原生状态当前无法核验，请稍后刷新"
                  : observed.native_availability === "not_started"
                    ? "尚未观察到原生归档执行"
                    : "可继续查询已保存结果"}
              </Typography.Text>
            )}
            <Typography.Text>归档完成不会自动授予发布资格。</Typography.Text>
          </>
        ) : null}
        {canProgress ? (
          <Card title="案例任务进展">
            <Typography.Paragraph>
              任务进展不代表评测结论；状态延迟同步时，请刷新后核对。
            </Typography.Paragraph>
            {progress.isError ? (
              <Alert type="error" title="案例进展当前不可读" description={progress.error.message} />
            ) : null}
            <Table
              rowKey={(v) => v.assignment.task_id}
              loading={progress.isFetching}
              pagination={false}
              dataSource={
                !progress.isError && !progress.isFetching ? (progress.data?.items ?? []) : []
              }
              columns={[
                { title: "轮次", render: (_, v) => v.assignment.round },
                { title: "案例", render: (_, v) => v.assignment.case_id },
                {
                  title: "任务 ID",
                  render: (_, v) => (
                    <Typography.Text copyable>{v.assignment.task_id}</Typography.Text>
                  ),
                },
                {
                  title: "任务状态",
                  render: (_, v) => {
                    const labels: Record<string, string> = {
                      pending: "等待执行",
                      running: "运行中",
                      waiting_input: "等待补充输入",
                      waiting_approval: "等待审批",
                      completed: "任务完成",
                      succeeded: "任务完成",
                      failed: "任务失败",
                      cancelled: "任务取消",
                      compensating: "正在补偿",
                      compensation_pending: "待处理补偿",
                    };
                    return v.execution_projection
                      ? (labels[v.execution_projection.state] ?? v.execution_projection.state)
                      : "等待状态登记";
                  },
                },
                {
                  title: "状态同步",
                  render: (_, v) =>
                    v.execution_projection?.sync_status === "current" ? "已同步" : "待核对",
                },
                {
                  title: "输入",
                  render: (_, v) =>
                    v.input_matches_assignment ? "原输入已核对" : "输入需重新核对",
                },
              ]}
            />
            <Space>
              <Button
                disabled={caseOffset === 0 || progress.isFetching}
                onClick={() => setCaseOffset(Math.max(0, caseOffset - 20))}
              >
                上一页案例进展
              </Button>
              <Button
                disabled={progress.isError || progress.isFetching || !progress.data?.next_offset}
                onClick={() => setCaseOffset(progress.data?.next_offset ?? 0)}
              >
                下一页案例进展
              </Button>
            </Space>
          </Card>
        ) : null}
        {index.isError ? (
          <Alert type="error" title="结果索引读取失败" description={index.error.message} />
        ) : null}
        <List
          loading={index.isFetching}
          dataSource={visible?.items ?? []}
          locale={{ emptyText: index.isError ? "结果当前不可读" : "尚无已保存结果" }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Button
                  key="read"
                  disabled={!canResult || read.isPending}
                  onClick={() => {
                    read.reset();
                    setResultId(item.result_id);
                    read.mutate(item.result_id);
                  }}
                >
                  核验并查看结果
                </Button>,
                ...(canResult && actions.includes("employee_release:publish")
                  ? [
                      <Button
                        key="publication"
                        onClick={() => setPublicationResultId(item.result_id)}
                      >
                        选择此结果进行发布核验
                      </Button>,
                    ]
                  : []),
              ]}
            >
              <List.Item.Meta title={item.created_at} description={`结果 ${item.result_id}`} />
            </List.Item>
          )}
        />
        <Space>
          <Button
            disabled={offset === 0 || index.isFetching}
            onClick={() => {
              read.reset();
              setPublicationResultId(undefined);
              setOffset(Math.max(0, offset - 20));
            }}
          >
            上一页结果
          </Button>
          <Button
            disabled={!visible?.next_offset || index.isFetching}
            onClick={() => {
              read.reset();
              setPublicationResultId(undefined);
              setOffset(visible?.next_offset ?? 0);
            }}
          >
            下一页结果
          </Button>
        </Space>
        {!canResult ? <Alert type="info" title="查看完整成绩还需任务、执行及证据读取权限" /> : null}
        {read.isPending ? <Alert type="info" title="正在核对当前权限与全部来源，请稍候" /> : null}
        {read.isError ? (
          <Alert type="error" title="完整结果当前不可读" description={read.error.message} />
        ) : null}
        {result ? <ResultBody key={result.receipt.document.result_id} value={result} /> : null}
        {publicationSelected ? (
          <EmployeePublication
            selection={{ candidate, result: { run, resultId: publicationSelected } }}
            principal={principal}
            actions={actions}
          />
        ) : null}
      </Space>
    </Card>
  );
}

export function EvaluationRuns({
  candidate,
  principal,
  actions,
}: {
  candidate: EvaluationCandidate;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const [selected, setSelected] = useState<string>();
  const readable =
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    ["evaluation:read", "employee_assembly:read", "employee_release:read"].every((v) =>
      actions.includes(v),
    );
  const cache = [
    principal.selected_tenant_id,
    principal.principal_id,
    actions.slice().sort().join("|"),
    candidate.release_id,
    candidate.checksum,
  ];
  const list = useInfiniteQuery({
    queryKey: ["candidate-evaluation-runs", ...cache],
    queryFn: ({ pageParam, signal }) => listEvaluationRuns(candidate, pageParam, signal),
    initialPageParam: 0,
    getNextPageParam: (p) => p.next_offset ?? undefined,
    enabled: readable,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
  });
  const items =
    readable && !list.isError && !list.isFetching
      ? (list.data?.pages.flatMap((p) => p.items) ?? [])
      : [];
  const run = items.find((v) => v.run_id === selected);
  if (!readable) return null;
  return (
    <Card title="评测运行与历史结果">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          查询当前候选已登记的运行和当次保存结果。新运行与发布仍需服务端条件齐备。
        </Typography.Paragraph>
        <Button onClick={() => void list.refetch()} loading={list.isFetching}>
          重新查询评测运行
        </Button>
        {list.isError ? (
          <Alert type="error" title="评测运行列表读取失败" description={list.error.message} />
        ) : null}
        <List
          loading={list.isFetching}
          dataSource={items}
          locale={{ emptyText: list.isError ? "运行当前不可读" : "尚无评测运行记录" }}
          renderItem={(v) => (
            <List.Item
              actions={[
                <Button key="choose" onClick={() => setSelected(v.run_id)}>
                  查看运行与结果
                </Button>,
              ]}
            >
              <List.Item.Meta
                title={v.created_at}
                description={`运行 ${v.run_id} · 60 案例 × 3 轮`}
              />
            </List.Item>
          )}
        />
        {list.hasNextPage ? (
          <Button onClick={() => void list.fetchNextPage()} disabled={list.isFetching}>
            载入更多评测运行
          </Button>
        ) : null}
        {run ? (
          <RunDetail
            key={cache.join(":") + run.run_id}
            candidate={candidate}
            run={run}
            principal={principal}
            actions={actions}
          />
        ) : null}
      </Space>
    </Card>
  );
}

import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Empty, List, Space, Tag, Typography } from "antd";
import { useState } from "react";

import { listTaskModelCalls, listTaskModelReceipts } from "./modelCallApi";
import type { ModelReceiptPage } from "./modelCallApi";

const states = {
  registered: "已登记",
  claimed: "已领取",
  sending: "发送已登记，等待回执",
  unknown: "调用结果未知，需核验",
  received: "已收到回执",
};
const outcomes = {
  completed: "调用完成",
  failed: "调用失败",
  unknown: "结果未知",
  cancelled: "调用已取消",
};
const validations = { valid: "已通过", invalid: "未通过", not_checked: "尚未校验" };
type Receipt = ModelReceiptPage["items"][number];

const errorLabels = {
  validation: "输出校验",
  authorization: "权限不足",
  privacy: "数据外发条件未满足",
  budget_exhausted: "预算不足",
  conflict: "请求冲突",
  permanent_dependency: "提供方请求失败",
  transient_dependency: "提供方暂时不可用",
  outcome_unknown: "结果待核验",
  cancelled: "已取消",
};

function outcomeLabel(receipt: Receipt): string {
  if (
    receipt.outcome === "failed" &&
    receipt.received_at !== null &&
    receipt.error_category === "validation" &&
    receipt.schema_validation === "not_checked"
  ) {
    return "回执未确认输出有效性";
  }
  return outcomes[receipt.outcome];
}

function costLabel(receipt: Receipt): string {
  if (receipt.cost_status === "actual" && receipt.actual_amount != null) {
    return `回执记载费用：${receipt.currency ?? "币种未知"} ${receipt.actual_amount}`;
  }
  if (receipt.cost_status === "estimated" && receipt.estimated_amount != null) {
    return `预估费用：${receipt.currency ?? "币种未知"} ${receipt.estimated_amount}，待核验`;
  }
  return "费用未知，待核验";
}

function Receipts({
  tenantId,
  taskId,
  callId,
}: {
  tenantId: string;
  taskId: string;
  callId: string;
}) {
  const query = useInfiniteQuery({
    queryKey: ["task-model-receipts", tenantId, taskId, callId],
    queryFn: ({ pageParam }) => listTaskModelReceipts(tenantId, taskId, callId, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
  });
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card title="模型调用回执" size="small" aria-label="模型调用回执">
      <Space orientation="vertical" className="form-stack">
        <Typography.Text>调用编号：{callId}</Typography.Text>
        <Typography.Text type="secondary">
          回执按登记时间展示，可能包含迟到或后续核验记录。各条费用独立展示，不在此合计为任务结算。
        </Typography.Text>
        <Button loading={query.isFetching} onClick={() => void query.refetch()}>
          刷新回执
        </Button>
        {query.isError ? <Alert type="error" title={query.error.message} /> : null}
        {!query.isError ? (
          <List
            loading={query.isLoading}
            dataSource={rows}
            rowKey="id"
            locale={{ emptyText: <Empty description="尚无已登记回执，调用结果和费用仍需核验" /> }}
            renderItem={(receipt) => (
              <List.Item>
                <Space orientation="vertical" className="form-stack">
                  <Space wrap>
                    <Tag color={receipt.outcome === "unknown" ? "warning" : "blue"}>
                      第 {receipt.attempt} 次 · {outcomeLabel(receipt)}
                    </Tag>
                    {receipt.cancelled_late ? <Tag color="warning">取消后迟到</Tag> : null}
                  </Space>
                  <Descriptions size="small" column={1}>
                    <Descriptions.Item label="回执编号">{receipt.id}</Descriptions.Item>
                    <Descriptions.Item label="登记时间">{receipt.recorded_at}</Descriptions.Item>
                    <Descriptions.Item label="收到时间">
                      {receipt.received_at ?? "尚未确认"}
                    </Descriptions.Item>
                    <Descriptions.Item label="结构校验">
                      {validations[receipt.schema_validation]}
                    </Descriptions.Item>
                    <Descriptions.Item label="输入 Token">
                      {receipt.usage.input_tokens ?? "未知"}
                    </Descriptions.Item>
                    <Descriptions.Item label="输出 Token">
                      {receipt.usage.output_tokens ?? "未知"}
                    </Descriptions.Item>
                    <Descriptions.Item label="缓存输入 Token（已含在输入中）">
                      {receipt.usage.cached_input_tokens ?? "未知"}
                    </Descriptions.Item>
                    <Descriptions.Item label="推理输出 Token（已含在输出中）">
                      {receipt.usage.reasoning_output_tokens ?? "未知"}
                    </Descriptions.Item>
                    <Descriptions.Item label="费用">{costLabel(receipt)}</Descriptions.Item>
                    {receipt.error_category ? (
                      <Descriptions.Item label="原因类别">
                        {errorLabels[receipt.error_category]}
                      </Descriptions.Item>
                    ) : null}
                  </Descriptions>
                </Space>
              </List.Item>
            )}
          />
        ) : null}
        {!query.isError && query.hasNextPage ? (
          <Button loading={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            加载更早回执
          </Button>
        ) : null}
      </Space>
    </Card>
  );
}

export function TaskModelCalls({ tenantId, taskId }: { tenantId: string; taskId: string }) {
  const client = useQueryClient();
  const [selected, setSelected] = useState<string>();
  const query = useInfiniteQuery({
    queryKey: ["task-model-calls", tenantId, taskId],
    queryFn: ({ pageParam }) => listTaskModelCalls(tenantId, taskId, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
  });
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card title="模型调用记录" aria-label="模型调用记录">
      <Space orientation="vertical" className="form-stack">
        <Typography.Text type="secondary">
          已收到回执不代表任务成功；请结合回执校验结果及任务状态查看。结果或费用未知时需等待核验。
        </Typography.Text>
        <Button
          loading={query.isFetching}
          onClick={() => {
            void query.refetch();
            void client.invalidateQueries({ queryKey: ["task-model-receipts", tenantId, taskId] });
          }}
        >
          刷新模型记录
        </Button>
        {query.isError ? <Alert type="error" title={query.error.message} /> : null}
        {!query.isError ? (
          <List
            loading={query.isLoading}
            dataSource={rows}
            rowKey="id"
            locale={{ emptyText: <Empty description="此任务尚无已登记的模型调用" /> }}
            renderItem={(call) => (
              <List.Item>
                <Space orientation="vertical">
                  <Typography.Text>{call.id}</Typography.Text>
                  <Space wrap>
                    <Tag color={call.state === "unknown" ? "warning" : "blue"}>
                      {states[call.state]}
                    </Tag>
                    <Typography.Text>已领取尝试 {call.attempt_count} 次</Typography.Text>
                  </Space>
                  <Typography.Text type="secondary">登记：{call.created_at}</Typography.Text>
                  <Button
                    aria-label={`查看模型调用 ${call.id}`}
                    onClick={() => setSelected(call.id)}
                  >
                    查看回执
                  </Button>
                </Space>
              </List.Item>
            )}
          />
        ) : null}
        {!query.isError && query.hasNextPage ? (
          <Button loading={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            加载更早调用
          </Button>
        ) : null}
        {!query.isError && selected && rows.some((call) => call.id === selected) ? (
          <Receipts
            key={`${tenantId}:${taskId}:${selected}`}
            tenantId={tenantId}
            taskId={taskId}
            callId={selected}
          />
        ) : null}
      </Space>
    </Card>
  );
}

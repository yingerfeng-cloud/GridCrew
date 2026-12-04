import type { TaskAgentApprovalReview } from "@gridcrew/contracts";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, List, Space, Typography } from "antd";
import { useEffect, useState } from "react";

import { getAgentApprovalSubject } from "./api";

type Props = {
  tenantId: string;
  principalId: string;
  approvalId: string;
  taskId: string;
  round: number;
  subjectDigest: string;
  onReview: (key: string, digest: string | undefined) => void;
};

export function approvalReviewKey(props: Omit<Props, "onReview">): string {
  return [
    props.tenantId,
    props.principalId,
    props.approvalId,
    props.round,
    props.subjectDigest,
  ].join(":");
}

function checkedReview(value: TaskAgentApprovalReview, props: Props) {
  if (
    value?.approval_id !== props.approvalId ||
    value.task_id !== props.taskId ||
    value.round !== props.round ||
    value.subject_digest !== props.subjectDigest ||
    value.subject?.scope?.tenant_id !== props.tenantId ||
    !Array.isArray(value.parameters) ||
    !Array.isArray(value.capabilities) ||
    !Array.isArray(value.sources)
  )
    throw new Error("审批方案已变化，请刷新后查看");
  for (const parameter of value.parameters) JSON.parse(parameter.parameters_json);
  return value;
}

const riskLabels = { low: "低风险", medium: "中风险", high: "高风险", critical: "关键风险" };
const effectLabels = { read: "读取", draft: "生成草稿", write: "写入" };

export function AgentApprovalSubject(props: Props) {
  const [opened, setOpened] = useState(false);
  const key = approvalReviewKey(props);
  const review = useQuery({
    queryKey: ["approval-subject", key],
    queryFn: async () =>
      checkedReview(await getAgentApprovalSubject(props.approvalId, props.round), props),
    enabled: opened,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchInterval: 10_000,
    refetchOnWindowFocus: "always",
  });
  const visible =
    review.isSuccess && !review.isError && !review.isFetching ? review.data : undefined;
  const digest =
    visible?.input_status === "current" &&
    visible.current_task_risk_level === visible.subject.task_risk_level &&
    visible.capabilities.every((item) => item.status === "active")
      ? visible.subject_digest
      : undefined;
  const onReview = props.onReview;
  useEffect(() => {
    onReview(key, digest);
    return () => onReview(key, undefined);
  }, [key, digest, onReview]);

  return (
    <Space orientation="vertical" className="form-stack">
      <Button
        onClick={() => {
          setOpened(true);
          if (opened) void review.refetch();
        }}
        loading={review.isFetching}
      >
        查看已登记方案
      </Button>
      {review.isError ? (
        <Alert type="error" title="审批资料当前不可读，请检查权限或刷新重试" />
      ) : null}
      {visible ? (
        <>
          {!digest ? (
            <Alert type="warning" title="输入、风险或能力状态已变化，请刷新任务后审批" />
          ) : null}
          <Descriptions size="small" column={1}>
            <Descriptions.Item label="方案风险">
              {riskLabels[visible.subject.risk_level]}
            </Descriptions.Item>
            <Descriptions.Item label="登记时间">{visible.prepared_at}</Descriptions.Item>
            <Descriptions.Item label="输入修订">
              第 {visible.subject.input_revision} 版
            </Descriptions.Item>
          </Descriptions>
          {visible.subject.steps.map((step) => {
            const label = visible.capabilities.find((item) => item.step_key === step.step_key);
            const parameter = visible.parameters.find((item) => item.step_key === step.step_key);
            return (
              <Card
                key={step.step_key}
                size="small"
                title={`${label?.name ?? step.step_key} · v${step.capability.version}`}
              >
                <Typography.Text>
                  {effectLabels[step.effect]} · {riskLabels[step.risk_level]}
                </Typography.Text>
                <pre
                  aria-label={`已登记参数 ${step.step_key}`}
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {parameter
                    ? JSON.stringify(JSON.parse(parameter.parameters_json), null, 2)
                    : "参数不可读"}
                </pre>
              </Card>
            );
          })}
          <List
            header="引用资料"
            dataSource={visible.sources}
            renderItem={(source) => (
              <List.Item>
                <Typography.Text>
                  {source.title} · 第 {source.reference.artifact_version} 版 · {source.size_bytes}{" "}
                  字节
                </Typography.Text>
              </List.Item>
            )}
          />
          <Typography.Text type="secondary">
            此处展示已登记方案。提交决定后，以命令回执和任务状态为准。
          </Typography.Text>
        </>
      ) : null}
    </Space>
  );
}

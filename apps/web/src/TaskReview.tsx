import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useCallback, useState } from "react";
import { AgentApprovalSubject, approvalReviewKey } from "./AgentApprovalSubject";

import {
  getCommandReceipt,
  listApprovals,
  listInputRequests,
  listTasks,
  submitApprovalDecision,
  submitInputRevision,
} from "./api";

const { Text, Title } = Typography;
type Decision = "approved" | "rejected" | "changes_requested" | "conditionally_approved";
type InputSubmission = {
  taskId: string;
  round: number;
  commandId: string;
  reviewContext: string;
  reason: string;
};
type ApprovalSubmission = {
  taskId: string;
  approvalId: string;
  round: number;
  commandId: string;
  decision: Decision;
  reason: string;
  maxOutputBytes?: number;
  expectedSubjectDigest?: string;
};

export function TaskReview({ principal }: { principal: CurrentPrincipal }) {
  const queryClient = useQueryClient();
  const tenantId = principal.selected_tenant_id;
  const [taskId, setTaskId] = useState<string>();
  const [reviewContext, setReviewContext] = useState("");
  const [inputReason, setInputReason] = useState("");
  const [decision, setDecision] = useState<Decision>("approved");
  const [decisionReason, setDecisionReason] = useState("");
  const [maxOutputBytes, setMaxOutputBytes] = useState<number>();
  const [reviewed, setReviewed] = useState<Record<string, string | undefined>>({});
  const onReview = useCallback((key: string, digest: string | undefined) => {
    setReviewed((current) => (current[key] === digest ? current : { ...current, [key]: digest }));
  }, []);
  const [receiptTarget, setReceiptTarget] = useState<{ taskId: string; commandId: string }>();

  const tasks = useQuery({
    queryKey: ["tasks", tenantId],
    queryFn: listTasks,
    enabled: !!tenantId,
  });
  const approvals = useQuery({
    queryKey: ["approvals", tenantId],
    queryFn: listApprovals,
    enabled: !!tenantId,
    refetchInterval: 10_000,
  });
  const inputs = useQuery({
    queryKey: ["input-requests", tenantId, taskId],
    queryFn: () => listInputRequests(taskId ?? ""),
    enabled: !!tenantId && !!taskId,
    refetchInterval: 10_000,
  });
  const receipt = useQuery({
    queryKey: ["command-receipt", tenantId, receiptTarget],
    queryFn: () => getCommandReceipt(receiptTarget?.taskId ?? "", receiptTarget?.commandId ?? ""),
    enabled: !!receiptTarget,
    refetchInterval: (query) =>
      ["completed", "rejected"].includes(query.state.data?.phase ?? "") ? false : 2_000,
  });
  const provide = useMutation({
    mutationFn: ({
      taskId: targetTaskId,
      round,
      commandId,
      reviewContext,
      reason,
    }: InputSubmission) => {
      if (!targetTaskId || !reviewContext || !reason) {
        throw new Error("请选择任务并填写补充说明和原因");
      }
      setReceiptTarget({ taskId: targetTaskId, commandId });
      return submitInputRevision(
        targetTaskId,
        round,
        reviewContext,
        reason,
        principal.csrf_token,
        commandId,
      );
    },
    onSuccess: async (value, variables) => {
      setReceiptTarget({ taskId: value.task_id, commandId: value.command_id });
      await queryClient.invalidateQueries({ queryKey: ["command-receipt", tenantId] });
      await queryClient.invalidateQueries({
        queryKey: ["input-requests", tenantId, variables.taskId],
      });
    },
  });
  const decide = useMutation({
    mutationFn: ({
      taskId: targetTaskId,
      approvalId,
      round,
      commandId,
      decision,
      reason,
      maxOutputBytes,
      expectedSubjectDigest,
    }: ApprovalSubmission) => {
      if (!reason) throw new Error("请填写审批原因");
      if (decision === "conditionally_approved" && !maxOutputBytes) {
        throw new Error("条件批准须填写最大输出字节数");
      }
      setReceiptTarget({ taskId: targetTaskId, commandId });
      return submitApprovalDecision(
        approvalId,
        round,
        decision,
        reason,
        principal.csrf_token,
        commandId,
        decision === "conditionally_approved" ? { max_output_bytes: maxOutputBytes } : undefined,
        expectedSubjectDigest,
      );
    },
    onSuccess: async (value) => {
      setReceiptTarget({ taskId: value.task_id, commandId: value.command_id });
      await queryClient.invalidateQueries({ queryKey: ["command-receipt", tenantId] });
      await queryClient.invalidateQueries({ queryKey: ["approvals", tenantId] });
    },
  });

  if (!tenantId) return null;
  const pendingInput = inputs.data?.items.find(
    (item) => item.close_reason === null && item.assignee_principal_id === principal.principal_id,
  );
  const pendingHandoff = pendingInput?.schema.profile === "gridcrew.task.agent.handoff-input.v1";
  const visibleApprovals = approvals.isError ? [] : (approvals.data?.items ?? []);
  const pendingApprovals = visibleApprovals.flatMap((approval) =>
    approval.rounds
      .filter(
        (round) =>
          round.status_view === "pending" &&
          round.decision === null &&
          round.approver_principal_id === principal.principal_id,
      )
      .map((round) => ({ approval, round })),
  );
  const decidedApprovals = visibleApprovals.flatMap((approval) =>
    approval.rounds
      .filter((round) => round.decision !== null)
      .map((round) => ({ approval, round })),
  );

  return (
    <section className="platform-section platform-section--wide" aria-label="任务补参与审批">
      <div className="section-heading">
        <div>
          <Text className="eyebrow">TEMPORAL HUMAN TASKS</Text>
          <Title level={2}>任务补参与审批</Title>
        </div>
        <Button
          onClick={() =>
            void Promise.all([
              queryClient.invalidateQueries({ queryKey: ["tasks", tenantId] }),
              queryClient.invalidateQueries({ queryKey: ["approvals", tenantId] }),
              queryClient.invalidateQueries({ queryKey: ["input-requests", tenantId] }),
            ])
          }
        >
          刷新
        </Button>
      </div>
      <div className="object-grid">
        <Card title="补充任务输入" loading={tasks.isLoading || inputs.isLoading}>
          {tasks.isError ? <Alert type="error" title={tasks.error.message} /> : null}
          <Space orientation="vertical" className="form-stack">
            <Select
              aria-label="选择任务"
              value={taskId}
              placeholder="选择可见任务"
              options={(tasks.data?.items ?? []).map((task) => ({
                value: task.id,
                label: `${task.business_key} · ${task.goal}`,
              }))}
              onChange={setTaskId}
            />
            {inputs.isError ? <Alert type="error" title={inputs.error.message} /> : null}
            {pendingInput ? (
              <>
                <Text>
                  第 {pendingInput.round} 轮 · 截止 {pendingInput.deadline_at}
                </Text>
                {pendingHandoff ? (
                  <Alert
                    type="info"
                    title="数字员工请求人工接管"
                    description="补充上下文后将重新规划；新计划需要审批时，须重新获得批准。"
                  />
                ) : null}
                <Input.TextArea
                  aria-label={pendingHandoff ? "接管意见" : "补充说明"}
                  value={reviewContext}
                  maxLength={512}
                  onChange={(event) => setReviewContext(event.target.value)}
                />
                <Input
                  aria-label="补充原因"
                  value={inputReason}
                  maxLength={512}
                  onChange={(event) => setInputReason(event.target.value)}
                />
                <Button
                  loading={provide.isPending}
                  disabled={provide.isError || !reviewContext.trim() || !inputReason.trim()}
                  onClick={() =>
                    provide.mutate({
                      taskId: taskId ?? "",
                      round: pendingInput.round,
                      commandId: crypto.randomUUID(),
                      reviewContext: reviewContext.trim(),
                      reason: inputReason.trim(),
                    })
                  }
                >
                  {pendingHandoff ? "提交接管意见" : "提交补参命令"}
                </Button>
                {provide.isError && provide.variables ? (
                  <Button onClick={() => provide.mutate(provide.variables)}>
                    用原命令 ID 重试补参
                  </Button>
                ) : null}
              </>
            ) : taskId ? (
              <Text type="secondary">此任务当前没有分配给您的待补参轮次。</Text>
            ) : null}
            {provide.isError ? <Alert type="error" title={provide.error.message} /> : null}
          </Space>
        </Card>
        <Card title={`我的待审批 · ${pendingApprovals.length}`} loading={approvals.isLoading}>
          {approvals.isError ? <Alert type="error" title={approvals.error.message} /> : null}
          <List
            dataSource={pendingApprovals}
            locale={{ emptyText: "暂无待审批轮次" }}
            renderItem={({ approval, round }) => (
              <List.Item>
                <Space orientation="vertical" className="form-stack">
                  <Text>
                    任务 {approval.task_id} · 第 {round.round} 轮
                  </Text>
                  <Text type="secondary">截止 {round.deadline_at}</Text>
                  <Text code>对象摘要 {round.subject_digest}</Text>
                  {approval.approval_type === "agent_plan" ? (
                    <AgentApprovalSubject
                      tenantId={tenantId}
                      principalId={principal.principal_id}
                      approvalId={approval.id}
                      taskId={approval.task_id}
                      round={round.round}
                      subjectDigest={round.subject_digest}
                      onReview={onReview}
                    />
                  ) : null}
                  <Select
                    aria-label="审批决定"
                    value={decision}
                    onChange={setDecision}
                    options={[
                      { value: "approved", label: "批准" },
                      { value: "rejected", label: "驳回" },
                      { value: "changes_requested", label: "退回补充" },
                      { value: "conditionally_approved", label: "条件批准" },
                    ]}
                  />
                  {decision === "conditionally_approved" ? (
                    <Input
                      aria-label="最大输出字节数"
                      type="number"
                      min={1}
                      max={10485760}
                      value={maxOutputBytes}
                      onChange={(event) => setMaxOutputBytes(Number(event.target.value))}
                    />
                  ) : null}
                  <Input
                    aria-label="审批原因"
                    value={decisionReason}
                    maxLength={512}
                    onChange={(event) => setDecisionReason(event.target.value)}
                  />
                  <Button
                    loading={decide.isPending}
                    disabled={
                      decide.isError ||
                      (approval.approval_type === "agent_plan" &&
                        !reviewed[
                          approvalReviewKey({
                            tenantId,
                            principalId: principal.principal_id,
                            approvalId: approval.id,
                            taskId: approval.task_id,
                            round: round.round,
                            subjectDigest: round.subject_digest,
                          })
                        ]) ||
                      !decisionReason.trim() ||
                      (decision === "conditionally_approved" && !maxOutputBytes)
                    }
                    onClick={() =>
                      decide.mutate({
                        taskId: approval.task_id,
                        approvalId: approval.id,
                        round: round.round,
                        commandId: crypto.randomUUID(),
                        decision,
                        reason: decisionReason.trim(),
                        maxOutputBytes,
                        expectedSubjectDigest:
                          approval.approval_type === "agent_plan"
                            ? reviewed[
                                approvalReviewKey({
                                  tenantId,
                                  principalId: principal.principal_id,
                                  approvalId: approval.id,
                                  taskId: approval.task_id,
                                  round: round.round,
                                  subjectDigest: round.subject_digest,
                                })
                              ]
                            : undefined,
                      })
                    }
                  >
                    提交审批命令
                  </Button>
                  {decide.isError &&
                  decide.variables?.approvalId === approval.id &&
                  decide.variables.round === round.round ? (
                    <Button
                      disabled={
                        approval.approval_type === "agent_plan" &&
                        reviewed[
                          approvalReviewKey({
                            tenantId,
                            principalId: principal.principal_id,
                            approvalId: approval.id,
                            taskId: approval.task_id,
                            round: round.round,
                            subjectDigest: round.subject_digest,
                          })
                        ] !== decide.variables.expectedSubjectDigest
                      }
                      onClick={() => decide.mutate(decide.variables)}
                    >
                      用原命令 ID 重试审批
                    </Button>
                  ) : null}
                </Space>
              </List.Item>
            )}
          />
          {decide.isError ? <Alert type="error" title={decide.error.message} /> : null}
        </Card>
      </div>
      <Card title="审批历史" loading={approvals.isLoading}>
        <List
          dataSource={decidedApprovals}
          locale={{ emptyText: "暂无已完成的审批轮次" }}
          renderItem={({ approval, round }) => (
            <List.Item>
              <Text>
                任务 {approval.task_id} · 第 {round.round} 轮
              </Text>
              <Tag>{round.decision}</Tag>
            </List.Item>
          )}
        />
      </Card>
      {receiptTarget ? (
        <Card title="最近命令回执">
          {receipt.isError ? <Alert type="error" title={receipt.error.message} /> : null}
          <Descriptions size="small" column={1}>
            <Descriptions.Item label="命令 ID">{receiptTarget.commandId}</Descriptions.Item>
            <Descriptions.Item label="状态">
              <Tag>{receipt.data?.phase ?? "读取中"}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="结果">
              {receipt.data?.result_code ?? "等待执行"}
            </Descriptions.Item>
          </Descriptions>
          <Text type="secondary">命令被接收不代表业务已完成；请以最终回执和任务状态为准。</Text>
        </Card>
      ) : null}
    </section>
  );
}

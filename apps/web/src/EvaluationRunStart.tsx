import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Space, Typography } from "antd";
import type { RefObject } from "react";

import {
  evaluationStartAttempt,
  EvaluationStartError,
  submitEvaluationStart,
  type CheckedAssignment,
  type EvaluationStartAttempt,
} from "./evaluationStartApi";

type S = components["schemas"];
export function EvaluationRunStart({
  principal,
  candidate,
  plan,
  checked,
  actions,
  original,
  onLockChange,
}: {
  principal: CurrentPrincipal;
  candidate: S["AssemblyCandidateView"];
  plan: S["CandidateEvaluationPlanView"] | undefined;
  checked: CheckedAssignment | undefined;
  actions: string[];
  original: RefObject<EvaluationStartAttempt | null>;
  onLockChange: (locked: boolean) => void;
}) {
  const client = useQueryClient();
  const permitted =
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    [
      "evaluation:run",
      "task:create",
      "evaluation:read",
      "employee_assembly:read",
      "employee_release:read",
    ].every((a) => actions.includes(a));
  const start = useMutation({
    retry: false,
    mutationFn: async () => {
      if (!permitted) throw new EvaluationStartError("当前身份缺少评测启动或读取权限", false);
      if (!original.current) {
        if (!checked || !plan) throw new EvaluationStartError("请先核对配置和独立人工指派", false);
        original.current = evaluationStartAttempt(principal, candidate, plan, checked);
      }
      if (
        original.current.candidate.release_id !== candidate.release_id ||
        original.current.candidate.checksum !== candidate.checksum
      )
        throw new EvaluationStartError("候选已变化，请查询原评测请求", true);
      onLockChange(true);
      return submitEvaluationStart(original.current, principal);
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["candidate-evaluation-runs"] });
    },
  });
  if (!permitted || (!plan && !original.current)) return null;
  const unknown = start.error instanceof EvaluationStartError && start.error.outcomeUnknown;
  return (
    <Space orientation="vertical" className="form-stack">
      <Typography.Paragraph>
        将为当前候选创建 60 案例 × 3 轮评测任务，并使用已配置模型；费用计入现有额度。
        服务端会核对运行条件，实际成绩在运行归档后读取。
      </Typography.Paragraph>
      {!checked && !original.current ? (
        <Alert type="info" title="请先检查人工指派，再开始评测" />
      ) : null}
      <Button
        type="primary"
        loading={start.isPending}
        disabled={Boolean(start.data) || ((!checked || !plan) && !original.current)}
        onClick={() => start.mutate()}
      >
        {original.current && start.isError ? "重试原评测请求" : "开始三轮评测"}
      </Button>
      {start.isError ? (
        <>
          <Alert
            type={unknown ? "warning" : "error"}
            title={unknown ? "评测创建结果尚未确认" : "评测请求被拒绝"}
            description={`${start.error.message}${unknown ? "。请保留原请求重试，或查询原候选的运行记录。" : "。修正条件后可以重试原请求。"}`}
          />
          {!unknown ? (
            <Button
              onClick={() => {
                original.current = null;
                start.reset();
                onLockChange(false);
              }}
            >
              重新选择评测配置
            </Button>
          ) : null}
        </>
      ) : null}
      {start.data ? (
        <Alert
          type="info"
          title="评测任务已登记，尚未评分"
          description={<>运行 {start.data.run_id}，180 个任务。请在下方查询实际进展和结果。</>}
        />
      ) : null}
      {original.current ? (
        <Typography.Text type="secondary">原请求标识：{original.current.key}</Typography.Text>
      ) : null}
    </Space>
  );
}

import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Checkbox, Space, Typography } from "antd";
import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

import {
  evaluationStartAttempt,
  EvaluationStartError,
  type CheckedAssignment,
  type EvaluationStartAttempt,
} from "./evaluationStartApi";
import {
  evaluationRecoveryKey,
  EvaluationRecoveryError,
  readEvaluationRecovery,
  watchEvaluationRecovery,
  type EvaluationRecoveryRecord,
} from "./evaluationStartJournal";
import {
  archiveEvaluationStart,
  evaluationRecoveryScope,
  recoverEvaluationStart,
} from "./evaluationStartRecovery";

type S = components["schemas"];
type Props = {
  principal: CurrentPrincipal;
  candidate: S["AssemblyCandidateView"];
  plan: S["CandidateEvaluationPlanView"] | undefined;
  checked: CheckedAssignment | undefined;
  actions: string[];
  original: RefObject<EvaluationStartAttempt | null>;
  onLockChange: (locked: boolean) => void;
};
type RecoveryState = { record: EvaluationRecoveryRecord | null; error: Error | null };

export function EvaluationRunStart(props: Props) {
  const { candidate, principal, actions } = props;
  const permitted =
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    [
      "evaluation:run",
      "task:create",
      "evaluation:read",
      "employee_assembly:read",
      "employee_release:read",
    ].every((action) => actions.includes(action));
  if (!permitted) return null;
  const key = evaluationRecoveryKey(evaluationRecoveryScope(principal, candidate));
  return <EvaluationRunStartSession key={key} {...props} />;
}

function EvaluationRunStartSession({
  principal,
  candidate,
  plan,
  checked,
  original,
  onLockChange,
}: Props) {
  const client = useQueryClient();
  const scope = evaluationRecoveryScope(principal, candidate);
  const scopeKey = evaluationRecoveryKey(scope);
  const [bindApprovalDocument, setBindApprovalDocument] = useState(true);
  const [recovery, setRecovery] = useState<RecoveryState>(() => {
    try {
      let record = readEvaluationRecovery(scope);
      const memory = original.current;
      if (
        !record &&
        memory?.actor === scope.actor &&
        memory.tenant === scope.tenant &&
        memory.payload.release_id === scope.release
      )
        record = {
          profile: "gridcrew.evaluation.start-recovery.v1",
          attempt: memory,
          archived: false,
        };
      return { record, error: null };
    } catch (error) {
      return {
        record: null,
        error: error instanceof Error ? error : new Error("恢复信息读取失败"),
      };
    }
  });
  const latest = useRef(recovery.record);
  const adopt = useCallback(
    (record: EvaluationRecoveryRecord) => {
      latest.current = record;
      original.current = record.archived ? null : record.attempt;
      setRecovery({ record, error: null });
    },
    [original],
  );
  const refresh = useCallback(() => {
    try {
      const currentScope = {
        actor: principal.principal_id,
        tenant: principal.selected_tenant_id ?? "",
        release: candidate.release_id,
      };
      let record = readEvaluationRecovery(currentScope);
      // Removing browser data cannot prove that an in-memory request did not
      // commit. Legitimate reset writes an archived marker instead of deleting.
      if (!record && latest.current && !latest.current.archived) record = latest.current;
      latest.current = record;
      original.current = record && !record.archived ? record.attempt : null;
      setRecovery({ record, error: null });
    } catch (error) {
      setRecovery({
        record: latest.current,
        error: error instanceof Error ? error : new Error("恢复信息读取失败"),
      });
    }
  }, [principal.principal_id, principal.selected_tenant_id, candidate.release_id, original]);
  useEffect(() => {
    original.current =
      recovery.record && !recovery.record.archived ? recovery.record.attempt : null;
    onLockChange(Boolean(recovery.error || (recovery.record && !recovery.record.archived)));
  }, [recovery, original, onLockChange]);
  useEffect(() => {
    const currentScope = {
      actor: principal.principal_id,
      tenant: principal.selected_tenant_id ?? "",
      release: candidate.release_id,
    };
    return watchEvaluationRecovery(currentScope, refresh);
  }, [
    scopeKey,
    principal.principal_id,
    principal.selected_tenant_id,
    candidate.release_id,
    refresh,
  ]);

  const start = useMutation({
    retry: false,
    mutationFn: () =>
      recoverEvaluationStart({
        principal,
        candidate,
        fallback: original.current,
        onRecord: adopt,
        create: () => {
          if (!checked || !plan)
            throw new EvaluationStartError("请先核对配置和独立人工指派", false);
          return evaluationStartAttempt(principal, candidate, plan, checked, bindApprovalDocument);
        },
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["candidate-evaluation-runs"] });
    },
  });
  const active = recovery.record && !recovery.record.archived ? recovery.record : null;
  const reset = useMutation({
    retry: false,
    mutationFn: async () => {
      if (!active) throw new EvaluationRecoveryError("原评测请求尚未读取", true);
      await archiveEvaluationStart({
        principal,
        candidate,
        key: active.attempt.key,
        onRecord: adopt,
      });
    },
    onSuccess: () => {
      start.reset();
      setBindApprovalDocument(true);
    },
  });
  const confirmed =
    active?.receipt &&
    start.data?.run_id === active.receipt.run_id &&
    start.data.checksum === active.receipt.checksum
      ? start.data
      : undefined;
  const unknown =
    start.error instanceof EvaluationStartError || start.error instanceof EvaluationRecoveryError
      ? start.error.outcomeUnknown
      : Boolean(active?.attempt.mayHaveCommitted);
  if (!plan && !active && !recovery.error) return null;
  return (
    <Space orientation="vertical" className="form-stack">
      <Typography.Paragraph>
        将为当前候选创建 60 案例 × 3 轮评测任务，并使用已配置模型；费用计入现有额度。
        服务端会核对运行条件，实际成绩在运行归档后读取。
      </Typography.Paragraph>
      <Checkbox
        checked={active ? Boolean(active.attempt.payload.runtime_bindings) : bindApprovalDocument}
        disabled={Boolean(active || recovery.error || start.isPending || reset.isPending)}
        onChange={(event) => setBindApprovalDocument(event.target.checked)}
      >
        审批案例绑定真实文档，并补齐复核成果
      </Checkbox>
      <Typography.Text type="secondary">
        使用数据集中固定的合成文档及成果，由服务端核对来源；审批仍须人工审阅，不代表批准发布。
        未勾选时沿用原评测输入，部分案例可能因缺少资料而停止。原请求登记后保留此次选择。
      </Typography.Text>
      {active && !confirmed ? (
        <Alert
          type="info"
          title="已找到本机保存的原评测请求"
          description={
            active.receipt
              ? "服务端曾返回接收回执，请查询原运行的当前记录。"
              : "将继续核对原候选、套件和人工指派，不会自动提交。"
          }
        />
      ) : null}
      {recovery.error ? (
        <Alert
          type="error"
          title="本机评测恢复信息暂不可用"
          description={recovery.error.message}
          action={<Button onClick={refresh}>重新读取恢复信息</Button>}
        />
      ) : null}
      {!checked && !active ? <Alert type="info" title="请先检查人工指派，再开始评测" /> : null}
      <Button
        type="primary"
        loading={start.isPending}
        disabled={Boolean(
          confirmed || recovery.error || reset.isPending || ((!checked || !plan) && !active),
        )}
        onClick={() => {
          reset.reset();
          start.mutate();
        }}
      >
        {active?.receipt ? "查询已登记评测" : active ? "重试原评测请求" : "开始三轮评测"}
      </Button>
      {start.isError ? (
        <Alert
          type={unknown ? "warning" : "error"}
          title={unknown ? "评测创建结果尚未确认" : "评测请求被拒绝"}
          description={`${start.error.message}${
            unknown
              ? "。请保留原请求重试，或查询原候选的运行记录。"
              : "。修正条件后可以重试原请求。"
          }`}
        />
      ) : null}
      {active && !active.attempt.mayHaveCommitted && !active.receipt ? (
        <Button
          loading={reset.isPending}
          disabled={start.isPending || Boolean(recovery.error)}
          onClick={() => reset.mutate()}
        >
          重新选择评测配置
        </Button>
      ) : null}
      {confirmed ? (
        <>
          <Alert
            type="info"
            title="评测任务已登记，尚未评分"
            description={<>运行 {confirmed.run_id}，180 个任务。请在下方查询实际进展和结果。</>}
          />
          <Button
            loading={reset.isPending}
            disabled={start.isPending || Boolean(recovery.error)}
            onClick={() => reset.mutate()}
          >
            另建一次三轮评测
          </Button>
        </>
      ) : null}
      {reset.isError ? (
        <Alert type="warning" title="原评测请求尚不能结束核对" description={reset.error.message} />
      ) : null}
      {active ? (
        <Typography.Text type="secondary">原请求标识：{active.attempt.key}</Typography.Text>
      ) : null}
    </Space>
  );
}

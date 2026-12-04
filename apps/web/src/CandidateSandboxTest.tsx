import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  Select,
  Space,
  Typography,
} from "antd";
import { useCallback, useEffect, useRef, useState } from "react";

import { request } from "./api";
import { EvaluationApprovalAssignment } from "./EvaluationApprovalAssignment";
import { SandboxTaskReadback } from "./SandboxTaskReadback";
import { sandboxAttempt } from "./sandboxTaskApi";
import {
  archiveSandboxTask,
  readSandboxRecovery,
  recoverSandboxTask,
  retainSandboxOriginal,
  sandboxRecoveryKey,
  sandboxScope,
  watchSandboxRecovery,
  type SandboxRecovery,
} from "./sandboxTaskRecovery";

type S = components["schemas"];
type Props = {
  principal: CurrentPrincipal;
  candidate: S["AssemblyCandidateView"];
  actions: string[];
};

export function CandidateSandboxTest(props: Props) {
  const { actions, candidate, principal } = props;
  const readable =
    [
      "evaluation:read",
      "workspace:read",
      "employee_assembly:read",
      "employee_release:read",
      "task:read",
    ].every((v) => actions.includes(v)) &&
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id;
  if (!readable) return null;
  return (
    <SandboxSession
      key={`${principal.principal_id}:${principal.selected_tenant_id}:${candidate.release_id}:${candidate.checksum}`}
      {...props}
    />
  );
}

function SandboxSession({ principal, candidate, actions }: Props) {
  const scope = sandboxScope(principal, candidate);
  const scopeKey = sandboxRecoveryKey(scope);
  const [datasetId, setDatasetId] = useState<string>();
  const [version, setVersion] = useState(1);
  const [caseId, setCaseId] = useState<string>();
  const [budgetRoundKey, setBudgetRoundKey] = useState("sandbox-manual");
  const [reason, setReason] = useState("");
  const [useHuman, setUseHuman] = useState(false);
  const [checked, setChecked] = useState<S["CheckedEvaluationHumanAssignment"]>();
  const [recovery, setRecovery] = useState<{ record: SandboxRecovery | null; error: Error | null }>(
    () => {
      try {
        return { record: readSandboxRecovery(scope), error: null };
      } catch (error) {
        return {
          record: null,
          error: error instanceof Error ? error : new Error("恢复信息读取失败"),
        };
      }
    },
  );
  const latest = useRef(recovery.record);
  const adopt = useCallback((record: SandboxRecovery) => {
    latest.current = record;
    setRecovery({ record, error: null });
  }, []);
  const refresh = useCallback(() => {
    try {
      const saved = readSandboxRecovery({
        actor: principal.principal_id,
        tenant: principal.selected_tenant_id ?? "",
        release: candidate.release_id,
      });
      const record = retainSandboxOriginal(saved, latest.current);
      latest.current = record;
      setRecovery({ record, error: null });
    } catch (error) {
      setRecovery({
        record: latest.current,
        error: error instanceof Error ? error : new Error("恢复信息读取失败"),
      });
    }
  }, [principal.principal_id, principal.selected_tenant_id, candidate.release_id]);
  useEffect(
    () =>
      watchSandboxRecovery(
        {
          actor: principal.principal_id,
          tenant: principal.selected_tenant_id ?? "",
          release: candidate.release_id,
        },
        refresh,
      ),
    [scopeKey, principal.principal_id, principal.selected_tenant_id, candidate.release_id, refresh],
  );
  const active = recovery.record && !recovery.record.archived ? recovery.record : null;
  const cache = [
    principal.selected_tenant_id,
    principal.principal_id,
    candidate.release_id,
    candidate.checksum,
  ];
  const datasets = useQuery({
    queryKey: ["sandbox-datasets", ...cache],
    queryFn: () =>
      request<S["EvaluationDatasetList"]>("/api/v1/evaluation-datasets?limit=50", {
        cache: "no-store",
      }),
    retry: false,
    gcTime: 0,
  });
  // The server has already filtered readable scopes; older readable dataset workspaces are valid sources.
  const visible = !datasets.isError
    ? (datasets.data?.items.filter(
        (v) => v.tenant_id === principal.selected_tenant_id && v.status === "active",
      ) ?? [])
    : [];
  const selected = visible.find((v) => v.id === datasetId);
  const detail = useQuery({
    queryKey: ["sandbox-dataset-version", ...cache, datasetId, version],
    queryFn: () =>
      request<S["EvaluationDatasetVersionView"]>(
        `/api/v1/evaluation-datasets/${encodeURIComponent(datasetId ?? "")}/versions/${version}`,
        { cache: "no-store" },
      ),
    enabled: Boolean(selected),
    retry: false,
    gcTime: 0,
  });
  const fixed =
    selected &&
    !detail.isError &&
    detail.data &&
    detail.data.dataset.id === datasetId &&
    detail.data.snapshot.dataset_id === datasetId &&
    detail.data.snapshot.version === version &&
    detail.data.dataset.tenant_id === principal.selected_tenant_id &&
    detail.data.snapshot.tenant_id === principal.selected_tenant_id
      ? detail.data
      : undefined;
  const cases =
    fixed?.snapshot.schema_version === 2 &&
    fixed.snapshot.request_manifest?.preset_checksum === fixed.snapshot.preset_checksum
      ? fixed.snapshot.request_manifest.cases
      : [];
  const allowed = actions.includes("evaluation:run") && actions.includes("task:create");
  const start = useMutation({
    retry: false,
    mutationFn: () =>
      recoverSandboxTask({
        principal,
        candidate,
        fallback: latest.current,
        onRecord: adopt,
        create: () => {
          if (
            !allowed ||
            !fixed ||
            !caseId ||
            !cases.some((v) => v.case_id === caseId) ||
            (useHuman && !checked)
          )
            throw new Error("请选择当前可读的固定案例；如需人工审批，请先检查指派");
          return sandboxAttempt(principal, candidate, {
            candidate_checksum: candidate.checksum,
            dataset: {
              dataset_id: fixed.dataset.id,
              version: fixed.snapshot.version,
              checksum: fixed.checksum,
            },
            case_id: caseId,
            budget_round_key: budgetRoundKey.trim(),
            reason: reason.trim(),
            ...(useHuman && checked ? { human_approval: checked.human_approval } : {}),
          });
        },
      }),
  });
  const reset = useMutation({
    retry: false,
    mutationFn: async () => {
      if (!active) throw new Error("请先读取原单次测试");
      await archiveSandboxTask(principal, candidate, active.attempt.key, adopt);
    },
    onSuccess: () => {
      start.reset();
      if (active) setBudgetRoundKey(active.attempt.payload.budget_round_key);
      setReason("");
    },
  });
  const locked = Boolean(active || recovery.error || start.isPending || reset.isPending);
  const confirmed = active?.taskId && start.data?.id === active.taskId;
  return (
    <Card title="单次候选沙箱测试">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          选择已有数据集中的一个固定案例，使用当前候选的隔离身份和空间运行真实任务。服务端核对来源和权限，可查询实际执行结果与证据。
        </Typography.Paragraph>
        <Alert
          type="info"
          title="单次测试不计入发布资格"
          description="完整数据集、每候选三轮真实评测和发布门禁均保持要求。单次完成不能视为完整评测通过。"
        />
        <Typography.Text>候选隔离空间：{candidate.evaluation_workspace_id}</Typography.Text>
        {datasets.isError ? (
          <Alert type="error" title="已有数据集当前不可读" description={datasets.error.message} />
        ) : null}
        <Button
          disabled={locked}
          loading={datasets.isFetching}
          onClick={() => void datasets.refetch()}
        >
          刷新可读数据集
        </Button>
        <Select
          aria-label="单次测试数据集"
          placeholder="选择已有的真实来源数据集"
          value={datasetId}
          disabled={locked}
          showSearch
          optionFilterProp="label"
          options={visible.map((v) => ({ value: v.id, label: `${v.name} · ${v.business_key}` }))}
          onChange={(id) => {
            setDatasetId(id);
            setVersion(visible.find((v) => v.id === id)?.current_version ?? 1);
            setCaseId(undefined);
          }}
        />
        {datasets.data?.has_more ? (
          <Typography.Text type="secondary">当前显示最近 50 个可读数据集。</Typography.Text>
        ) : null}
        {selected ? (
          <Select
            aria-label="单次测试数据集版本"
            value={version}
            disabled={locked}
            options={Array.from({ length: Math.min(selected.current_version, 100) }, (_, i) => ({
              value: selected.current_version - i,
              label: `版本 ${selected.current_version - i}`,
            }))}
            onChange={(v) => {
              setVersion(v);
              setCaseId(undefined);
            }}
          />
        ) : null}
        {detail.isError ? (
          <Alert type="error" title="固定数据集版本读取失败" description={detail.error.message} />
        ) : null}
        {fixed ? (
          <>
            <Typography.Text copyable>固定数据集摘要：{fixed.checksum}</Typography.Text>
            {!cases.length ? (
              <Alert
                type="warning"
                title="此版本没有可选的固定案例请求"
                description="请选择包含真实案例请求清单的 v2 数据集版本；不会从来源名称猜测或生成案例。"
              />
            ) : null}
            <Select
              aria-label="单次测试案例"
              showSearch={{ optionFilterProp: "label" }}
              placeholder="选择一个固定案例"
              value={caseId}
              disabled={locked || !cases.length}
              options={cases.map((v) => ({ value: v.case_id, label: v.case_id }))}
              onChange={setCaseId}
            />
          </>
        ) : null}
        <label htmlFor={`sandbox-budget-${candidate.release_id}`}>共享测试批次</label>
        <Input
          id={`sandbox-budget-${candidate.release_id}`}
          value={active?.attempt.payload.budget_round_key ?? budgetRoundKey}
          maxLength={64}
          disabled={locked}
          onChange={(e) => setBudgetRoundKey(e.target.value)}
        />
        <Typography.Text type="secondary">
          同一候选内的同一批次共用每轮预算；重复提交沿用原请求。准备下一次测试时也保留此批次标识。
          请使用小写字母开头，最多 64 位小写字母、数字、点、下划线或短横线。
        </Typography.Text>
        <Checkbox
          checked={active ? Boolean(active.attempt.payload.human_approval) : useHuman}
          disabled={locked}
          onChange={(e) => setUseHuman(e.target.checked)}
        >
          为本次测试指派人工审批人
        </Checkbox>
        {useHuman && !active ? (
          <EvaluationApprovalAssignment
            principal={principal}
            candidate={candidate}
            actions={actions}
            disabled={locked}
            onCheckedChange={setChecked}
          />
        ) : null}
        <label htmlFor={`sandbox-reason-${candidate.release_id}`}>单次测试说明</label>
        <Input
          id={`sandbox-reason-${candidate.release_id}`}
          value={active?.attempt.payload.reason ?? reason}
          maxLength={512}
          disabled={locked}
          onChange={(e) => setReason(e.target.value)}
        />
        {active ? (
          <Descriptions size="small" column={1}>
            <Descriptions.Item label="原请求标识">{active.attempt.key}</Descriptions.Item>
            <Descriptions.Item label="原数据集">
              {active.attempt.payload.dataset.dataset_id} · 版本{" "}
              {active.attempt.payload.dataset.version}
            </Descriptions.Item>
            <Descriptions.Item label="原案例">{active.attempt.payload.case_id}</Descriptions.Item>
            <Descriptions.Item label="原数据集摘要">
              {active.attempt.payload.dataset.checksum}
            </Descriptions.Item>
            <Descriptions.Item label="原共享测试批次">
              {active.attempt.payload.budget_round_key}
            </Descriptions.Item>
            {active.attempt.payload.human_approval ? (
              <Descriptions.Item label="原人工指派">
                {active.attempt.payload.human_approval.approver_principal_id}
                {active.attempt.payload.human_approval.escalation_principal_id
                  ? ` / 升级接手人 ${active.attempt.payload.human_approval.escalation_principal_id}`
                  : ""}
              </Descriptions.Item>
            ) : null}
          </Descriptions>
        ) : null}
        {recovery.error ? (
          <Alert
            type="error"
            title="本机单次测试恢复信息暂不可用"
            description={recovery.error.message}
            action={<Button onClick={refresh}>重新读取单次测试恢复信息</Button>}
          />
        ) : null}
        {active && !confirmed ? (
          <Alert
            type="info"
            title="已保留原单次测试请求"
            description={
              active.taskId
                ? "已知任务 ID，恢复时只读取同一任务。"
                : "结果尚未确认时保留原参数和幂等键，请恢复原请求。"
            }
          />
        ) : null}
        <Button
          type="primary"
          loading={start.isPending}
          disabled={Boolean(
            recovery.error ||
              reset.isPending ||
              !allowed ||
              (!active &&
                (!fixed ||
                  !caseId ||
                  !cases.some((v) => v.case_id === caseId) ||
                  !budgetRoundKey.trim() ||
                  !reason.trim() ||
                  (useHuman && !checked))),
          )}
          onClick={() => {
            reset.reset();
            start.mutate();
          }}
        >
          {active?.taskId ? "查询原单次测试" : active ? "恢复原单次测试请求" : "运行单次真实测试"}
        </Button>
        {!allowed ? <Alert type="info" title="当前身份缺少单次测试运行或任务创建权限" /> : null}
        {start.isError ? (
          <Alert
            type={active?.attempt.mayHaveCommitted ? "warning" : "error"}
            title={active?.attempt.mayHaveCommitted ? "单次测试结果尚未确认" : "单次测试请求未完成"}
            description={start.error.message}
          />
        ) : null}
        {confirmed ? (
          <Alert
            type="info"
            title="单次沙箱 Task 已登记"
            description="请查询实际执行结果；本次不计入正式岗位评测或发布资格。"
          />
        ) : null}
        {active && (active.taskId || !active.attempt.mayHaveCommitted) ? (
          <Button
            disabled={start.isPending || Boolean(recovery.error)}
            loading={reset.isPending}
            onClick={() => reset.mutate()}
          >
            准备下一次单次测试
          </Button>
        ) : null}
        {reset.isError ? (
          <Alert
            type="warning"
            title="原单次测试尚不能结束核对"
            description={reset.error.message}
          />
        ) : null}
        {active?.taskId ? (
          <SandboxTaskReadback
            key={`${active.attempt.key}:${active.taskId}`}
            attempt={active.attempt}
            taskId={active.taskId}
            actions={actions}
          />
        ) : null}
      </Space>
    </Card>
  );
}

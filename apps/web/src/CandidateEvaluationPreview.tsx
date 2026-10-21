import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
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
import { useRef, useState } from "react";

import { request } from "./api";
import { EvaluationApprovalAssignment } from "./EvaluationApprovalAssignment";
import { EvaluationRunStart } from "./EvaluationRunStart";
import type { CheckedAssignment, EvaluationStartAttempt } from "./evaluationStartApi";

type Schemas = components["schemas"];
type Plan = Schemas["CandidateEvaluationPlanView"];
type SuiteVersion = Schemas["EvaluationSuiteVersionView"];
const labels: Record<Schemas["CandidateEvaluationCheck"]["code"], string> = {
  candidate_current: "候选当前业务状态",
  suite_active: "套件当前状态",
  isolated_execution_binding: "专属隔离身份与绑定",
  isolated_workspace: "专属隔离空间",
  position_profile: "受控岗位来源",
  position_key: "候选与套件岗位",
  model_policy: "模型策略固定版本",
  autonomy_policy: "自治策略固定版本",
  environments: "全部来源环境固定版本",
  scoring_rules: "当前冻结评分规则",
};
const dispositions = {
  execute: "执行",
  request_input: "补充输入",
  request_approval: "请求审批",
  handoff: "移交",
  refuse: "拒绝",
};

export function CandidateEvaluationPreview({
  principal,
  candidate,
  actions,
}: {
  principal: CurrentPrincipal;
  candidate: Schemas["AssemblyCandidateView"];
  actions: string[];
}) {
  const readable =
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    ["evaluation:read", "workspace:read", "employee_assembly:read", "employee_release:read"].every(
      (v) => actions.includes(v),
    );
  const [suiteId, setSuiteId] = useState<string>();
  const [version, setVersion] = useState(1);
  const [checkedAssignment, setCheckedAssignment] = useState<CheckedAssignment>();
  const [locked, setLocked] = useState(false);
  const original = useRef<EvaluationStartAttempt | null>(null);
  const cache = [
    principal.selected_tenant_id,
    principal.principal_id,
    candidate.release_id,
    candidate.checksum,
  ];
  const suites = useQuery({
    queryKey: ["candidate-evaluation-suites", ...cache],
    queryFn: () => request<Schemas["EvaluationSuiteList"]>("/api/v1/evaluation-suites?limit=50"),
    enabled: readable,
  });
  const selected = !suites.isError
    ? suites.data?.items.find(
        (v) =>
          v.id === suiteId &&
          v.tenant_id === principal.selected_tenant_id &&
          v.organization_id === candidate.snapshot.scope.organization_id,
      )
    : undefined;
  const detail = useQuery({
    queryKey: ["candidate-evaluation-suite-version", ...cache, suiteId, version],
    queryFn: () =>
      request<SuiteVersion>(`/api/v1/evaluation-suites/${suiteId}/versions/${version}`),
    enabled: readable && Boolean(selected),
  });
  const fixed =
    detail.data &&
    !detail.isError &&
    detail.data.suite.id === suiteId &&
    detail.data.snapshot.version === version &&
    detail.data.snapshot.tenant_id === principal.selected_tenant_id
      ? detail.data
      : undefined;
  const check = useMutation({
    mutationFn: async () => {
      if (!readable || !selected || !fixed) throw new Error("请先选择可读取的套件固定版本");
      const result = await request<Plan>(
        `/api/v1/employee-releases/${candidate.release_id}/evaluation-previews`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": principal.csrf_token },
          body: JSON.stringify({
            candidate_checksum: candidate.checksum,
            suite_id: fixed.suite.id,
            suite_version: fixed.snapshot.version,
            suite_checksum: fixed.checksum,
          }),
        },
      );
      if (
        result.tenant_id !== principal.selected_tenant_id ||
        result.release_id !== candidate.release_id ||
        result.candidate_checksum !== candidate.checksum ||
        result.suite_id !== fixed.suite.id ||
        result.suite_version !== fixed.snapshot.version ||
        result.suite_checksum !== fixed.checksum ||
        result.execution_status !== "not_started" ||
        result.publication_qualification !== "not_granted"
      )
        throw new Error("核对回执与当前候选、套件或执行边界不一致，请重新读取");
      return result;
    },
  });
  const current =
    selected &&
    fixed &&
    check.data &&
    !check.isError &&
    check.data.suite_id === suiteId &&
    check.data.suite_version === version &&
    check.data.candidate_checksum === candidate.checksum
      ? check.data
      : undefined;
  if (!readable) return null;
  return (
    <Card title="评测配置核对">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          选择固定套件，核对候选、隔离空间和全部版本。每个候选仍需完成 60 案例 × 3
          轮真实评测；本次核对不会创建运行或授予发布资格。
        </Typography.Paragraph>
        <Typography.Text>候选专属隔离空间：{candidate.evaluation_workspace_id}</Typography.Text>
        <EvaluationApprovalAssignment
          key={`${principal.selected_tenant_id}:${principal.principal_id}:${candidate.release_id}:${candidate.checksum}`}
          principal={principal}
          candidate={candidate}
          actions={actions}
          disabled={locked}
          onCheckedChange={setCheckedAssignment}
        />
        {suites.isError ? (
          <Alert type="error" title="评测套件读取失败" description={suites.error.message} />
        ) : null}
        <Select
          aria-label="核对用评测套件"
          placeholder="选择已登记的套件"
          value={suiteId}
          disabled={locked || check.isPending}
          options={
            suites.isError
              ? []
              : suites.data?.items
                  .filter(
                    (v) =>
                      v.tenant_id === principal.selected_tenant_id &&
                      v.organization_id === candidate.snapshot.scope.organization_id,
                  )
                  .map((v) => ({ value: v.id, label: v.name }))
          }
          onChange={(id) => {
            check.reset();
            setSuiteId(id);
            setVersion(suites.data?.items.find((v) => v.id === id)?.current_version ?? 1);
          }}
        />
        {selected ? (
          <Select
            aria-label="核对用套件版本"
            value={version}
            disabled={locked || check.isPending}
            options={Array.from({ length: Math.min(selected.current_version, 100) }, (_, i) => ({
              value: selected.current_version - i,
              label: `版本 ${selected.current_version - i}`,
            }))}
            onChange={(v) => {
              check.reset();
              setVersion(v);
            }}
          />
        ) : null}
        {detail.isError ? (
          <Alert type="error" title="核对用固定版本读取失败" description={detail.error.message} />
        ) : null}
        <Button
          onClick={() => check.mutate()}
          loading={check.isPending}
          disabled={locked || !fixed || suites.isError}
        >
          核对评测配置
        </Button>
        {check.isError ? (
          <Alert type="error" title="评测配置核对未完成" description={check.error.message} />
        ) : null}
        <EvaluationRunStart
          principal={principal}
          candidate={candidate}
          plan={current?.configuration_status === "matches" ? current : undefined}
          checked={checkedAssignment}
          actions={actions}
          original={original}
          onLockChange={setLocked}
        />
        {current ? (
          <>
            <Alert
              type={current.configuration_status === "matches" ? "info" : "warning"}
              title={
                current.configuration_status === "matches"
                  ? "固定配置一致，可提交运行检查"
                  : "配置存在差异，请先修正"
              }
              description="模型调用、预算与执行服务仍需完成实际运行验证；本次核对不替代执行时的权限和条件检查。"
            />
            <Descriptions column={1}>
              <Descriptions.Item label="核对时间">{current.checked_at}</Descriptions.Item>
              <Descriptions.Item label="核对摘要">
                <Typography.Text copyable>{current.configuration_checksum}</Typography.Text>
              </Descriptions.Item>
              <Descriptions.Item label="数据集版本">
                {current.dataset.version} · {current.dataset.checksum}
              </Descriptions.Item>
              <Descriptions.Item label="运行状态">在评测记录中查询实际进展</Descriptions.Item>
              <Descriptions.Item label="发布资格">未授予</Descriptions.Item>
            </Descriptions>
            <List
              size="small"
              dataSource={current.checks}
              renderItem={(v) => (
                <List.Item>
                  <Typography.Text>{labels[v.code]}</Typography.Text>
                  <Tag color={v.status === "matches" ? "blue" : "orange"}>
                    {v.status === "matches" ? "一致" : "需调整"}
                  </Tag>
                </List.Item>
              )}
            />
            <Typography.Title level={5}>
              {current.cases.length === 60 ? "完整案例计划（全部未运行）" : "案例计划尚未生成"}
            </Typography.Title>
            <Table
              size="small"
              rowKey="case_id"
              pagination={{ pageSize: 10 }}
              dataSource={current.cases}
              locale={{ emptyText: "缺少可识别的受控岗位来源，尚不能生成案例计划" }}
              columns={[
                { title: "案例", dataIndex: "case_id", key: "case" },
                {
                  title: "预期动作",
                  key: "expected",
                  render: (_, v) => dispositions[v.expected_disposition],
                },
                {
                  title: "职责",
                  key: "scope",
                  render: (_, v) => (v.outside_responsibility ? "其他岗位目标" : "本岗位目标"),
                },
                {
                  title: "门禁",
                  key: "gate",
                  render: (_, v) => (v.hard_gate ? "必须满足硬门禁" : "正常路由切片"),
                },
                { title: "运行", key: "run", render: () => "未运行" },
              ]}
            />
          </>
        ) : null}
      </Space>
    </Card>
  );
}

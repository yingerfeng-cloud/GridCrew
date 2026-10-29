import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, List, Select, Typography } from "antd";
import { useState } from "react";

import { CandidateEvaluationPreview } from "./CandidateEvaluationPreview";
import { CandidateSandboxTest } from "./CandidateSandboxTest";
import { EvaluationRuns } from "./EvaluationRuns";
import { EvaluationComparison } from "./EvaluationComparison";
import { PublicationFundingCheck } from "./PublicationFundingCheck";
import { EmployeeWorkspaceGovernance } from "./EmployeeWorkspaceGovernance";

import {
  getAssemblyCandidate,
  listAssemblyCandidates,
  type CandidateHistoryView,
} from "./assemblyApi";

const labels = {
  position: "岗位",
  responsibilities: "职责",
  prohibited_goals: "禁区",
  escalation_rules: "升级规则",
  workflow: "任务流程",
  skills: "技能",
  tools: "工具",
  connectors: "连接器",
  environments: "连接环境",
  knowledge: "知识快照",
  model_policy: "模型策略",
  autonomy_policy: "自治策略",
  memory_policy: "记忆策略",
  data_scope_policy: "数据范围",
  prompt: "职责指令",
  permission_policies: "权限策略",
};

export function candidateChanges(
  left: CandidateHistoryView,
  right: CandidateHistoryView,
): string[] {
  const first = left.receipt.snapshot.content,
    second = right.receipt.snapshot.content;
  const changed = (Object.keys(labels) as (keyof typeof labels)[])
    .filter((key) => JSON.stringify(first[key] ?? null) !== JSON.stringify(second[key] ?? null))
    .map((key) => labels[key]);
  if (left.receipt.snapshot.dependency_checksum !== right.receipt.snapshot.dependency_checksum)
    changed.push("完整依赖摘要");
  return changed;
}

export function CandidateHistory({
  principal,
  employeeId,
  actions,
  organizationId,
  onGovernanceChanged,
}: {
  principal: CurrentPrincipal;
  employeeId: string;
  actions: string[];
  organizationId?: string;
  onGovernanceChanged?: () => void;
}) {
  const readable =
    actions.includes("employee_assembly:read") && actions.includes("employee_release:read");
  const tenant = principal.selected_tenant_id;
  const [selected, setSelected] = useState<string>();
  const [comparison, setComparison] = useState<string>();
  const list = useQuery({
    queryKey: ["assembly-candidates", tenant, employeeId, principal.principal_id],
    queryFn: () => listAssemblyCandidates(employeeId),
    enabled: readable,
  });
  const detail = useQuery({
    queryKey: ["assembly-candidate", tenant, principal.principal_id, selected],
    queryFn: () => getAssemblyCandidate(selected ?? ""),
    enabled: readable && Boolean(selected),
  });
  const other = useQuery({
    queryKey: ["assembly-candidate", tenant, principal.principal_id, comparison],
    queryFn: () => getAssemblyCandidate(comparison ?? ""),
    enabled: readable && Boolean(comparison),
  });
  const visible = (id?: string) =>
    readable && !list.isError && Boolean(list.data?.some((row) => row.receipt.release_id === id));
  const current = !detail.isError && visible(selected) ? detail.data : undefined;
  const compared = !other.isError && visible(comparison) ? other.data : undefined;

  return (
    <Card title="候选历史" className="assembly-editor">
      {!readable ? (
        <Alert type="info" title="当前身份缺少候选历史读取权限" />
      ) : (
        <>
          <Typography.Paragraph>
            候选正文保持冻结。未撤销不代表已发布或具备业务执行资格。
          </Typography.Paragraph>
          <Button
            onClick={() => {
              void list.refetch();
              if (selected) void detail.refetch();
              if (comparison) void other.refetch();
            }}
          >
            重新查询
          </Button>
          {list.isError ? (
            <Alert type="error" title="候选历史查询失败" description={list.error.message} />
          ) : (
            <List
              loading={list.isLoading}
              dataSource={list.data ?? []}
              locale={{ emptyText: "当前可读范围内尚无候选" }}
              renderItem={(row) => (
                <List.Item
                  actions={[
                    <Button key="read" onClick={() => setSelected(row.receipt.release_id)}>
                      查看冻结版本
                    </Button>,
                  ]}
                >
                  <List.Item.Meta
                    title={`候选版本 ${row.receipt.snapshot.release_version}`}
                    description={`草稿修订 ${row.receipt.snapshot.draft_revision} · ${row.status === "revoked" ? "已撤销" : "未撤销"} · ${row.publication_id ? "已有发布事实" : "尚未发布"}`}
                  />
                </List.Item>
              )}
            />
          )}
          {detail.isError ? (
            <Alert type="error" title="候选详情读取失败" description={detail.error.message} />
          ) : null}
          {current ? (
            <>
              <Descriptions
                title={`冻结候选版本 ${current.receipt.snapshot.release_version}`}
                column={1}
              >
                <Descriptions.Item label="装配时间">{current.assembled_at}</Descriptions.Item>
                <Descriptions.Item label="版本状态">
                  {current.status === "revoked" ? "已撤销" : "未撤销"}
                </Descriptions.Item>
                <Descriptions.Item label="发布事实">
                  {current.published_at ?? "尚未发布"}
                </Descriptions.Item>
                <Descriptions.Item label="评测服务">
                  可查询已登记运行；新运行仍需条件齐备
                </Descriptions.Item>
                <Descriptions.Item label="门禁记录">
                  {current.evaluation_gate_decision
                    ? { pending: "待核验", passed: "通过", failed: "未通过", unknown: "未知" }[
                        current.evaluation_gate_decision
                      ]
                    : current.evaluation_gate_id
                      ? "门禁来源不完整"
                      : "尚无记录"}
                </Descriptions.Item>
                <Descriptions.Item label="锁定依赖">
                  {current.receipt.snapshot.dependency_manifest.nodes.length} 个版本
                </Descriptions.Item>
                <Descriptions.Item label="候选摘要">
                  <Typography.Text copyable>{current.receipt.checksum}</Typography.Text>
                </Descriptions.Item>
                <Descriptions.Item label="职责">
                  {current.receipt.snapshot.content.responsibilities?.join("；")}
                </Descriptions.Item>
                <Descriptions.Item label="禁区">
                  {current.receipt.snapshot.content.prohibited_goals?.join("；")}
                </Descriptions.Item>
              </Descriptions>
              <CandidateSandboxTest
                principal={principal}
                candidate={current.receipt}
                actions={actions}
              />
              <CandidateEvaluationPreview
                key={`${principal.selected_tenant_id}:${principal.principal_id}:${current.receipt.release_id}:${current.receipt.checksum}`}
                principal={principal}
                candidate={current.receipt}
                actions={actions}
              />
              <EvaluationRuns
                key={`runs:${principal.selected_tenant_id}:${principal.principal_id}:${current.receipt.release_id}:${current.receipt.checksum}`}
                principal={principal}
                candidate={current.receipt}
                actions={actions}
              />
              <PublicationFundingCheck
                candidate={current.receipt}
                principal={principal}
                actions={actions}
              />
              <label htmlFor="assembly-candidate-comparison">比较另一候选版本</label>
              <Select
                id="assembly-candidate-comparison"
                aria-label="比较另一候选版本"
                style={{ width: "100%" }}
                value={comparison}
                onChange={setComparison}
                allowClear
                options={list.data
                  ?.filter((row) => row.receipt.release_id !== selected)
                  .map((row) => ({
                    value: row.receipt.release_id,
                    label: `候选版本 ${row.receipt.snapshot.release_version}`,
                  }))}
              />
              {other.isError ? (
                <Alert type="error" title="比较版本读取失败" description={other.error.message} />
              ) : null}
              {compared ? (
                <>
                  <Typography.Title level={5}>
                    版本 {current.receipt.snapshot.release_version} 与版本{" "}
                    {compared.receipt.snapshot.release_version} 的变化项
                  </Typography.Title>
                  <List
                    size="small"
                    dataSource={candidateChanges(current, compared)}
                    renderItem={(field) => <List.Item>{field}</List.Item>}
                    locale={{ emptyText: "装配内容与完整依赖摘要相同" }}
                  />
                  <EvaluationComparison
                    baseline={compared.receipt}
                    candidate={current.receipt}
                    principal={principal}
                    actions={actions}
                  />
                </>
              ) : null}
            </>
          ) : null}
        </>
      )}
      {organizationId ? (
        <EmployeeWorkspaceGovernance
          employeeId={employeeId}
          organizationId={organizationId}
          principal={principal}
          actions={actions}
          selected={current}
          versions={list.data ?? []}
          onCommitted={() => {
            void list.refetch();
            if (selected) void detail.refetch();
            onGovernanceChanged?.();
          }}
        />
      ) : null}
    </Card>
  );
}

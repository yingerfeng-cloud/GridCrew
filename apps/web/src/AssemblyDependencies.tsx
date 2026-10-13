import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Collapse, Descriptions, List, Typography } from "antd";

import {
  loadAssemblyDependencyPreview,
  referenceKey,
  type AssemblyContent,
  type AssemblyDependency,
  type AssemblyDependencyPreview,
  type Employee,
} from "./assemblyApi";

const labels: Record<string, string> = {
  workflow: "任务流程",
  skill: "员工技能",
  tool: "工具",
  connector: "连接器",
  connector_environment: "连接环境",
  knowledge_snapshot: "知识快照",
};
const risks = { low: "低", medium: "中", high: "高", critical: "极高" };
const purposes = {
  task_context: "任务上下文",
  evaluation_context: "评测上下文",
  assembly_reference: "装配引用",
};

function PreviewBody({ value }: { value: AssemblyDependencyPreview }) {
  if (value.kind === "connector_environment") {
    const environment = value.environment;
    return (
      <Descriptions size="small" column={1}>
        <Descriptions.Item label="环境状态">
          {environment.status === "active" ? "启用" : "停用"}
        </Descriptions.Item>
        <Descriptions.Item label="环境当前版本">{environment.current_version}</Descriptions.Item>
        <Descriptions.Item label="锁定的连接器版本">
          {environment.connector.reference.version}
        </Descriptions.Item>
        <Descriptions.Item label="受控目标标识">{environment.target_key}</Descriptions.Item>
        <Descriptions.Item label="目标配置摘要">
          <Typography.Text copyable>{environment.target_checksum}</Typography.Text>
        </Descriptions.Item>
        <Descriptions.Item label="凭据引用配置">
          {environment.credential_reference_configured ? "已配置引用" : "未配置引用"}
        </Descriptions.Item>
        <Descriptions.Item label="连接可用性">尚未实际验证</Descriptions.Item>
      </Descriptions>
    );
  }
  if (value.kind === "knowledge_snapshot")
    return (
      <List
        size="small"
        dataSource={value.definition.items}
        renderItem={(item) => (
          <List.Item key={item.item_key}>
            <Descriptions size="small" column={1} title={item.item_key}>
              <Descriptions.Item label="来源类别">
                {item.kind === "artifact" ? "成果版本" : "审计证据"}
              </Descriptions.Item>
              <Descriptions.Item label="来源标识">
                {item.kind === "artifact"
                  ? `${item.artifact_id} · 版本 ${item.artifact_version}`
                  : item.evidence_id}
              </Descriptions.Item>
              <Descriptions.Item label="读取用途">{purposes[item.read_purpose]}</Descriptions.Item>
              <Descriptions.Item label="来源时间">{item.data_time}</Descriptions.Item>
              <Descriptions.Item label="来源摘要">
                <Typography.Text copyable>{item.checksum}</Typography.Text>
              </Descriptions.Item>
            </Descriptions>
          </List.Item>
        )}
      />
    );
  const rule = value.definition.details;
  return (
    <>
      <Descriptions size="small" column={1}>
        <Descriptions.Item label="用途">{rule.summary}</Descriptions.Item>
        <Descriptions.Item label="职责">
          {rule.responsibilities?.join("；") || "未声明"}
        </Descriptions.Item>
        <Descriptions.Item label="禁止动作">
          {rule.forbidden_actions?.join("；") || "未声明"}
        </Descriptions.Item>
        <Descriptions.Item label="要求的权限动作">
          {rule.required_actions?.join("、") || "未声明附加动作"}
        </Descriptions.Item>
        <Descriptions.Item label="风险等级">{risks[rule.risk_level ?? "low"]}</Descriptions.Item>
        <Descriptions.Item label="最高自治等级">{rule.maximum_autonomy}</Descriptions.Item>
        <Descriptions.Item label="执行时限">{rule.timeout_seconds} 秒</Descriptions.Item>
        <Descriptions.Item label="直接依赖">
          {value.definition.dependencies.length} 个固定版本
        </Descriptions.Item>
      </Descriptions>
      <Collapse
        items={[
          {
            key: "contracts",
            label: "查看输入输出契约与版本凭证",
            children: (
              <>
                <Descriptions size="small" column={1}>
                  <Descriptions.Item label="实现绑定">
                    {value.definition.binding_id}
                  </Descriptions.Item>
                  <Descriptions.Item label="实现摘要">
                    {value.definition.implementation_digest}
                  </Descriptions.Item>
                  <Descriptions.Item label="输入契约摘要">
                    {value.definition.input_schema_checksum}
                  </Descriptions.Item>
                  <Descriptions.Item label="输出契约摘要">
                    {value.definition.output_schema_checksum}
                  </Descriptions.Item>
                </Descriptions>
                <Typography.Title level={5}>输入契约</Typography.Title>
                <pre className="assembly-schema">
                  {JSON.stringify(value.definition.input_schema, null, 2)}
                </pre>
                <Typography.Title level={5}>输出契约</Typography.Title>
                <pre className="assembly-schema">
                  {JSON.stringify(value.definition.output_schema, null, 2)}
                </pre>
              </>
            ),
          },
        ]}
      />
    </>
  );
}

function DependencyCard({
  selected,
  employee,
  principal,
  actions,
}: {
  selected: AssemblyDependency;
  employee: Employee;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const reference = "reference" in selected ? selected.reference : selected;
  const action =
    reference.kind === "connector_environment"
      ? "connector:read"
      : reference.kind === "workflow"
        ? "workflow_definition:read"
        : `${reference.kind}:read`;
  const readable = actions.includes(action);
  const value = useQuery({
    queryKey: [
      "assembly-dependency-preview",
      employee.tenant_id,
      employee.organization_id,
      principal.principal_id,
      referenceKey(reference),
      reference.scope,
      selected,
    ],
    queryFn: () => loadAssemblyDependencyPreview(selected, employee),
    enabled: readable,
  });
  return (
    <Card
      size="small"
      title={`${labels[reference.kind] ?? "依赖"} · 固定版本 ${reference.version}`}
      loading={readable && value.isLoading}
    >
      {!readable ? (
        <Alert type="info" title="当前身份缺少此依赖的读取权限" />
      ) : value.isError ? (
        <Alert
          type="error"
          title="依赖版本读取失败"
          description={value.error.message}
          action={<Button onClick={() => void value.refetch()}>重新查询依赖</Button>}
        />
      ) : value.data ? (
        <>
          <Typography.Paragraph strong>{value.data.name}</Typography.Paragraph>
          <Button onClick={() => void value.refetch()}>刷新依赖详情</Button>
          <Typography.Paragraph type="secondary">
            固定版本摘要：{value.data.reference.checksum}
          </Typography.Paragraph>
          <PreviewBody value={value.data} />
        </>
      ) : null}
    </Card>
  );
}

export function AssemblyDependencies({
  content,
  employee,
  principal,
  actions,
  stage,
}: {
  content: AssemblyContent;
  employee: Employee;
  principal: CurrentPrincipal;
  actions: string[];
  stage: "capabilities" | "resources";
}) {
  const selected = (
    stage === "capabilities"
      ? [content.workflow, ...(content.skills ?? [])]
      : [
          ...(content.tools ?? []),
          ...(content.connectors ?? []),
          ...(content.environments ?? []),
          ...(content.knowledge ?? []),
        ]
  ).filter((value): value is AssemblyDependency => Boolean(value));
  return (
    <section aria-label="所选能力与资料版本详情">
      <Typography.Title level={4}>核对所选固定版本</Typography.Title>
      <Alert
        type="info"
        title="以下为版本配置与来源引用"
        description="配置不会授予执行或外发权限。构建候选时服务端仍检查完整依赖、当前权限与版本契约。这里不运行能力或读取资料正文。"
      />
      <List
        dataSource={selected}
        locale={{ emptyText: "选择能力或资料后，可核对对应的固定版本" }}
        renderItem={(selection) => {
          const ref = "reference" in selection ? selection.reference : selection;
          return (
            <List.Item key={referenceKey(ref)}>
              <DependencyCard
                selected={selection}
                employee={employee}
                principal={principal}
                actions={actions}
              />
            </List.Item>
          );
        }}
      />
    </section>
  );
}

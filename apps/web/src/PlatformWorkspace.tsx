import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Empty,
  Input,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { WorkspaceNavigation } from "./WorkspaceNavigation";

import {
  createArtifact,
  downloadArtifactVersion,
  getCurrentAuthorizationScope,
  getObservabilitySnapshot,
  listArtifacts,
  listArtifactVersions,
  listEvidence,
  listOrganizations,
  listWorkspaces,
  uploadArtifactVersion,
} from "./api";
import { TaskReview } from "./TaskReview";
import { ScheduleManagement } from "./ScheduleManagement";
import { TaskExecution } from "./TaskExecution";
import { EmployeeAssembly } from "./EmployeeAssembly";
import { SourceRegistration } from "./SourceRegistration";
import { EvaluationDatasets } from "./EvaluationDatasets";
import { EvaluationSuites } from "./EvaluationSuites";
import { RegistryLibrary } from "./RegistryLibrary";
import { RuntimePolicyLibrary } from "./RuntimePolicyLibrary";
import { KnowledgeLibrary } from "./KnowledgeLibrary";
import { ConnectorEnvironmentLibrary } from "./ConnectorEnvironmentLibrary";

const { Paragraph, Text, Title } = Typography;

interface PlatformWorkspaceProps {
  principal: CurrentPrincipal;
}

export function PlatformWorkspace({ principal }: PlatformWorkspaceProps) {
  const queryClient = useQueryClient();
  const tenantId = principal.selected_tenant_id;
  const [searchParams] = useSearchParams();
  const view = searchParams.get("view") ?? "employees";
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [artifactTitle, setArtifactTitle] = useState("");
  const [artifactKey, setArtifactKey] = useState("");
  const [selectedArtifactId, setSelectedArtifactId] = useState<string>();
  const [selectedFile, setSelectedFile] = useState<File>();
  const [downloadMessage, setDownloadMessage] = useState<string>();

  const enabled = tenantId !== null;
  const scope = useQuery({
    queryKey: ["authorization-scope", tenantId],
    queryFn: getCurrentAuthorizationScope,
    enabled,
  });
  const organizations = useQuery({
    queryKey: ["organizations", tenantId],
    queryFn: listOrganizations,
    enabled: enabled && view === "operations",
  });
  const operations = useQuery({
    queryKey: ["operations-metrics", tenantId],
    queryFn: getObservabilitySnapshot,
    enabled:
      view === "operations" && (scope.data?.action_candidates.includes("system:diagnose") ?? false),
    refetchInterval: 30_000,
  });
  const workspaces = useQuery({
    queryKey: ["workspaces", tenantId],
    queryFn: listWorkspaces,
    enabled: enabled && (view === "operations" || view === "artifacts"),
  });
  const artifacts = useQuery({
    queryKey: ["artifacts", tenantId],
    queryFn: listArtifacts,
    enabled: enabled && view === "artifacts",
  });
  const evidence = useQuery({
    queryKey: ["evidence", tenantId],
    queryFn: listEvidence,
    enabled: enabled && view === "artifacts",
  });
  const versions = useQuery({
    queryKey: ["artifact-versions", selectedArtifactId],
    queryFn: () => listArtifactVersions(selectedArtifactId ?? ""),
    enabled: view === "artifacts" && Boolean(selectedArtifactId),
  });

  const create = useMutation({
    mutationFn: () => {
      if (!workspaceId || !artifactKey.trim() || !artifactTitle.trim()) {
        throw new Error("请选择空间，并填写成果标识与标题");
      }
      return createArtifact(
        {
          workspace_id: workspaceId,
          business_key: artifactKey.trim(),
          title: artifactTitle.trim(),
        },
        principal.csrf_token,
      );
    },
    onSuccess: async (artifact) => {
      setSelectedArtifactId(artifact.id);
      setArtifactKey("");
      setArtifactTitle("");
      await queryClient.invalidateQueries({ queryKey: ["artifacts", tenantId] });
    },
  });

  const upload = useMutation({
    mutationFn: () => {
      if (!selectedArtifactId || !selectedFile) {
        throw new Error("请选择成果与待上传文件");
      }
      return uploadArtifactVersion(selectedArtifactId, selectedFile, principal.csrf_token);
    },
    onSuccess: async () => {
      setSelectedFile(undefined);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["artifacts", tenantId] }),
        queryClient.invalidateQueries({ queryKey: ["artifact-versions", selectedArtifactId] }),
        queryClient.invalidateQueries({ queryKey: ["evidence", tenantId] }),
      ]);
    },
  });

  const artifactOptions = useMemo(
    () =>
      (artifacts.data?.items ?? []).map((artifact) => ({
        value: artifact.id,
        label: `${artifact.title} · ${artifact.business_key}`,
      })),
    [artifacts.data],
  );

  async function download(version: number) {
    if (!selectedArtifactId) return;
    setDownloadMessage(undefined);
    const result = await downloadArtifactVersion(selectedArtifactId, version);
    const url = URL.createObjectURL(result.blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = result.filename;
    link.click();
    URL.revokeObjectURL(url);
    setDownloadMessage(result.checksum ? `下载完成，服务端摘要 ${result.checksum}` : "下载完成");
  }

  if (!enabled) {
    return <Alert type="info" showIcon title="请先选择租户，再进入平台工作区" />;
  }

  return (
    <WorkspaceNavigation
      items={[
        {
          key: "employees",
          label: "员工装配",
          description: "从员工花名册进入档案，继续八步装配、候选测试与发布。",
          children: (
            <>
              {scope.isLoading ? (
                <Card loading aria-label="正在读取员工装配权限" />
              ) : scope.isError ? (
                <Alert type="error" title="授权范围加载失败" description={scope.error.message} />
              ) : scope.data?.action_candidates.some(
                  (action) =>
                    action === "employee_assembly:read" || action === "employee_assembly:manage",
                ) ? (
                <EmployeeAssembly
                  key={tenantId}
                  principal={principal}
                  actionCandidates={scope.data?.action_candidates ?? []}
                />
              ) : (
                <Alert type="info" showIcon title="当前身份没有员工装配读取权限" />
              )}
            </>
          ),
        },
        {
          key: "tasks",
          label: "任务与审批",
          description: "查看真实任务执行、处理补参与审批，并管理定时计划。",
          children: (
            <>
              <TaskExecution principal={principal} />

              <TaskReview principal={principal} />
              <ScheduleManagement
                principal={principal}
                actionCandidates={scope.data?.action_candidates ?? []}
              />
            </>
          ),
        },
        {
          key: "artifacts",
          label: "成果与证据",
          description: "管理成果文件、下载不可变版本，并核对独立证据。",
          children: (
            <>
              <section className="platform-section platform-section--wide">
                <div className="section-heading">
                  <div>
                    <Text className="eyebrow">ARTIFACT → VERSION → EVIDENCE</Text>
                    <Title level={2}>成果与证据</Title>
                  </div>
                  <Tag color="green">真实对象存储</Tag>
                </div>
                <div className="artifact-workflow">
                  <Card title="1. 创建成果">
                    <Space orientation="vertical" className="form-stack">
                      <Select
                        aria-label="成果所属空间"
                        placeholder="选择空间"
                        value={workspaceId}
                        options={(workspaces.data?.items ?? []).map((item) => ({
                          value: item.id,
                          label: item.name,
                        }))}
                        onChange={setWorkspaceId}
                      />
                      <Input
                        aria-label="成果标识"
                        placeholder="例如 daily-report"
                        value={artifactKey}
                        onChange={(event) => setArtifactKey(event.target.value)}
                      />
                      <Input
                        aria-label="成果标题"
                        placeholder="例如 日报"
                        value={artifactTitle}
                        onChange={(event) => setArtifactTitle(event.target.value)}
                      />
                      <Button
                        type="primary"
                        loading={create.isPending}
                        onClick={() => create.mutate()}
                      >
                        创建成果
                      </Button>
                      {create.isError ? <Alert type="error" title={create.error.message} /> : null}
                    </Space>
                  </Card>

                  <Card title="2. 上传不可变版本">
                    <Space orientation="vertical" className="form-stack">
                      <Select
                        aria-label="选择成果"
                        placeholder="选择成果"
                        value={selectedArtifactId}
                        options={artifactOptions}
                        onChange={setSelectedArtifactId}
                      />
                      <Space wrap aria-label="可见成果">
                        {(artifacts.data?.items ?? []).map((artifact) => (
                          <Tag
                            key={artifact.id}
                          >{`${artifact.title} · ${artifact.business_key}`}</Tag>
                        ))}
                      </Space>
                      <input
                        aria-label="选择文件"
                        type="file"
                        accept=".txt,.json,.pdf,text/plain,application/json,application/pdf"
                        onChange={(event) => setSelectedFile(event.target.files?.[0])}
                      />
                      <Text type="secondary">仅支持 TXT、JSON、PDF，单文件上限由服务端控制。</Text>
                      <Button
                        type="primary"
                        loading={upload.isPending}
                        onClick={() => upload.mutate()}
                      >
                        上传版本
                      </Button>
                      {upload.isSuccess ? (
                        <Alert
                          type="success"
                          title={`版本 ${upload.data.artifact_version.version} 已提交`}
                        />
                      ) : null}
                      {upload.isError ? <Alert type="error" title={upload.error.message} /> : null}
                    </Space>
                  </Card>

                  <Card title="3. 下载与核验" loading={versions.isLoading}>
                    <List
                      locale={{ emptyText: "选择成果后查看版本" }}
                      dataSource={versions.data?.items ?? []}
                      renderItem={(version) => (
                        <List.Item
                          actions={[
                            <Button
                              key="download"
                              aria-label={`下载版本 ${version.version}`}
                              disabled={version.storage_status !== "available"}
                              onClick={() => void download(version.version)}
                            >
                              下载
                            </Button>,
                          ]}
                        >
                          <List.Item.Meta
                            title={`版本 ${version.version}`}
                            description={`${version.media_type} · ${version.size_bytes} bytes · ${version.scan_status}`}
                          />
                        </List.Item>
                      )}
                    />
                    {downloadMessage ? <Alert type="success" title={downloadMessage} /> : null}
                  </Card>
                </div>
              </section>

              <section className="platform-section platform-section--wide">
                <div className="section-heading">
                  <div>
                    <Text className="eyebrow">EVIDENCE LEDGER</Text>
                    <Title level={2}>可见证据</Title>
                  </div>
                  <Text type="secondary">{evidence.data?.total ?? 0} 条</Text>
                </div>
                <Card loading={evidence.isLoading}>
                  <List
                    locale={{ emptyText: <Empty description="当前范围暂无证据" /> }}
                    dataSource={evidence.data?.items ?? []}
                    renderItem={(item) => (
                      <List.Item>
                        <List.Item.Meta
                          title={`${item.source_kind} · ${item.source}`}
                          description={
                            <Space orientation="vertical" size={2}>
                              <Text code>{item.checksum}</Text>
                              <Text type="secondary">
                                {item.verification_status} ·{" "}
                                {new Date(item.created_at).toLocaleString()}
                              </Text>
                            </Space>
                          }
                        />
                      </List.Item>
                    )}
                  />
                </Card>
              </section>
            </>
          ),
        },
        {
          key: "evaluation",
          label: "评测资料",
          description: "准备版本化来源、数据集与评测套件；候选运行和结果在员工档案中查看。",
          children: (
            <>
              {scope.data?.action_candidates.includes("connector:read") ? (
                <SourceRegistration
                  key={`${tenantId}:${principal.principal_id}`}
                  principal={principal}
                  actions={scope.data.action_candidates}
                />
              ) : null}
              {scope.data?.action_candidates.includes("evaluation:read") ? (
                <EvaluationDatasets
                  key={`evaluation:${tenantId}:${principal.principal_id}`}
                  principal={principal}
                  actions={scope.data.action_candidates}
                />
              ) : null}
              {scope.data?.action_candidates.includes("evaluation:read") ? (
                <EvaluationSuites
                  key={`suites:${tenantId}:${principal.principal_id}`}
                  principal={principal}
                  actions={scope.data.action_candidates}
                />
              ) : null}
            </>
          ),
        },
        {
          key: "capabilities",
          label: "能力与策略",
          description: "管理版本化技能、流程、工具、连接器、知识和运行策略。",
          children: (
            <>
              <RegistryLibrary
                key={`registry:${tenantId}:${principal.principal_id}`}
                principal={principal}
                actions={scope.isError ? [] : (scope.data?.action_candidates ?? [])}
              />
              <RuntimePolicyLibrary
                key={`policies:${tenantId}:${principal.principal_id}`}
                principal={principal}
                actions={scope.isError ? [] : (scope.data?.action_candidates ?? [])}
              />
              <KnowledgeLibrary
                key={`knowledge:${tenantId}:${principal.principal_id}`}
                principal={principal}
                actions={scope.isError ? [] : (scope.data?.action_candidates ?? [])}
              />
              <ConnectorEnvironmentLibrary
                key={`environments:${tenantId}:${principal.principal_id}`}
                principal={principal}
                actions={scope.isError ? [] : (scope.data?.action_candidates ?? [])}
              />
            </>
          ),
        },
        {
          key: "operations",
          label: "组织与运行",
          description: "查看当前授权范围、组织空间和真实运行指标。",
          children: (
            <>
              <section className="platform-section platform-section--wide">
                <div className="section-heading">
                  <div>
                    <Text className="eyebrow">CURRENT AUTHORIZATION SCOPE</Text>
                    <Title level={2}>当前范围与基础对象</Title>
                  </div>
                  <Tag color="blue">服务端授权快照</Tag>
                </div>
                {scope.isError ? (
                  <Alert type="error" title="授权范围加载失败" description={scope.error.message} />
                ) : (
                  <Card loading={scope.isLoading}>
                    <Descriptions column={{ xs: 1, sm: 2, lg: 4 }} size="small">
                      <Descriptions.Item label="动作候选">
                        {scope.data?.action_candidates.length ?? 0}
                      </Descriptions.Item>
                      <Descriptions.Item label="组织范围">
                        {scope.data?.organization_ids.length ?? 0}
                      </Descriptions.Item>
                      <Descriptions.Item label="空间范围">
                        {scope.data?.workspace_ids.length ?? 0}
                      </Descriptions.Item>
                      <Descriptions.Item label="策略版本">
                        {scope.data?.policy_versions.length ?? 0}
                      </Descriptions.Item>
                    </Descriptions>
                    <Paragraph className="scope-note" type="secondary">
                      这是当前策略的候选范围；具体资源操作仍由服务端结合资源状态逐次判定。
                    </Paragraph>
                  </Card>
                )}
                <div className="object-grid">
                  <Card
                    title={`组织 · ${organizations.data?.total ?? 0}`}
                    loading={organizations.isLoading}
                  >
                    <List
                      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} /> }}
                      dataSource={organizations.data?.items ?? []}
                      renderItem={(item) => (
                        <List.Item>
                          <List.Item.Meta title={item.name} description={item.business_key} />
                          <Tag>{item.status}</Tag>
                        </List.Item>
                      )}
                    />
                  </Card>
                  <Card
                    title={`空间 · ${workspaces.data?.total ?? 0}`}
                    loading={workspaces.isLoading}
                  >
                    <List
                      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} /> }}
                      dataSource={workspaces.data?.items ?? []}
                      renderItem={(item) => (
                        <List.Item>
                          <List.Item.Meta title={item.name} description={item.business_key} />
                          <Tag>{item.status}</Tag>
                        </List.Item>
                      )}
                    />
                  </Card>
                </div>
              </section>

              {scope.data?.action_candidates.includes("system:diagnose") ? (
                <section className="platform-section platform-section--wide">
                  <div className="section-heading">
                    <div>
                      <Text className="eyebrow">LIVE OPERATIONS METRICS</Text>
                      <Title level={2}>平台运行指标</Title>
                    </div>
                    <Text type="secondary">每 30 秒刷新</Text>
                  </div>
                  {operations.isError ? (
                    <Alert
                      type="error"
                      title="实时指标查询失败"
                      description={operations.error.message}
                    />
                  ) : (
                    <Card loading={operations.isLoading}>
                      <List
                        locale={{ emptyText: "Collector 尚未导出 GridCrew 指标" }}
                        dataSource={operations.data?.samples.slice(0, 24) ?? []}
                        renderItem={(sample) => (
                          <List.Item extra={<Text strong>{sample.value}</Text>}>
                            <List.Item.Meta
                              title={sample.name}
                              description={Object.entries(sample.labels)
                                .map(([key, value]) => `${key}=${value}`)
                                .join(" · ")}
                            />
                          </List.Item>
                        )}
                      />
                    </Card>
                  )}
                </section>
              ) : null}
            </>
          ),
        },
      ]}
    />
  );
}

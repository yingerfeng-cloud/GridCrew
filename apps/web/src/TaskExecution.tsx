import type { CreateTaskRequest, CurrentPrincipal, TaskView } from "@gridcrew/contracts";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useState } from "react";

import {
  createTask,
  downloadArtifactVersion,
  getCommandReceipt,
  getEvidence,
  getTask,
  getTaskExecution,
  getTaskTimeline,
  listArtifactVersions,
  listArtifacts,
  listEmployeeReleases,
  listTaskPage,
  listUsers,
  listWorkspaces,
  requestTaskCancel,
} from "./api";

import { TaskModelCalls } from "./TaskModelCalls";
import { FormalTaskCreate } from "./FormalTaskCreate";

const { Text, Title } = Typography;
type Deliverable = TaskView["deliverables"][number];
type CreateAttempt = { payload: CreateTaskRequest; key: string };
type CancelAttempt = {
  taskId: string;
  expectedProjectionVersion: number;
  reason: string;
  commandId: string;
};

const terminalStates = new Set(["completed", "failed", "cancelled", "timed_out"]);

export function TaskExecution({ principal }: { principal: CurrentPrincipal }) {
  const queryClient = useQueryClient();
  const tenantId = principal.selected_tenant_id;
  const [businessKey, setBusinessKey] = useState("");
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [releaseId, setReleaseId] = useState<string>();
  const [artifactId, setArtifactId] = useState<string>();
  const [artifactVersion, setArtifactVersion] = useState<number>();
  const [goal, setGoal] = useState("");
  const [reason, setReason] = useState("");
  const [riskLevel, setRiskLevel] = useState<CreateTaskRequest["risk_level"]>("low");
  const [requireApproval, setRequireApproval] = useState(false);
  const [approverId, setApproverId] = useState<string>();
  const [taskId, setTaskId] = useState<string>();
  const [taskLookup, setTaskLookup] = useState("");
  const [cancelReason, setCancelReason] = useState("");
  const [cancelCommandId, setCancelCommandId] = useState<string>();
  const [selectedEvidenceId, setSelectedEvidenceId] = useState<string>();

  function chooseTask(value: string) {
    setTaskId(value);
    setCancelCommandId(undefined);
    setSelectedEvidenceId(undefined);
  }

  const workspaces = useQuery({
    queryKey: ["workspaces", tenantId],
    queryFn: listWorkspaces,
    enabled: !!tenantId,
  });
  const releases = useQuery({
    queryKey: ["employee-releases", tenantId],
    queryFn: listEmployeeReleases,
    enabled: !!tenantId,
  });
  const artifacts = useQuery({
    queryKey: ["artifacts", tenantId],
    queryFn: listArtifacts,
    enabled: !!tenantId,
  });
  const versions = useQuery({
    queryKey: ["artifact-versions", artifactId],
    queryFn: () => listArtifactVersions(artifactId ?? ""),
    enabled: !!tenantId && !!artifactId,
  });
  const users = useQuery({
    queryKey: ["task-approvers", tenantId],
    queryFn: listUsers,
    enabled: !!tenantId && requireApproval,
  });
  const tasks = useInfiniteQuery({
    queryKey: ["tasks", tenantId, "pages", principal.principal_id],
    queryFn: ({ pageParam }) => listTaskPage(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled: !!tenantId,
  });
  const task = useQuery({
    queryKey: ["task", tenantId, taskId],
    queryFn: () => getTask(taskId ?? ""),
    enabled: !!tenantId && !!taskId,
    refetchInterval: (query) =>
      terminalStates.has(query.state.data?.execution?.state ?? "") ? false : 2_000,
  });
  const execution = useQuery({
    queryKey: ["task-execution", tenantId, taskId],
    queryFn: () => getTaskExecution(taskId ?? ""),
    enabled: !!tenantId && !!taskId && !!task.data?.execution,
    refetchInterval:
      task.data?.execution && !terminalStates.has(task.data.execution.state) ? 5_000 : false,
  });
  const timeline = useInfiniteQuery({
    queryKey: ["task-timeline", tenantId, taskId, task.data?.execution?.chain_sequence],
    queryFn: ({ pageParam }) => getTaskTimeline(taskId ?? "", pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled: !!tenantId && !!taskId,
    refetchInterval:
      task.data?.execution && !terminalStates.has(task.data.execution.state) ? 2_000 : false,
  });
  const evidence = useQuery({
    queryKey: ["task-evidence", tenantId, selectedEvidenceId],
    queryFn: () => getEvidence(selectedEvidenceId ?? ""),
    enabled: !!tenantId && !!selectedEvidenceId,
  });
  const cancelReceipt = useQuery({
    queryKey: ["task-cancel-receipt", tenantId, taskId, cancelCommandId],
    queryFn: () => getCommandReceipt(taskId ?? "", cancelCommandId ?? ""),
    enabled: !!tenantId && !!taskId && !!cancelCommandId,
    refetchInterval: (query) =>
      ["completed", "rejected"].includes(query.state.data?.phase ?? "") ? false : 2_000,
  });

  const create = useMutation({
    mutationFn: ({ payload, key }: CreateAttempt) => createTask(payload, principal.csrf_token, key),
    onSuccess: async (created) => {
      setTaskId(created.id);
      setBusinessKey("");
      await queryClient.invalidateQueries({ queryKey: ["tasks", tenantId] });
    },
  });
  const cancel = useMutation({
    mutationFn: ({ taskId, expectedProjectionVersion, reason, commandId }: CancelAttempt) =>
      requestTaskCancel(taskId, expectedProjectionVersion, reason, principal.csrf_token, commandId),
  });
  const download = useMutation({
    mutationFn: async (deliverable: Deliverable) => {
      const result = await downloadArtifactVersion(
        deliverable.artifact_id,
        deliverable.artifact_version,
      );
      const digest = await crypto.subtle.digest("SHA-256", await result.blob.arrayBuffer());
      const checksum = Array.from(new Uint8Array(digest), (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
      if (checksum !== deliverable.checksum || result.checksum !== deliverable.checksum) {
        throw new Error("下载字节、服务端摘要与任务交付摘要不一致");
      }
      const url = URL.createObjectURL(result.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = result.filename;
      link.click();
      URL.revokeObjectURL(url);
      return checksum;
    },
  });

  const selectedVersion = versions.data?.items.find(
    (version) => version.version === artifactVersion && version.storage_status === "available",
  );
  const selectedDeliverable = task.data?.deliverables.find(
    (item) => item.evidence_id === selectedEvidenceId,
  );
  const evidenceMatches =
    !!selectedDeliverable &&
    evidence.data?.id === selectedDeliverable.evidence_id &&
    evidence.data.checksum === selectedDeliverable.checksum &&
    evidence.data.verification_status === "verified";
  const canCreate =
    !!tenantId &&
    /^[a-z0-9][a-z0-9-]{0,127}$/.test(businessKey) &&
    !!workspaceId &&
    !!releaseId &&
    !!artifactId &&
    !!selectedVersion &&
    !!goal.trim() &&
    !!reason.trim() &&
    (!requireApproval || (!!approverId && approverId !== principal.principal_id));

  function submitTask() {
    if (!canCreate || !selectedVersion || !workspaceId || !releaseId || !artifactId) return;
    create.mutate({
      key: crypto.randomUUID(),
      payload: {
        business_key: businessKey,
        workspace_id: workspaceId,
        employee_release_id: releaseId,
        goal: goal.trim(),
        risk_level: riskLevel,
        artifact_id: artifactId,
        artifact_version: selectedVersion.version,
        expected_checksum: selectedVersion.checksum,
        require_approval: requireApproval,
        approver_principal_id: requireApproval ? approverId : null,
        reason: reason.trim(),
      },
    });
  }

  if (!tenantId) return null;

  return (
    <section className="platform-section platform-section--wide" aria-label="正式任务执行">
      <div className="section-heading">
        <div>
          <Text className="eyebrow">TEMPORAL EXECUTION</Text>
          <Title level={2}>正式任务执行</Title>
        </div>
        <Tag color="blue">真实员工快照与文件版本</Tag>
      </div>
      <FormalTaskCreate principal={principal} onCreated={(created) => setTaskId(created.id)} />
      <div className="object-grid">
        <Card title="发起文件核验任务">
          <Space orientation="vertical" className="form-stack">
            <Text type="secondary">先在“成果与证据”上传真实文件，再选择其可用版本。</Text>
            {workspaces.isError ? <Alert type="error" title={workspaces.error.message} /> : null}
            {releases.isError ? <Alert type="error" title={releases.error.message} /> : null}
            {artifacts.isError ? <Alert type="error" title={artifacts.error.message} /> : null}
            {versions.isError ? <Alert type="error" title={versions.error.message} /> : null}
            <Input
              aria-label="任务标识"
              placeholder="小写字母、数字和连字符"
              maxLength={128}
              value={businessKey}
              onChange={(event) => setBusinessKey(event.target.value)}
            />
            <Select
              aria-label="任务空间"
              placeholder="选择空间"
              value={workspaceId}
              options={(workspaces.data?.items ?? []).map((item) => ({
                value: item.id,
                label: item.name,
              }))}
              onChange={setWorkspaceId}
            />
            <Select
              aria-label="员工运行快照"
              placeholder="选择可执行版本"
              value={releaseId}
              options={(releases.data?.items ?? [])
                .filter((item) => item.status === "executable")
                .map((item) => ({
                  value: item.id,
                  label: `${item.employee_id} · v${item.release_version}`,
                }))}
              onChange={setReleaseId}
            />
            <Select
              aria-label="任务输入成果"
              placeholder="选择已上传文件"
              value={artifactId}
              options={(artifacts.data?.items ?? []).map((item) => ({
                value: item.id,
                label: `${item.title} · ${item.business_key}`,
              }))}
              onChange={(value) => {
                setArtifactId(value);
                setArtifactVersion(undefined);
              }}
            />
            <Select
              aria-label="任务输入版本"
              placeholder="选择可用版本"
              value={artifactVersion}
              options={(versions.data?.items ?? [])
                .filter((item) => item.storage_status === "available")
                .map((item) => ({
                  value: item.version,
                  label: `版本 ${item.version} · ${item.checksum.slice(0, 12)}`,
                }))}
              onChange={setArtifactVersion}
            />
            <Input.TextArea
              aria-label="任务目标"
              placeholder="描述文件核验目标"
              maxLength={2000}
              value={goal}
              onChange={(event) => setGoal(event.target.value)}
            />
            <Select
              aria-label="任务风险级别"
              value={riskLevel}
              options={[
                { value: "low", label: "低" },
                { value: "medium", label: "中" },
                { value: "high", label: "高" },
                { value: "critical", label: "极高" },
              ]}
              onChange={setRiskLevel}
            />
            <Checkbox
              checked={requireApproval}
              onChange={(event) => setRequireApproval(event.target.checked)}
            >
              需要另一人审批
            </Checkbox>
            {requireApproval ? (
              <Select
                aria-label="任务审批人"
                placeholder="选择另一名有权人员"
                value={approverId}
                options={(users.data?.items ?? [])
                  .filter(
                    (item) =>
                      item.id !== principal.principal_id &&
                      item.status === "active" &&
                      item.membership_status === "active",
                  )
                  .map((item) => ({ value: item.id, label: item.display_name }))}
                onChange={setApproverId}
              />
            ) : null}
            {users.isError && requireApproval ? (
              <Alert type="error" title={users.error.message} />
            ) : null}
            <Input
              aria-label="发起原因"
              placeholder="记录发起原因"
              maxLength={512}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
            <Button
              type="primary"
              disabled={!canCreate || create.isPending || create.isError}
              loading={create.isPending}
              onClick={submitTask}
            >
              提交任务请求
            </Button>
            {create.isError ? <Alert type="error" title={create.error.message} /> : null}
            {create.isError && create.variables ? (
              <>
                <Button onClick={() => create.mutate(create.variables)}>使用原请求键重试</Button>
                <Button onClick={() => create.reset()}>修改后发起新请求</Button>
              </>
            ) : null}
            {create.isSuccess ? (
              <Alert type="info" title="任务请求已保存；请查看下方递送和执行状态" />
            ) : null}
          </Space>
        </Card>
        <Card title="任务状态与执行链">
          <Space orientation="vertical" className="form-stack">
            {tasks.isError ? <Alert type="error" title={tasks.error.message} /> : null}
            <Select
              aria-label="查看正式任务"
              showSearch={{ optionFilterProp: "label" }}
              placeholder="选择可见任务"
              value={taskId}
              options={(tasks.data?.pages.flatMap((page) => page.items) ?? []).map((item) => ({
                value: item.id,
                label: `${item.business_key} · ${item.goal}`,
              }))}
              onChange={chooseTask}
            />
            <Text type="secondary">
              已加载 {tasks.data?.pages.reduce((count, page) => count + page.items.length, 0) ?? 0}/{" "}
              {tasks.data?.pages[0]?.total ?? "未知"} 条可见任务，搜索范围为已加载记录。
            </Text>
            {tasks.hasNextPage ? (
              <Button loading={tasks.isFetchingNextPage} onClick={() => void tasks.fetchNextPage()}>
                加载更多可见任务
              </Button>
            ) : null}
            <Space.Compact style={{ width: "100%" }}>
              <Input
                aria-label="按 ID 查找任务"
                placeholder="或输入已知任务 ID"
                value={taskLookup}
                onChange={(event) => setTaskLookup(event.target.value)}
              />
              <Button
                disabled={
                  !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
                    taskLookup.trim(),
                  )
                }
                onClick={() => chooseTask(taskLookup.trim())}
              >
                按 ID 查询
              </Button>
            </Space.Compact>
            <Button
              onClick={() => {
                void queryClient.invalidateQueries({ queryKey: ["tasks", tenantId] });
                void queryClient.invalidateQueries({ queryKey: ["task", tenantId, taskId] });
                void queryClient.invalidateQueries({
                  queryKey: ["task-execution", tenantId, taskId],
                });
                void queryClient.invalidateQueries({
                  queryKey: ["task-timeline", tenantId, taskId],
                });
              }}
            >
              刷新真实状态
            </Button>
            {task.isError ? <Alert type="error" title={task.error.message} /> : null}
            {task.data ? (
              <Descriptions size="small" column={1}>
                <Descriptions.Item label="任务 ID">{task.data.id}</Descriptions.Item>
                <Descriptions.Item label="递送">{task.data.dispatch_status}</Descriptions.Item>
                <Descriptions.Item label="持久化执行状态">
                  {task.data.execution?.state ?? "尚无可核验执行引用"}
                </Descriptions.Item>
                <Descriptions.Item label="同步状态">
                  {task.data.execution?.sync_status ?? "未知"}
                </Descriptions.Item>
                <Descriptions.Item label="观测时间">
                  {task.data.execution?.observed_at ?? "尚未观测"}
                </Descriptions.Item>
                <Descriptions.Item label="Workflow ID">
                  {task.data.execution?.workflow_id ?? "尚未启动"}
                </Descriptions.Item>
              </Descriptions>
            ) : null}
            {execution.isError ? <Alert type="error" title={execution.error.message} /> : null}
            {execution.data ? (
              <Descriptions size="small" column={1}>
                <Descriptions.Item label="实时 Workflow 阶段">
                  {execution.data.query_status === "available"
                    ? execution.data.live_phase
                    : execution.data.query_status === "closed"
                      ? "原 Run 已关闭，不再查询"
                      : "实时查询不可用；持久化状态不代表当前等待阶段"}
                </Descriptions.Item>
                <Descriptions.Item label="实时查询来源">Temporal Query（只读）</Descriptions.Item>
                <Descriptions.Item label="实时查询时间">
                  {execution.data.query_observed_at ?? "未执行实时查询"}
                </Descriptions.Item>
              </Descriptions>
            ) : null}
            {execution.data ? (
              <List
                header="真实 Run 链"
                dataSource={execution.data.runs}
                renderItem={(run) => (
                  <List.Item>
                    <Text>
                      第 {run.run_generation} 代 · {run.run_id} ·{" "}
                      {run.close_status ?? "关闭状态尚未核验"}
                    </Text>
                  </List.Item>
                )}
              />
            ) : null}
            {taskId ? (
              <section aria-label="任务真实时间线">
                {timeline.isError ? <Alert type="error" title={timeline.error.message} /> : null}
                <List
                  header="真实执行时间线（按执行链序号）"
                  loading={timeline.isPending}
                  dataSource={timeline.data?.pages.flatMap((item) => item.items) ?? []}
                  renderItem={(event) => (
                    <List.Item key={event.id}>
                      <Text>
                        #{event.chain_sequence} · {event.event_type} · 第 {event.run_generation} 代
                        · {event.occurred_at} · {event.source}
                      </Text>
                    </List.Item>
                  )}
                />
                {timeline.hasNextPage ? (
                  <Button
                    loading={timeline.isFetchingNextPage}
                    onClick={() => void timeline.fetchNextPage()}
                  >
                    加载后续时间线
                  </Button>
                ) : null}
              </section>
            ) : null}
            {task.data?.execution && !terminalStates.has(task.data.execution.state) ? (
              <>
                <Input
                  aria-label="取消原因"
                  maxLength={512}
                  placeholder="说明取消原因"
                  value={cancelReason}
                  onChange={(event) => setCancelReason(event.target.value)}
                />
                <Button
                  danger
                  loading={cancel.isPending}
                  disabled={!cancelReason.trim() || !!cancelCommandId}
                  onClick={() => {
                    const commandId = crypto.randomUUID();
                    setCancelCommandId(commandId);
                    cancel.mutate({
                      taskId: task.data.id,
                      expectedProjectionVersion: task.data.execution?.chain_sequence ?? 0,
                      reason: cancelReason.trim(),
                      commandId,
                    });
                  }}
                >
                  请求取消任务
                </Button>
                {cancel.isError && cancel.variables ? (
                  <Button onClick={() => cancel.mutate(cancel.variables)}>
                    使用原命令 ID 重试取消
                  </Button>
                ) : null}
              </>
            ) : null}
            {cancel.isError ? <Alert type="error" title={cancel.error.message} /> : null}
            {cancelReceipt.data ? (
              <Alert
                type="info"
                title={`取消命令：${cancelReceipt.data.phase} · ${cancelReceipt.data.result_code ?? "等待处理"}`}
              />
            ) : null}
          </Space>
        </Card>
      </div>
      {!task.isError && taskId && task.data?.id === taskId ? (
        <TaskModelCalls key={`${tenantId}:${taskId}`} tenantId={tenantId} taskId={taskId} />
      ) : null}
      {task.data?.deliverables.length ? (
        <Card title="交付物与来源证据">
          <List
            dataSource={task.data.deliverables}
            renderItem={(item) => (
              <List.Item
                actions={[
                  <Button key="evidence" onClick={() => setSelectedEvidenceId(item.evidence_id)}>
                    查看证据
                  </Button>,
                  <Button
                    key="download"
                    disabled={item.delivery_status !== "delivered"}
                    onClick={() => download.mutate(item)}
                  >
                    下载并核验字节
                  </Button>,
                ]}
              >
                <List.Item.Meta
                  title={`成果 ${item.artifact_id} · 版本 ${item.artifact_version}`}
                  description={`${item.delivery_status} · SHA-256 ${item.checksum} · Evidence ${item.evidence_id}`}
                />
              </List.Item>
            )}
          />
          {download.isError ? <Alert type="error" title={download.error.message} /> : null}
          {download.isSuccess ? (
            <Alert type="success" title={`下载字节和交付摘要一致：${download.data}`} />
          ) : null}
          {evidence.isError ? <Alert type="error" title={evidence.error.message} /> : null}
          {evidence.data ? (
            <Alert
              type={evidenceMatches ? "success" : "error"}
              title={
                evidenceMatches
                  ? "Evidence 与交付摘要及核验状态一致"
                  : "Evidence 与任务交付引用不一致"
              }
            />
          ) : null}
          {evidence.data ? (
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="Evidence ID">{evidence.data.id}</Descriptions.Item>
              <Descriptions.Item label="来源">
                {evidence.data.source_kind} · {evidence.data.source}
              </Descriptions.Item>
              <Descriptions.Item label="摘要">{evidence.data.checksum}</Descriptions.Item>
              <Descriptions.Item label="核验状态">
                {evidence.data.verification_status}
              </Descriptions.Item>
            </Descriptions>
          ) : null}
        </Card>
      ) : null}
    </section>
  );
}

import type { TaskView } from "@gridcrew/contracts";
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, List, Space, Typography } from "antd";
import { useState } from "react";

import { downloadArtifactVersion, getEvidence, getTaskExecution, getTaskTimeline } from "./api";
import { readSandboxTask, type SandboxAttempt } from "./sandboxTaskApi";
import { TaskModelCalls } from "./TaskModelCalls";

const terminal = new Set(["completed", "failed", "cancelled", "timed_out"]);
type Deliverable = TaskView["deliverables"][number];

export function SandboxTaskReadback({
  attempt,
  taskId,
  actions,
}: {
  attempt: SandboxAttempt;
  taskId: string;
  actions: string[];
}) {
  const [selectedEvidence, setSelectedEvidence] = useState<string>();
  const cache = [attempt.tenant, attempt.actor, attempt.release, taskId, attempt.key];
  const task = useQuery({
    queryKey: ["sandbox-task", ...cache],
    queryFn: () => readSandboxTask(attempt, taskId),
    retry: false,
    gcTime: 0,
    refetchInterval: (q) =>
      q.state.error || terminal.has(q.state.data?.execution?.state ?? "") ? false : 2_000,
  });
  const current = !task.isError && task.data?.id === taskId ? task.data : undefined;
  const active = Boolean(current && !terminal.has(current.execution?.state ?? ""));
  const execution = useQuery({
    queryKey: ["sandbox-task-execution", ...cache],
    queryFn: async () => {
      const value = await getTaskExecution(taskId);
      if (value.task_id !== taskId) throw new Error("执行链与原单次测试任务不一致");
      return value;
    },
    enabled: Boolean(current?.execution),
    retry: false,
    gcTime: 0,
    refetchInterval: active ? 5_000 : false,
  });
  const timeline = useInfiniteQuery({
    queryKey: ["sandbox-task-timeline", ...cache, current?.execution?.chain_sequence],
    queryFn: async ({ pageParam }) => {
      const value = await getTaskTimeline(taskId, pageParam);
      if (value.items.some((v) => v.task_id !== taskId))
        throw new Error("时间线与原单次测试任务不一致");
      return value;
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    enabled: Boolean(current),
    retry: false,
    gcTime: 0,
    refetchInterval: active ? 2_000 : false,
  });
  const selected = current?.deliverables.find((v) => v.evidence_id === selectedEvidence);
  const evidence = useQuery({
    queryKey: ["sandbox-task-evidence", ...cache, selectedEvidence],
    queryFn: async () => {
      const value = await getEvidence(selectedEvidence ?? "");
      if (
        value.id !== selected?.evidence_id ||
        value.checksum !== selected.checksum ||
        value.verification_status !== "verified"
      )
        throw new Error("Evidence 与任务交付引用、摘要或核验状态不一致");
      return value;
    },
    enabled: Boolean(selected) && actions.includes("evidence:read"),
    retry: false,
    gcTime: 0,
  });
  const download = useMutation({
    retry: false,
    mutationFn: async (item: Deliverable) => {
      const result = await downloadArtifactVersion(item.artifact_id, item.artifact_version);
      const hash = await crypto.subtle.digest("SHA-256", await result.blob.arrayBuffer());
      const checksum = Array.from(new Uint8Array(hash), (b) =>
        b.toString(16).padStart(2, "0"),
      ).join("");
      if (checksum !== item.checksum || result.checksum !== item.checksum)
        throw new Error("下载字节、服务端摘要与交付摘要不一致");
      const url = URL.createObjectURL(result.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = result.filename;
      link.click();
      URL.revokeObjectURL(url);
      return checksum;
    },
  });
  return (
    <Card title="单次沙箱任务回读" size="small">
      <Space orientation="vertical" className="form-stack">
        <Typography.Text copyable>任务 ID：{taskId}</Typography.Text>
        <Button
          loading={task.isFetching}
          onClick={() => {
            void task.refetch();
            if (current?.execution) void execution.refetch();
            if (current) void timeline.refetch();
          }}
        >
          刷新单次任务状态
        </Button>
        {task.isError ? (
          <Alert type="error" title="原任务当前不可读取" description={task.error.message} />
        ) : null}
        {current ? (
          <>
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="递送状态">{current.dispatch_status}</Descriptions.Item>
              <Descriptions.Item label="持久化执行状态">
                {current.execution?.state ?? "尚未观测到执行"}
              </Descriptions.Item>
              <Descriptions.Item label="执行详情码">
                {current.execution?.detail_code ?? "尚无详情"}
              </Descriptions.Item>
              <Descriptions.Item label="同步状态">
                {current.execution?.sync_status ?? "未知"}
              </Descriptions.Item>
              <Descriptions.Item label="观测时间">
                {current.execution?.observed_at ?? "尚未观测"}
              </Descriptions.Item>
              <Descriptions.Item label="Workflow ID">
                {current.execution?.workflow_id ?? "尚未启动"}
              </Descriptions.Item>
            </Descriptions>
            {execution.isError ? (
              <Alert
                type="error"
                title="原生执行链读取失败"
                description={execution.error.message}
              />
            ) : null}
            {!execution.isError && execution.data && current.execution ? (
              <>
                <Typography.Text>
                  Temporal Query：
                  {execution.data.query_status === "available"
                    ? execution.data.live_phase
                    : execution.data.query_status === "closed"
                      ? "原 Run 已关闭"
                      : "实时状态未知"}
                </Typography.Text>
                <List
                  header="真实 Run 链"
                  dataSource={execution.data.runs}
                  renderItem={(v) => (
                    <List.Item key={v.run_id}>
                      第 {v.run_generation} 代 · {v.run_id} · {v.close_status ?? "运行中"}
                    </List.Item>
                  )}
                />
              </>
            ) : null}
            {timeline.isError ? (
              <Alert
                type="error"
                title="原任务时间线读取失败"
                description={timeline.error.message}
              />
            ) : (
              <List
                header="真实执行时间线"
                dataSource={timeline.data?.pages.flatMap((v) => v.items) ?? []}
                renderItem={(v) => (
                  <List.Item key={v.id}>
                    #{v.chain_sequence} · {v.event_type} · {v.occurred_at} · {v.source}
                  </List.Item>
                )}
              />
            )}
            {!timeline.isError && timeline.hasNextPage ? (
              <Button
                loading={timeline.isFetchingNextPage}
                onClick={() => void timeline.fetchNextPage()}
              >
                加载后续时间线
              </Button>
            ) : null}
            <TaskModelCalls
              key={`${attempt.actor}:${taskId}`}
              tenantId={attempt.tenant}
              taskId={taskId}
            />
            <List
              header="交付物与来源证据"
              dataSource={current.deliverables}
              locale={{ emptyText: "尚无可核验交付物" }}
              renderItem={(v) => (
                <List.Item
                  key={`${v.artifact_id}:${v.artifact_version}`}
                  actions={[
                    <Button
                      key="evidence"
                      disabled={!actions.includes("evidence:read")}
                      onClick={() => setSelectedEvidence(v.evidence_id)}
                    >
                      查看证据
                    </Button>,
                    <Button
                      key="download"
                      disabled={
                        !actions.includes("artifact:download") || v.delivery_status !== "delivered"
                      }
                      onClick={() => download.mutate(v)}
                    >
                      下载并核验字节
                    </Button>,
                  ]}
                >
                  <List.Item.Meta
                    title={`成果 ${v.artifact_id} · 版本 ${v.artifact_version}`}
                    description={`${v.delivery_status} · SHA-256 ${v.checksum} · Evidence ${v.evidence_id}`}
                  />
                </List.Item>
              )}
            />
            {download.isError ? <Alert type="error" title={download.error.message} /> : null}
            {download.isSuccess ? (
              <Alert type="success" title={`下载字节与交付摘要一致：${download.data}`} />
            ) : null}
            {evidence.isError ? <Alert type="error" title={evidence.error.message} /> : null}
            {!evidence.isError && evidence.data && selected ? (
              <Descriptions column={1} size="small">
                <Descriptions.Item label="Evidence ID">{evidence.data.id}</Descriptions.Item>
                <Descriptions.Item label="来源">
                  {evidence.data.source_kind} · {evidence.data.source}
                </Descriptions.Item>
                <Descriptions.Item label="摘要">{evidence.data.checksum}</Descriptions.Item>
              </Descriptions>
            ) : null}
          </>
        ) : null}
      </Space>
    </Card>
  );
}

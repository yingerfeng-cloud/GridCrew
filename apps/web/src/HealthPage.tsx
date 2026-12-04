import type {
  DependencyName,
  DependencyStatus,
  ServiceStatus,
  SmokeWorkflowResult,
} from "@gridcrew/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Empty, Skeleton, Space, Tag, Typography } from "antd";
import { useState } from "react";

import webPackage from "../package.json";
import {
  GridCrewApiError,
  getCurrentPrincipal,
  getHealth,
  getSystemInfo,
  runTemporalSmoke,
} from "./api";

const { Paragraph, Text, Title } = Typography;
const RECENT_SMOKE_KEY = "gridcrew.recent-smoke-result";

const dependencyLabels: Record<DependencyName, string> = {
  api: "API",
  postgresql: "PostgreSQL",
  temporal: "Temporal",
  s3: "S3 对象存储",
  otel: "OpenTelemetry",
  worker_agent: "Agent Worker",
  worker_tool: "Tool Worker",
  worker_artifact: "Artifact Worker",
};

const statusLabels: Record<ServiceStatus, string> = {
  ok: "正常",
  degraded: "部分可用",
  unavailable: "不可用",
  disabled: "已关闭",
  unknown: "未知",
};

function statusColor(status: ServiceStatus): string {
  if (status === "ok") return "success";
  if (status === "degraded") return "warning";
  if (status === "disabled" || status === "unknown") return "default";
  return "error";
}

function StatusTag({ status }: { status: ServiceStatus }) {
  return <Tag color={statusColor(status)}>{statusLabels[status]}</Tag>;
}

function readRecentSmoke(): SmokeWorkflowResult | null {
  try {
    const stored = window.localStorage.getItem(RECENT_SMOKE_KEY);
    if (!stored) return null;
    const parsed = JSON.parse(stored) as Partial<SmokeWorkflowResult>;
    return parsed.workflow_id && parsed.run_id ? (parsed as SmokeWorkflowResult) : null;
  } catch {
    return null;
  }
}

function DependencyCard({ dependency }: { dependency: DependencyStatus }) {
  return (
    <Card className="dependency-card" size="small">
      <div className="dependency-card__topline">
        <Text strong>{dependencyLabels[dependency.name]}</Text>
        <StatusTag status={dependency.status} />
      </div>
      <Text type="secondary">
        {dependency.latency_ms === null ? "由平台探针实时确认" : `${dependency.latency_ms} ms`}
      </Text>
      {dependency.message ? <Paragraph type="secondary">{dependency.message}</Paragraph> : null}
    </Card>
  );
}

function errorDescription(error: Error | null): string {
  if (error instanceof GridCrewApiError) {
    return `${error.message} · ${error.code}${error.correlationId ? ` · ${error.correlationId}` : ""}`;
  }
  return error?.message ?? "无法连接 GridCrew API";
}

export function HealthPage() {
  const [recentSmoke, setRecentSmoke] = useState<SmokeWorkflowResult | null>(readRecentSmoke);
  const health = useQuery({ queryKey: ["health"], queryFn: getHealth, refetchInterval: 15_000 });
  const principal = useQuery({ queryKey: ["current-principal"], queryFn: getCurrentPrincipal });
  const systemInfo = useQuery({ queryKey: ["system-info"], queryFn: getSystemInfo });
  const smoke = useMutation({
    mutationFn: () => runTemporalSmoke({ fail_tool_attempts: 1 }, principal.data?.csrf_token),
    onSuccess: (result) => {
      window.localStorage.setItem(RECENT_SMOKE_KEY, JSON.stringify(result));
      setRecentSmoke(result);
      void health.refetch();
    },
  });

  return (
    <main id="main-content" className="health-page">
      <section className="health-hero" aria-labelledby="health-title">
        <div>
          <Text className="eyebrow">M0 PLATFORM FOUNDATION</Text>
          <Title id="health-title" level={1}>
            平台健康工作台
          </Title>
          <Paragraph>
            查看 GridCrew API、可靠执行内核、数据与观测组件的实时状态，并验证最小跨 Worker 链路。
          </Paragraph>
        </div>
        <Space wrap>
          <Button onClick={() => void health.refetch()} loading={health.isFetching}>
            刷新状态
          </Button>
          <Button
            type="primary"
            onClick={() => smoke.mutate()}
            loading={smoke.isPending}
            disabled={!principal.data || systemInfo.data?.smoke_endpoint_enabled === false}
          >
            运行平台烟雾测试
          </Button>
        </Space>
      </section>

      {health.isLoading ? (
        <Card aria-label="正在加载平台状态">
          <Skeleton active paragraph={{ rows: 5 }} />
        </Card>
      ) : null}

      {health.isError ? (
        <Alert
          type="error"
          showIcon
          title="平台状态加载失败"
          description={errorDescription(health.error)}
          action={<Button onClick={() => void health.refetch()}>重试</Button>}
        />
      ) : null}

      {health.data ? (
        <section aria-labelledby="dependency-heading">
          <div className="section-heading">
            <div>
              <Title id="dependency-heading" level={2}>
                实时依赖
              </Title>
              <Text type="secondary">本页不使用静态健康数据，所有状态均来自 API 探针。</Text>
            </div>
            <StatusTag status={health.data.status} />
          </div>
          <div className="dependency-grid">
            <DependencyCard
              dependency={{
                name: "api",
                status: health.data.status,
                latency_ms: null,
                message: `API ${health.data.version}`,
              }}
            />
            {(health.data.dependencies ?? []).map((dependency) => (
              <DependencyCard key={dependency.name} dependency={dependency} />
            ))}
          </div>
          <Card className="request-context" size="small">
            <Text type="secondary">本次状态请求</Text>
            <code>correlation_id: {health.data.correlation_id}</code>
            <code>trace_id: {health.data.trace_id}</code>
          </Card>
        </section>
      ) : null}

      <section aria-labelledby="smoke-heading">
        <div className="section-heading">
          <div>
            <Title id="smoke-heading" level={2}>
              最近一次烟雾测试
            </Title>
            <Text type="secondary">
              API → Temporal → Tool Worker → Artifact Worker 的真实回执。
            </Text>
          </div>
        </div>
        {smoke.isError ? (
          <Alert
            type="error"
            showIcon
            title="烟雾测试失败"
            description={errorDescription(smoke.error)}
          />
        ) : null}
        {recentSmoke ? (
          <Card>
            <Descriptions column={{ xs: 1, sm: 2 }} size="small">
              <Descriptions.Item label="Workflow ID">{recentSmoke.workflow_id}</Descriptions.Item>
              <Descriptions.Item label="Run ID">{recentSmoke.run_id}</Descriptions.Item>
              <Descriptions.Item label="Tool Activity attempts">
                {recentSmoke.tool_activity_attempt}
              </Descriptions.Item>
              <Descriptions.Item label="PostgreSQL">
                {recentSmoke.database_status}
              </Descriptions.Item>
              <Descriptions.Item label="对象存储">
                {recentSmoke.object_store_status}
              </Descriptions.Item>
              <Descriptions.Item label="Checksum">
                {recentSmoke.checksum_verified ? "已验证" : "未通过"}
              </Descriptions.Item>
              <Descriptions.Item label="correlation_id">
                {recentSmoke.correlation_id}
              </Descriptions.Item>
              <Descriptions.Item label="trace_id">{recentSmoke.trace_id}</Descriptions.Item>
            </Descriptions>
          </Card>
        ) : (
          <Card>
            <Empty description="尚未在此浏览器运行烟雾测试" />
          </Card>
        )}
      </section>

      <footer className="version-strip">
        <Text>Web {webPackage.version}</Text>
        <Text>API {systemInfo.data?.release ?? "—"}</Text>
        <Text>环境 {systemInfo.data?.environment ?? "—"}</Text>
      </footer>
    </main>
  );
}

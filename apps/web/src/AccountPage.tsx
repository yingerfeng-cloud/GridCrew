import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Select, Skeleton, Space, Typography } from "antd";

import { GridCrewApiError, getCurrentPrincipal, loginUrl, logout, selectTenant } from "./api";
import { PlatformWorkspace } from "./PlatformWorkspace";

const { Paragraph, Text, Title } = Typography;

export function AccountPage() {
  const queryClient = useQueryClient();
  const principal = useQuery({ queryKey: ["current-principal"], queryFn: getCurrentPrincipal });
  const chooseTenant = useMutation({
    mutationFn: (tenantId: string) => {
      if (!principal.data) throw new Error("Missing authenticated principal");
      return selectTenant({ tenant_id: tenantId }, principal.data.csrf_token);
    },
    onSuccess: (value) => queryClient.setQueryData(["current-principal"], value),
  });
  const endSession = useMutation({
    mutationFn: () => {
      if (!principal.data) throw new Error("Missing authenticated principal");
      return logout(principal.data.csrf_token);
    },
    onSuccess: (result) => {
      queryClient.removeQueries({ queryKey: ["current-principal"] });
      window.location.assign(result.idp_logout_url ?? "/account");
    },
  });

  if (principal.isLoading) {
    return (
      <main id="main-content" className="account-page">
        <Card aria-label="正在确认登录状态">
          <Skeleton active paragraph={{ rows: 4 }} />
        </Card>
      </main>
    );
  }

  if (principal.error instanceof GridCrewApiError && principal.error.code === "GC-AUTH-REQUIRED") {
    return (
      <main id="main-content" className="account-page">
        <Card className="account-card">
          <Text className="eyebrow">M1 IDENTITY BOUNDARY</Text>
          <Title level={1}>进入 GridCrew</Title>
          <Paragraph>使用组织身份登录。浏览器不会保存 OIDC Token。</Paragraph>
          <Button type="primary" size="large" onClick={() => window.location.assign(loginUrl())}>
            使用组织身份登录
          </Button>
        </Card>
      </main>
    );
  }

  if (principal.isError || !principal.data) {
    return (
      <main id="main-content" className="account-page">
        <Alert
          type="error"
          showIcon
          title="身份状态加载失败"
          description={principal.error?.message ?? "GridCrew API 不可用"}
          action={<Button onClick={() => void principal.refetch()}>重试</Button>}
        />
      </main>
    );
  }

  return (
    <main id="main-content" className="platform-page">
      <Card className="account-card">
        <Text className="eyebrow">AUTHENTICATED PRINCIPAL</Text>
        <Title level={1}>{principal.data.display_name}</Title>
        <Paragraph type="secondary">
          {principal.data.actor_type} · {principal.data.principal_id}
        </Paragraph>
        <Space orientation="vertical" size="large" className="account-controls">
          <label htmlFor="tenant-select">
            <Text strong>当前租户</Text>
          </label>
          <Select
            id="tenant-select"
            aria-label="当前租户"
            value={principal.data.selected_tenant_id ?? undefined}
            placeholder="选择租户"
            options={principal.data.tenants.map((tenant) => ({
              value: tenant.tenant_id,
              label: tenant.name,
            }))}
            onChange={(tenantId) => chooseTenant.mutate(tenantId)}
            loading={chooseTenant.isPending}
          />
          {chooseTenant.isError ? (
            <Alert type="error" title="租户切换失败" description={chooseTenant.error.message} />
          ) : null}
          <Button danger onClick={() => endSession.mutate()} loading={endSession.isPending}>
            退出登录
          </Button>
        </Space>
      </Card>
      <PlatformWorkspace principal={principal.data} />
    </main>
  );
}

import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useState } from "react";

import { loadAssemblyEmployee, loadEmployeeActiveRelease, type Employee } from "./assemblyApi";

function status(value: Employee["status"]) {
  return value === "active" ? "启用" : "停用";
}

function ActiveRelease({
  employee,
  principal,
  actions,
}: {
  employee: Employee;
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const readable = actions.includes("employee_release:read");
  const release = useQuery({
    queryKey: [
      "employee-active-release",
      employee.tenant_id,
      principal.principal_id,
      employee.id,
      employee.active_release_id,
    ],
    queryFn: () => loadEmployeeActiveRelease(employee),
    enabled: readable && Boolean(employee.active_release_id),
  });
  if (!employee.active_release_id) return <Alert type="info" title="尚未关联启用版本" />;
  if (!readable) return <Alert type="info" title="当前身份缺少员工版本读取权限" />;
  if (release.isError)
    return <Alert type="error" title="关联版本查询失败" description={release.error.message} />;
  if (!release.data) return <Typography.Text>正在查询关联版本</Typography.Text>;
  return (
    <Descriptions column={1} title="关联启用版本">
      <Descriptions.Item label="版本">{release.data.release_version}</Descriptions.Item>
      <Descriptions.Item label="来源">
        {release.data.source_kind === "acceptance_import" ? "M2 验收导入" : "员工装配"}
      </Descriptions.Item>
      <Descriptions.Item label="撤销状态">
        {release.data.status === "revoked" ? "已撤销" : "未撤销"}
      </Descriptions.Item>
      <Descriptions.Item label="版本摘要">
        <Typography.Text copyable>{release.data.checksum}</Typography.Text>
      </Descriptions.Item>
      <Descriptions.Item label="业务执行资格">
        由任务创建时的服务端权限、发布及空间激活门禁判定
      </Descriptions.Item>
    </Descriptions>
  );
}

export function EmployeeRoster({
  principal,
  actions,
  employees,
  loading,
  error,
  selectedId,
  locked,
  onSelect,
  onRefresh,
}: {
  principal: CurrentPrincipal;
  actions: string[];
  employees: Employee[];
  loading: boolean;
  error?: Error | null;
  selectedId?: string;
  locked: boolean;
  onSelect: (id: string) => void;
  onRefresh: () => void;
}) {
  const client = useQueryClient();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const tenant = principal.selected_tenant_id;
  const readable = Boolean(tenant) && actions.includes("digital_employee:read");
  const visible = readable && !error ? employees.filter((v) => v.tenant_id === tenant) : [];
  const selected = visible.some((v) => v.id === selectedId);
  const detail = useQuery({
    queryKey: ["assembly-employee-detail", tenant, principal.principal_id, selectedId],
    queryFn: () => loadAssemblyEmployee(selectedId ?? "", tenant ?? ""),
    enabled: readable && selected,
  });
  const current = readable && selected && !detail.isError ? detail.data : undefined;
  const term = search.trim().toLocaleLowerCase();
  const rows = visible.filter(
    (v) =>
      (filter === "all" || v.status === filter) &&
      `${v.display_name} ${v.business_key}`.toLocaleLowerCase().includes(term),
  );
  return (
    <Card title="员工花名册" className="assembly-editor">
      {!readable ? (
        <Alert type="info" title="当前身份缺少员工读取权限" />
      ) : (
        <>
          <Space wrap className="roster-tools">
            <Input
              aria-label="搜索员工名称或工号"
              placeholder="搜索名称或工号"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              allowClear
            />
            <Select
              aria-label="员工状态筛选"
              value={filter}
              onChange={setFilter}
              options={[
                { value: "all", label: "全部状态" },
                { value: "active", label: "启用" },
                { value: "disabled", label: "停用" },
              ]}
            />
            <Button
              onClick={() => {
                onRefresh();
                if (selected) void detail.refetch();
                void client.invalidateQueries({
                  queryKey: ["employee-active-release", tenant, principal.principal_id],
                });
              }}
              disabled={locked}
            >
              刷新花名册与档案
            </Button>
            <Typography.Text type="secondary">
              当前可读范围内 {visible.length} 名员工
            </Typography.Text>
          </Space>
          {error ? (
            <Alert type="error" title="员工列表载入失败" description={error.message} />
          ) : (
            <Table<Employee>
              rowKey="id"
              size="small"
              loading={loading}
              dataSource={rows}
              pagination={{ pageSize: 8, showSizeChanger: false, hideOnSinglePage: true }}
              scroll={{ x: 650 }}
              locale={{
                emptyText: term || filter !== "all" ? "没有符合条件的员工" : "当前范围内还没有员工",
              }}
              columns={[
                {
                  title: "员工",
                  key: "name",
                  render: (_, v) => (
                    <Space orientation="vertical" size={0}>
                      <Typography.Text strong>{v.display_name}</Typography.Text>
                      <Typography.Text type="secondary">{v.business_key}</Typography.Text>
                    </Space>
                  ),
                },
                {
                  title: "状态",
                  key: "status",
                  render: (_, v) => (
                    <Tag color={v.status === "active" ? "blue" : "default"}>{status(v.status)}</Tag>
                  ),
                },
                {
                  title: "关联启用版本",
                  key: "release",
                  render: (_, v) => (v.active_release_id ? "已关联，详情中核对" : "尚未关联"),
                },
                {
                  title: "操作",
                  key: "open",
                  render: (_, v) => (
                    <Button
                      aria-label={`查看员工 ${v.business_key}`}
                      disabled={locked}
                      onClick={() => onSelect(v.id)}
                    >
                      查看档案
                    </Button>
                  ),
                },
              ]}
            />
          )}
          {selected && detail.isLoading ? (
            <Typography.Paragraph>正在查询员工档案</Typography.Paragraph>
          ) : null}
          {selected && detail.isError ? (
            <Alert type="error" title="员工档案查询失败" description={detail.error.message} />
          ) : null}
          {current ? (
            <section aria-label="员工档案" className="roster-detail">
              <Descriptions title={current.display_name} column={1}>
                <Descriptions.Item label="工号">{current.business_key}</Descriptions.Item>
                <Descriptions.Item label="员工状态">{status(current.status)}</Descriptions.Item>
                <Descriptions.Item label="档案修订">{current.version}</Descriptions.Item>
                <Descriptions.Item label="组织标识">{current.organization_id}</Descriptions.Item>
                <Descriptions.Item label="岗位标识">{current.position_id}</Descriptions.Item>
                <Descriptions.Item label="责任人标识">
                  {current.owner_principal_id}
                </Descriptions.Item>
                <Descriptions.Item label="独立身份标识">{current.principal_id}</Descriptions.Item>
              </Descriptions>
              <ActiveRelease
                key={current.id}
                employee={current}
                principal={principal}
                actions={actions}
              />
            </section>
          ) : null}
        </>
      )}
    </Card>
  );
}

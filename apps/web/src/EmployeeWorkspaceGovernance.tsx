import type { CurrentPrincipal } from "@gridcrew/contracts";
import { Alert, Button, Card, Checkbox, Input, List, Select, Space, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CandidateHistoryView } from "./assemblyApi";
import { GridCrewApiError } from "./api";
import {
  employeeGovernanceCommand,
  loadEmployeeGovernance,
  submitEmployeeGovernance,
  type ActivationReceipt,
  type GovernanceAction,
  type GovernanceCommand,
  type GovernanceContext,
} from "./employeeActivationApi";

type Props = {
  employeeId: string;
  organizationId: string;
  principal: CurrentPrincipal;
  actions: string[];
  selected?: CandidateHistoryView;
  versions: CandidateHistoryView[];
  onCommitted?: () => void;
};
const labels: Record<GovernanceAction, string> = {
  activate: "激活到所选空间",
  rollout: "按所选空间灰度切换",
  rollback: "回滚所选空间",
  disable: "停用员工",
  revoke: "撤销所选版本",
};

function GovernanceBody({
  employeeId,
  organizationId,
  principal,
  actions,
  selected,
  versions,
  onCommitted,
}: Props) {
  const [data, setData] = useState<GovernanceContext>();
  const [spaces, setSpaces] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [makeDefault, setMakeDefault] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [receipt, setReceipt] = useState<ActivationReceipt>();
  const [frozen, setFrozen] = useState<GovernanceCommand>();
  const epoch = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const cancel = useCallback(() => {
    epoch.current += 1;
    controller.current?.abort();
  }, []);
  const start = useCallback(() => {
    cancel();
    controller.current = new AbortController();
    return { version: epoch.current, signal: controller.current.signal };
  }, [cancel]);
  const read = useCallback(async () => {
    const { version, signal } = start();
    setBusy(true);
    setError(undefined);
    setData(undefined);
    setReceipt(undefined);
    setSpaces([]);
    try {
      const value = await loadEmployeeGovernance(employeeId, organizationId, principal, signal);
      if (version === epoch.current) setData(value);
    } catch (e) {
      if (version === epoch.current) setError(e instanceof Error ? e.message : "空间版本读取失败");
    } finally {
      if (version === epoch.current) setBusy(false);
    }
  }, [employeeId, organizationId, principal, start]);
  useEffect(() => {
    void read();
    const refresh = () => void read();
    window.addEventListener("focus", refresh);
    return () => {
      cancel();
      window.removeEventListener("focus", refresh);
    };
  }, [read, cancel]);
  const submit = async (
    action: GovernanceAction,
    original?: GovernanceCommand,
    stopEmployee = true,
  ) => {
    let command = original;
    try {
      if (!command) {
        if (!data) return;
        command = employeeGovernanceCommand(
          data,
          selected,
          action,
          spaces,
          makeDefault,
          reason,
          principal,
          crypto.randomUUID(),
          stopEmployee,
        );
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "请先核对操作内容");
      return;
    }
    const { version, signal } = start();
    setBusy(true);
    setError(undefined);
    setReceipt(undefined);
    setFrozen(command);
    try {
      const result = await submitEmployeeGovernance(command, principal, signal);
      if (version !== epoch.current) return;
      setReceipt(result);
      setFrozen(undefined);
      setSpaces([]);
      onCommitted?.();
      try {
        const current = await loadEmployeeGovernance(employeeId, organizationId, principal, signal);
        if (version === epoch.current) setData(current);
      } catch (e) {
        if (version === epoch.current) {
          setData(undefined);
          setError(
            `操作回执已确认，当前状态刷新失败：${e instanceof Error ? e.message : "请重新读取"}`,
          );
        }
      }
    } catch (e) {
      if (version === epoch.current) {
        setError(e instanceof Error ? e.message : "操作结果尚未确认");
        if (
          e instanceof GridCrewApiError &&
          [
            "GC-AUTHZ-DENIED",
            "GC-RESOURCE-NOT-FOUND",
            "GC-CONFLICT-VERSION",
            "GC-CONFLICT-IDEMPOTENCY",
            "GC-CONFLICT-RESOURCE",
            "GC-VALIDATION-MUTATION",
          ].includes(e.code)
        ) {
          setFrozen(undefined);
          setData(undefined);
        }
      }
    } finally {
      if (version === epoch.current) setBusy(false);
    }
  };
  const can = (action: GovernanceAction) => {
    const required = {
      activate: "employee_release:activate",
      rollout: "employee_release:activate",
      rollback: "employee_release:rollback",
      disable: "digital_employee:manage",
      revoke: "employee_release:revoke",
    }[action];
    return actions.includes(required);
  };
  const spaceName = (identity: string) =>
    data?.workspaces.find((w) => w.id === identity)?.name ?? `空间 ${identity.slice(0, 8)}`;
  const versionName = (identity: string | null) =>
    identity
      ? `版本 ${versions.find((v) => v.receipt.release_id === identity)?.receipt.snapshot.release_version ?? identity.slice(0, 8)}`
      : "未设置";
  const selectedRevoked =
    selected?.status === "revoked" ||
    (receipt?.action === "revoke" && receipt.release_id === selected?.receipt.release_id);
  const writable = (Object.keys(labels) as GovernanceAction[]).some(can);
  const positiveReady = Boolean(
    data &&
      data.employee.status === "active" &&
      selected?.publication_id &&
      selected.status === "executable" &&
      !selectedRevoked &&
      spaces.length &&
      reason.trim() &&
      actions.includes("workspace:update"),
  );
  return (
    <Card id={`employee-workspace-governance-${employeeId}`} title="入职与空间版本">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          选择明确的业务空间使用已发布版本。加入空间不会自动授予任务或资料权限；新任务仍须通过当前授权和版本资格校验。
        </Typography.Paragraph>
        <Button disabled={busy} onClick={() => void read()}>
          刷新空间版本
        </Button>
        {error ? (
          <Alert type="error" title="空间版本操作或读取未能确认" description={error} />
        ) : null}
        {receipt ? (
          <Alert
            type="success"
            title="操作已提交并核对实际回执"
            description={`${receipt.action === "disable" && !receipt.stop_employee ? "停用所选空间" : labels[receipt.action]} · 员工修订 ${receipt.employee_version} · 变更 ${receipt.transitions.length} 个空间${receipt.revocation_id ? " · 版本已撤销" : ""}`}
          />
        ) : null}
        {frozen ? (
          <Alert
            type="warning"
            title="保留原操作以核对结果"
            description={
              <Space orientation="vertical">
                <Typography.Text>
                  {frozen.action === "disable" &&
                  "stop_employee" in frozen.body &&
                  frozen.body.stop_employee === false
                    ? "停用所选空间"
                    : labels[frozen.action]}
                  。重试会核对原操作的实际结果。
                </Typography.Text>
                <Button disabled={busy} onClick={() => void submit(frozen.action, frozen)}>
                  重试原操作
                </Button>
              </Space>
            }
          />
        ) : null}
        {data ? (
          <>
            <Typography.Text>
              员工状态：{data.employee.status === "active" ? "启用" : "停用"} · 默认建议：
              {versionName(data.inventory.default_release_id)} · 当前修订{" "}
              {data.inventory.employee_version}
            </Typography.Text>
            <List
              size="small"
              dataSource={data.inventory.items}
              locale={{ emptyText: "当前可读范围内尚无空间版本映射" }}
              renderItem={(s) => (
                <List.Item>
                  {spaceName(s.workspace_id)} · {versionName(s.release_id)} ·{" "}
                  {s.enabled ? "映射启用" : "映射停用"} · 修订 {s.revision}
                </List.Item>
              )}
            />
            {selected ? (
              <Typography.Text>
                所选冻结版本：{selected.receipt.snapshot.release_version} ·{" "}
                {selected.status === "revoked"
                  ? "已撤销"
                  : selected.publication_id
                    ? "已发布"
                    : "尚未发布"}
              </Typography.Text>
            ) : (
              <Typography.Text>选择一个冻结候选版本后可配置激活、回滚或撤销。</Typography.Text>
            )}
            {writable ? (
              <>
                <label htmlFor="employee-governance-spaces">目标业务空间</label>
                <Select
                  id="employee-governance-spaces"
                  aria-label="目标业务空间"
                  mode="multiple"
                  showSearch={{ optionFilterProp: ["label", "value"] }}
                  value={spaces}
                  disabled={busy || Boolean(frozen)}
                  onChange={setSpaces}
                  options={[
                    ...data.workspaces.map((w) => ({ value: w.id, label: w.name })),
                    ...data.inventory.items
                      .filter((s) => !data.workspaces.some((w) => w.id === s.workspace_id))
                      .map((s) => ({
                        value: s.workspace_id,
                        label: `已有空间映射 ${s.workspace_id.slice(0, 8)}`,
                      })),
                  ]}
                />
                <Checkbox
                  checked={makeDefault}
                  disabled={busy || Boolean(frozen)}
                  onChange={(e) => setMakeDefault(e.target.checked)}
                >
                  同时设为员工默认建议版本
                </Checkbox>
                <label htmlFor="employee-governance-reason">操作理由</label>
                <Input.TextArea
                  id="employee-governance-reason"
                  aria-label="操作理由"
                  maxLength={512}
                  value={reason}
                  disabled={busy || Boolean(frozen)}
                  onChange={(e) => setReason(e.target.value)}
                />
                <Space wrap>
                  {(["activate", "rollout", "rollback"] as const).filter(can).map((action) => (
                    <Button
                      key={action}
                      disabled={busy || Boolean(frozen) || !positiveReady}
                      onClick={() => void submit(action)}
                    >
                      {labels[action]}
                    </Button>
                  ))}
                  {can("disable") ? (
                    <Button
                      danger
                      disabled={
                        busy ||
                        Boolean(frozen) ||
                        data.employee.status === "disabled" ||
                        !reason.trim()
                      }
                      onClick={() => void submit("disable")}
                    >
                      停用员工
                    </Button>
                  ) : null}
                  {can("disable") ? (
                    <Button
                      danger
                      disabled={
                        busy ||
                        Boolean(frozen) ||
                        !spaces.length ||
                        !reason.trim() ||
                        !actions.includes("workspace:update")
                      }
                      onClick={() => void submit("disable", undefined, false)}
                    >
                      停用所选空间
                    </Button>
                  ) : null}
                  {can("revoke") ? (
                    <Button
                      danger
                      disabled={
                        busy || Boolean(frozen) || !selected || selectedRevoked || !reason.trim()
                      }
                      onClick={() => void submit("revoke")}
                    >
                      撤销所选版本
                    </Button>
                  ) : null}
                </Space>
              </>
            ) : (
              <Typography.Text>当前身份仅可查看空间版本。</Typography.Text>
            )}
          </>
        ) : null}
      </Space>
    </Card>
  );
}

export function EmployeeWorkspaceGovernance(props: Props) {
  if (
    !props.principal.selected_tenant_id ||
    !props.actions.includes("digital_employee:read") ||
    !props.actions.includes("workspace:read")
  )
    return (
      <div id={`employee-workspace-governance-${props.employeeId}`}>
        <Alert type="info" title="当前身份缺少员工或空间读取权限" />
      </div>
    );
  const fence = JSON.stringify([
    props.employeeId,
    props.organizationId,
    props.principal.selected_tenant_id,
    props.principal.principal_id,
    props.selected?.receipt.release_id,
    props.selected?.receipt.checksum,
    props.selected?.status,
    props.selected?.publication_id,
    [...props.actions].sort(),
  ]);
  return <GovernanceBody key={fence} {...props} />;
}

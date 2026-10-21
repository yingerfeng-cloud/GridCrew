import type { CurrentPrincipal, TaskView } from "@gridcrew/contracts";
import { useInfiniteQuery, useIsFetching, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, Form, Input, Select, Space, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  getCurrentAuthorizationScope,
  getTask,
  GridCrewApiError,
  listArtifactVersions,
  listUsers,
} from "./api";
import {
  loadFormalResources,
  loadFormalTargets,
  submitFormalTask,
  targetKey,
  type FormalAttempt,
  type FormalTaskRequest,
  type InputReference,
} from "./formalTaskApi";

type Resources = Awaited<ReturnType<typeof loadFormalResources>>;

function InputVersion({
  label,
  artifacts,
  value,
  onChange,
  disabled,
  identity,
}: {
  label: string;
  artifacts: Resources["artifacts"];
  value: InputReference | undefined;
  onChange: (value: InputReference | undefined) => void;
  disabled: boolean;
  identity: string;
}) {
  const [artifactId, setArtifactId] = useState(value?.artifact_id);
  const versions = useQuery({
    queryKey: ["formal-input-versions", identity, artifactId],
    queryFn: () => listArtifactVersions(artifactId!),
    enabled: !!artifactId,
    refetchOnWindowFocus: "always",
  });
  const current =
    !versions.isFetching && !versions.isError
      ? versions.data?.items.filter(
          (v) =>
            v.storage_status === "available" &&
            v.size_bytes <= 65536 &&
            ["not_scanned", "clean"].includes(v.scan_status),
        )
      : [];
  useEffect(() => {
    if (
      value &&
      (versions.isError ||
        (versions.isSuccess &&
          !versions.data.items.some(
            (v) =>
              v.version === value.artifact_version &&
              v.checksum === value.checksum &&
              v.storage_status === "available" &&
              v.size_bytes <= 65536 &&
              ["not_scanned", "clean"].includes(v.scan_status),
          )))
    )
      onChange(undefined);
  }, [value, versions.isError, versions.isSuccess, versions.data, onChange]);
  return (
    <Space orientation="vertical" className="form-stack">
      <Select
        aria-label={`${label}成果`}
        placeholder={`选择${label}`}
        disabled={disabled}
        value={artifactId}
        options={artifacts.map((a) => ({ value: a.id, label: `${a.title} · ${a.business_key}` }))}
        onChange={(id) => {
          setArtifactId(id);
          onChange(undefined);
        }}
      />
      <Select
        aria-label={`${label}版本`}
        placeholder="明确选择可用版本"
        disabled={disabled || versions.isFetching}
        value={
          current?.some((v) => v.version === value?.artifact_version)
            ? value?.artifact_version
            : undefined
        }
        options={current?.map((v) => ({
          value: v.version,
          label: `版本 ${v.version} · ${v.checksum.slice(0, 12)}`,
        }))}
        onChange={(version) => {
          const selected = current?.find((v) => v.version === version);
          if (artifactId && selected)
            onChange({
              artifact_id: artifactId,
              artifact_version: version,
              checksum: selected.checksum,
            });
        }}
      />
      {versions.isError ? <Alert type="error" title={versions.error.message} /> : null}
    </Space>
  );
}

function FormBody({
  principal,
  onCreated,
}: {
  principal: CurrentPrincipal;
  onCreated: (task: TaskView) => void;
}) {
  const client = useQueryClient();
  const identity = `${principal.principal_id}:${principal.selected_tenant_id}`;
  const refresh = useCallback(() => {
    for (const queryKey of [
      ["authorization-scope", principal.selected_tenant_id],
      ["formal-resources", identity],
      ["formal-targets", identity],
      ["formal-input-versions", identity],
      ["formal-task-humans", identity],
      ["formal-created-task", identity],
    ])
      void client.invalidateQueries({ queryKey });
  }, [client, identity, principal.selected_tenant_id]);
  useEffect(() => {
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [selectedKey, setSelectedKey] = useState<string>();
  const [businessKey, setBusinessKey] = useState("");
  const [goal, setGoal] = useState("");
  const [reason, setReason] = useState("");
  const [round, setRound] = useState("");
  const [risk, setRisk] = useState<FormalTaskRequest["risk_level"]>("low");
  const [approval, setApproval] = useState(false);
  const [approver, setApprover] = useState<string>();
  const [escalation, setEscalation] = useState<string>();
  const [primary, setPrimary] = useState<InputReference>();
  const [sources, setSources] = useState<{ id: string; value?: InputReference }[]>([]);
  const [attempt, setAttempt] = useState<FormalAttempt>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [definite, setDefinite] = useState(false);
  const [createdId, setCreatedId] = useState<string>();
  const uncertain = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const authority = useQuery({
    queryKey: ["authorization-scope", principal.selected_tenant_id],
    queryFn: getCurrentAuthorizationScope,
    refetchOnWindowFocus: "always",
  });
  const allowed =
    authority.isSuccess &&
    !authority.isFetching &&
    authority.data.tenant_id === principal.selected_tenant_id &&
    [
      "task:create",
      "workspace:read",
      "digital_employee:read",
      "employee_release:read",
      "artifact:read",
      "artifact:download",
    ].every((a) => authority.data.action_candidates.includes(a));
  const policy = authority.data?.policy_versions.join(":") ?? "";
  const resources = useQuery({
    queryKey: ["formal-resources", identity, policy],
    queryFn: ({ signal }) => loadFormalResources(principal, signal),
    enabled: allowed,
    refetchOnWindowFocus: "always",
  });
  const workspace = resources.data?.workspaces.find((w) => w.id === workspaceId);
  const targets = useInfiniteQuery({
    queryKey: ["formal-targets", identity, policy, workspaceId],
    queryFn: ({ pageParam, signal }) => loadFormalTargets(principal, workspace!, pageParam, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (p) => p.next_cursor ?? undefined,
    enabled: allowed && !!workspace && !resources.isFetching && !resources.isError,
    refetchOnWindowFocus: "always",
  });
  const choices =
    !targets.isError && !targets.isFetching
      ? (targets.data?.pages.flatMap((p) => p.items) ?? [])
      : [];
  const selected = choices.find((t) => targetKey(t) === selectedKey);
  const artifacts =
    !resources.isError && !resources.isFetching
      ? (resources.data?.artifacts.filter(
          (a) =>
            a.workspace_id === workspaceId &&
            a.organization_id === workspace?.organization_id &&
            a.status === "active",
        ) ?? [])
      : [];
  const users = useQuery({
    queryKey: ["formal-task-humans", identity, policy],
    queryFn: listUsers,
    enabled: allowed && approval,
  });
  const actual = useQuery({
    queryKey: ["formal-created-task", identity, createdId, policy],
    queryFn: () => getTask(createdId!),
    enabled: allowed && !!createdId,
    refetchOnWindowFocus: "always",
  });
  const inputReads = useIsFetching({ queryKey: ["formal-input-versions", identity] });
  const refs = primary ? [primary, ...sources.flatMap((s) => (s.value ? [s.value] : []))] : [];
  const duplicateInputs =
    new Set(refs.map((r) => `${r.artifact_id}:${r.artifact_version}`)).size !== refs.length;
  const complete =
    allowed &&
    !resources.isFetching &&
    !resources.isError &&
    !!workspace &&
    !!selected &&
    /^[a-z0-9][a-z0-9-]{0,127}$/.test(businessKey) &&
    /^[a-z][a-z0-9_.-]{0,63}$/.test(round) &&
    !!goal.trim() &&
    !!reason.trim() &&
    !!primary &&
    inputReads === 0 &&
    sources.every((s) => s.value) &&
    !duplicateInputs &&
    (!approval ||
      (!!approver &&
        approver !== principal.principal_id &&
        approver !== escalation &&
        !users.isError));
  const locked = !!attempt || pending;

  async function send(value: FormalAttempt) {
    if (pending) return;
    setPending(true);
    setError(undefined);
    setDefinite(false);
    try {
      const task = await submitFormalTask(value, principal);
      if (!mounted.current) return;
      setCreatedId(task.id);
      onCreated(task);
      await client.invalidateQueries({ queryKey: ["tasks", principal.selected_tenant_id] });
    } catch (e) {
      if (!mounted.current) return;
      const rejected =
        e instanceof GridCrewApiError && [400, 401, 403, 404, 409, 422].includes(e.httpStatus ?? 0);
      if (!rejected) uncertain.current = true;
      setDefinite(rejected && !uncertain.current);
      setError(e instanceof Error ? e.message : "任务创建结果尚未确认");
    } finally {
      if (mounted.current) setPending(false);
    }
  }
  function submit() {
    if (!complete || !selected || !workspaceId || !primary || attempt) return;
    const value: FormalAttempt = {
      actorId: principal.principal_id,
      tenantId: principal.selected_tenant_id!,
      key: crypto.randomUUID(),
      payload: {
        schema_version: 2,
        business_key: businessKey,
        employee_id: selected.employee_id,
        workspace_id: workspaceId,
        employee_release_id: selected.employee_release_id,
        activation_revision: selected.activation_revision,
        release_checksum: selected.release_checksum,
        goal: goal.trim(),
        risk_level: risk,
        goal_input: { ...primary },
        sources: sources.map((s) => ({ ...s.value! })),
        budget_round_key: round,
        reason: reason.trim(),
        require_approval: approval,
        approver_principal_id: approval ? (approver ?? null) : null,
        escalation_principal_id: approval ? (escalation ?? null) : null,
      },
    };
    setAttempt(value);
    void send(value);
  }
  function fresh() {
    setAttempt(undefined);
    setCreatedId(undefined);
    setError(undefined);
    setDefinite(false);
    uncertain.current = false;
    setBusinessKey("");
  }
  if (authority.isError) return <Alert type="error" title={authority.error.message} />;
  if (authority.isFetching) return <Typography.Text>正在核对当前任务权限…</Typography.Text>;
  if (!allowed) return <Alert type="info" title="当前身份缺少任务创建或所需来源读取权限" />;
  return (
    <Space orientation="vertical" className="form-stack">
      <Typography.Text type="secondary">
        选择业务空间中的数字员工与固定输入版本。当前阶段使用合成非敏感验收资料，提交后进入原任务执行流程。
      </Typography.Text>
      {resources.isError ? <Alert type="error" title={resources.error.message} /> : null}
      {targets.isError ? <Alert type="error" title={targets.error.message} /> : null}
      <Button disabled={pending} onClick={refresh}>
        刷新当前建单资料
      </Button>
      <Form layout="vertical" disabled={locked}>
        <Form.Item required label="员工任务标识">
          <Input
            aria-label="员工任务标识"
            maxLength={128}
            value={businessKey}
            onChange={(e) => setBusinessKey(e.target.value)}
          />
        </Form.Item>
        <Form.Item required label="业务空间">
          <Select
            aria-label="员工任务业务空间"
            value={workspaceId}
            options={
              resources.isError || resources.isFetching
                ? []
                : resources.data?.workspaces.map((w) => ({ value: w.id, label: w.name }))
            }
            onChange={(id) => {
              setWorkspaceId(id);
              setSelectedKey(undefined);
              setPrimary(undefined);
              setSources([]);
            }}
          />
        </Form.Item>
        <Form.Item required label="数字员工与当前空间版本">
          <Select
            aria-label="任务数字员工版本"
            value={selected ? selectedKey : undefined}
            options={choices.map((t) => ({
              value: targetKey(t),
              label: `${t.employee_name} · v${t.release_version} · 空间修订 ${t.activation_revision}`,
            }))}
            onChange={setSelectedKey}
          />
        </Form.Item>
        {workspace && !targets.isFetching && !targets.isError && choices.length === 0 ? (
          <Typography.Text>当前可读范围没有可选员工版本</Typography.Text>
        ) : null}
        {targets.hasNextPage ? (
          <Button
            disabled={locked || targets.isFetching}
            onClick={() => void targets.fetchNextPage()}
          >
            更多员工版本
          </Button>
        ) : null}
        <Form.Item required label="任务目标" extra="任务目标须与所选目标原件中的目标一致。">
          <Input.TextArea
            aria-label="员工任务目标"
            maxLength={2000}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          />
        </Form.Item>
        <Form.Item required label="目标原件">
          <InputVersion
            key={`primary:${workspaceId}:${policy}`}
            label="目标原件"
            identity={identity}
            artifacts={artifacts}
            value={primary}
            onChange={setPrimary}
            disabled={locked || !workspace}
          />
        </Form.Item>
        {sources.map((s, index) => (
          <Form.Item key={s.id} label={`来源 ${index + 1}`}>
            <InputVersion
              label={`来源 ${index + 1}`}
              identity={identity}
              artifacts={artifacts}
              value={s.value}
              disabled={locked}
              onChange={(value) =>
                setSources((old) => old.map((i) => (i.id === s.id ? { ...i, value } : i)))
              }
            />
            <Button
              disabled={locked}
              onClick={() => setSources((old) => old.filter((i) => i.id !== s.id))}
            >
              移除来源 {index + 1}
            </Button>
          </Form.Item>
        ))}
        <Button
          disabled={locked || !workspace || sources.length >= 31}
          onClick={() => setSources((old) => [...old, { id: crypto.randomUUID() }])}
        >
          添加来源
        </Button>
        <Form.Item
          label="验收批次标识"
          extra="同一员工和空间内，同批次跨版本共享预算；切换版本不会重置费用。"
        >
          <Input
            aria-label="员工任务验收批次"
            value={round}
            maxLength={64}
            placeholder="例如 m3-formal-round-01"
            onChange={(e) => setRound(e.target.value)}
          />
        </Form.Item>
        <Form.Item label="风险级别">
          <Select
            aria-label="员工任务风险级别"
            value={risk}
            options={[
              { value: "low", label: "低" },
              { value: "medium", label: "中" },
              { value: "high", label: "高" },
              { value: "critical", label: "极高" },
            ]}
            onChange={(v) => {
              setRisk(v);
              if (v === "high" || v === "critical") setApproval(true);
            }}
          />
        </Form.Item>
        <Checkbox
          checked={approval}
          disabled={locked || risk === "high" || risk === "critical"}
          onChange={(e) => setApproval(e.target.checked)}
        >
          指派独立审批人
        </Checkbox>
        {approval ? (
          <>
            <Select
              aria-label="员工任务审批人"
              value={approver}
              options={users.data?.items
                .filter(
                  (u) =>
                    u.id !== principal.principal_id &&
                    u.status === "active" &&
                    u.membership_status === "active",
                )
                .map((u) => ({ value: u.id, label: u.display_name }))}
              onChange={setApprover}
            />
            <Select
              aria-label="员工任务升级人"
              allowClear
              value={escalation}
              options={users.data?.items
                .filter(
                  (u) =>
                    u.id !== principal.principal_id &&
                    u.id !== approver &&
                    u.status === "active" &&
                    u.membership_status === "active",
                )
                .map((u) => ({ value: u.id, label: u.display_name }))}
              onChange={setEscalation}
            />
            {users.isError ? <Alert type="error" title={users.error.message} /> : null}
          </>
        ) : null}
        <Form.Item required label="发起理由">
          <Input
            aria-label="员工任务发起理由"
            maxLength={512}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </Form.Item>
        <Button type="primary" disabled={!complete || locked} loading={pending} onClick={submit}>
          提交员工任务
        </Button>
      </Form>
      {duplicateInputs ? <Alert type="warning" title="目标与来源必须选择不同的成果版本" /> : null}
      {error ? (
        <Alert
          type="error"
          title={error}
          description={
            definite ? "请求未受理，可修改后重新提交。" : "结果尚未确认，请保留原内容并重试原请求。"
          }
        />
      ) : null}
      {attempt && error ? (
        <Space>
          <Button disabled={pending} onClick={() => void send(attempt)}>
            重试原员工任务请求
          </Button>
          {definite ? <Button onClick={fresh}>修改后重新建单</Button> : null}
        </Space>
      ) : null}
      {createdId && actual.isSuccess && !actual.isFetching && !actual.isError ? (
        <Alert
          type="success"
          title="员工任务已创建并回读确认"
          description={`任务 ${createdId} 已受理，执行结果请查看下方任务详情。`}
        />
      ) : null}
      {actual.isError ? <Alert type="error" title={actual.error.message} /> : null}
      {createdId && actual.isSuccess && !actual.isFetching && !actual.isError ? (
        <Button onClick={fresh}>创建另一项员工任务</Button>
      ) : null}
    </Space>
  );
}

export function FormalTaskCreate(props: {
  principal: CurrentPrincipal;
  onCreated: (task: TaskView) => void;
}) {
  return (
    <Card title="为数字员工创建任务">
      <FormBody
        key={`${props.principal.principal_id}:${props.principal.selected_tenant_id}`}
        {...props}
      />
    </Card>
  );
}

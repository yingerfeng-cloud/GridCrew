import type {
  CreateFormalScheduleRequest,
  CurrentPrincipal,
  ScheduleControlReceiptView,
  ScheduleView,
} from "@gridcrew/contracts";
import { useInfiniteQuery, useIsFetching, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Form,
  Input,
  InputNumber,
  Select,
  Space,
  Typography,
} from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { getCurrentAuthorizationScope, GridCrewApiError, listUsers } from "./api";
import { InputVersion } from "./FormalInputVersion";
import {
  loadFormalResources,
  loadFormalScheduleTargets,
  realId,
  targetKey,
  type FormalTaskRequest,
  type InputReference,
} from "./formalTaskApi";
import {
  loadScheduleServices,
  readAcceptedSchedule,
  submitFormalSchedule,
  type AcceptedSchedule,
  type FormalScheduleAttempt,
} from "./formalScheduleApi";

type Spec = CreateFormalScheduleRequest["spec"];
type Draft = Pick<
  FormalTaskRequest,
  | "business_key"
  | "goal"
  | "budget_round_key"
  | "reason"
  | "risk_level"
  | "require_approval"
  | "approver_principal_id"
  | "escalation_principal_id"
>;
const empty: Draft = {
  business_key: "",
  goal: "",
  budget_round_key: "",
  reason: "",
  risk_level: "low",
  require_approval: false,
  approver_principal_id: null,
  escalation_principal_id: null,
};
const initialSpec: Spec = {
  schema_version: 1,
  start_at: null,
  end_at: null,
  timing: { kind: "daily", hour: 9, minute: 0 },
  time_zone: "Asia/Shanghai",
  overlap_policy: "skip",
  catchup_window_seconds: 300,
  max_backfill_occurrences: 10,
};
function originalTask(schedule?: ScheduleView) {
  const template = schedule?.current_revision.task_template;
  return template && "task" in template ? template.task : undefined;
}
function initialDraft(schedule?: ScheduleView): Draft {
  const task = originalTask(schedule);
  return task ? { ...task, reason: "" } : { ...empty };
}
export function scheduleSpecError(spec: Spec): string | undefined {
  try {
    new Intl.DateTimeFormat("en", { timeZone: spec.time_zone });
  } catch {
    return "请填写有效时区";
  }
  const t = spec.timing;
  const integer = (n: number, min: number, max: number) =>
    Number.isSafeInteger(n) && n >= min && n <= max;
  if (
    t.kind === "daily"
      ? !integer(t.hour, 0, 23) || !integer(t.minute, 0, 59)
      : !integer(t.every_seconds, 60, 86400)
  )
    return "计划节奏超出允许范围";
  if (
    !integer(spec.catchup_window_seconds, 60, 86400) ||
    !integer(spec.max_backfill_occurrences, 0, 100)
  )
    return "请填写有效的补发和补跑上限";
  for (const date of [spec.start_at, spec.end_at])
    if (date && (!/T.+(?:Z|[+-]\d{2}:\d{2})$/.test(date) || !Number.isFinite(Date.parse(date))))
      return "起止时间须为包含时区的日期时间";
  if (spec.start_at && spec.end_at && Date.parse(spec.end_at) <= Date.parse(spec.start_at))
    return "结束时间必须晚于开始时间";
  return undefined;
}

function Editor({
  principal,
  schedule,
  onAccepted,
}: {
  principal: CurrentPrincipal;
  schedule?: ScheduleView;
  onAccepted: (value: AcceptedSchedule) => void;
}) {
  const client = useQueryClient();
  const identity = `${principal.principal_id}:${principal.selected_tenant_id}`;
  const [base, setBase] = useState(() => (schedule ? structuredClone(schedule) : undefined));
  const [draft, setDraft] = useState(() => initialDraft(schedule));
  const [spec, setSpec] = useState<Spec>(() =>
    structuredClone(schedule?.current_revision.spec ?? initialSpec),
  );
  const [workspaceId, setWorkspaceId] = useState(schedule?.workspace_id);
  const [serviceId, setServiceId] = useState(schedule?.service_principal_id ?? "");
  const [chosen, setChosen] = useState<string>();
  const [primary, setPrimary] = useState<InputReference | undefined>(
    () => originalTask(schedule)?.goal_input,
  );
  const [sources, setSources] = useState<{ id: string; value?: InputReference }[]>(
    () =>
      originalTask(schedule)?.sources.map((value) => ({ id: crypto.randomUUID(), value })) ?? [],
  );
  const [attempt, setAttempt] = useState<FormalScheduleAttempt>();
  const [receipt, setReceipt] = useState<ScheduleControlReceiptView>();
  const [result, setResult] = useState<AcceptedSchedule>();
  const [error, setError] = useState<string>();
  const [pending, setPending] = useState(false);
  const [definite, setDefinite] = useState(false);
  const uncertain = useRef(false),
    mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const refresh = useCallback(() => {
    setResult(undefined);
    for (const queryKey of [
      ["authorization-scope", principal.selected_tenant_id],
      ["formal-resources", identity],
      ["formal-schedule-targets", identity],
      ["formal-input-versions", identity],
      ["formal-schedule-services", identity],
      ["formal-schedule-humans", identity],
    ])
      void client.invalidateQueries({ queryKey });
  }, [client, identity, principal.selected_tenant_id]);
  useEffect(() => {
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);
  const authority = useQuery({
    queryKey: ["authorization-scope", principal.selected_tenant_id, principal.principal_id],
    queryFn: getCurrentAuthorizationScope,
    refetchOnWindowFocus: "always",
  });
  const actions = authority.data?.action_candidates ?? [];
  const allowed =
    authority.isSuccess &&
    !authority.isFetching &&
    authority.data.tenant_id === principal.selected_tenant_id &&
    [
      "schedule:manage",
      "schedule:read",
      "workspace:read",
      "digital_employee:read",
      "employee_release:read",
      "artifact:read",
      "artifact:download",
    ].every((a) => actions.includes(a));
  const policy = authority.data?.policy_versions.join(":") ?? "";
  const resources = useQuery({
    queryKey: ["formal-resources", identity, policy],
    queryFn: ({ signal }) => loadFormalResources(principal, signal),
    enabled: allowed,
    refetchOnWindowFocus: "always",
  });
  const workspace = resources.data?.workspaces.find((w) => w.id === workspaceId);
  const targets = useInfiniteQuery({
    queryKey: ["formal-schedule-targets", identity, policy, workspaceId],
    queryFn: ({ pageParam, signal }) =>
      loadFormalScheduleTargets(principal, workspace!, pageParam, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (p) => p.next_cursor ?? undefined,
    enabled: allowed && !!workspace && !resources.isFetching && !resources.isError,
    refetchOnWindowFocus: "always",
  });
  const choices =
    !targets.isFetching && !targets.isError
      ? (targets.data?.pages
          .flatMap((p) => p.items)
          .filter((t) => !base || t.employee_id === originalTask(base)?.employee_id) ?? [])
      : [];
  const selected = choices.find((t) => targetKey(t) === chosen);
  const artifacts =
    !resources.isError && !resources.isFetching
      ? (resources.data?.artifacts.filter(
          (a) =>
            a.workspace_id === workspaceId &&
            a.organization_id === workspace?.organization_id &&
            a.status === "active",
        ) ?? [])
      : [];
  const services = useQuery({
    queryKey: ["formal-schedule-services", identity, policy],
    queryFn: ({ signal }) => loadScheduleServices(principal, signal),
    enabled: allowed && !base && actions.includes("service_identity:read"),
    refetchOnWindowFocus: "always",
  });
  const humans = useQuery({
    queryKey: ["formal-schedule-humans", identity, policy],
    queryFn: listUsers,
    enabled: allowed && draft.require_approval && actions.includes("identity:read"),
    refetchOnWindowFocus: "always",
  });
  const inputReads = useIsFetching({ queryKey: ["formal-input-versions", identity] });
  const refs = [primary, ...sources.map((s) => s.value)].filter((r): r is InputReference => !!r);
  const duplicate =
    new Set(refs.map((r) => `${r.artifact_id}:${r.artifact_version}`)).size !== refs.length;
  const locked = !!attempt || pending;
  const stale =
    !!base &&
    !!schedule &&
    (base.version !== schedule.version ||
      base.current_revision.revision !== schedule.current_revision.revision);
  const specError = scheduleSpecError(spec);
  const independent = (id: string | null | undefined) =>
    !!id && realId(id) && id !== principal.principal_id && id !== serviceId;
  const serviceAvailable =
    realId(serviceId) &&
    (!!base ||
      !actions.includes("service_identity:read") ||
      (!services.isFetching &&
        !services.isError &&
        !!services.data?.some((s) => s.principal_id === serviceId)));
  const complete =
    allowed &&
    !resources.isError &&
    !resources.isFetching &&
    !!workspace &&
    !!selected &&
    serviceAvailable &&
    !!primary &&
    sources.every((s) => !!s.value) &&
    !duplicate &&
    !inputReads &&
    !specError &&
    !stale &&
    /^[a-z0-9][a-z0-9-]{0,127}$/.test(draft.business_key) &&
    /^[a-z][a-z0-9_.-]{0,63}$/.test(draft.budget_round_key) &&
    !!draft.goal.trim() &&
    !!draft.reason.trim() &&
    (!draft.require_approval ||
      (independent(draft.approver_principal_id) &&
        (!draft.escalation_principal_id ||
          (independent(draft.escalation_principal_id) &&
            draft.escalation_principal_id !== draft.approver_principal_id))));
  function change<K extends keyof Draft>(key: K, value: Draft[K]) {
    setDraft((old) => ({ ...old, [key]: value }));
  }
  function reset(current?: ScheduleView) {
    setBase(current ? structuredClone(current) : undefined);
    setDraft(initialDraft(current));
    setSpec(structuredClone(current?.current_revision.spec ?? initialSpec));
    setWorkspaceId(current?.workspace_id);
    setServiceId(current?.service_principal_id ?? "");
    setChosen(undefined);
    setPrimary(originalTask(current)?.goal_input);
    setSources(
      originalTask(current)?.sources.map((value) => ({ id: crypto.randomUUID(), value })) ?? [],
    );
    setAttempt(undefined);
    setReceipt(undefined);
    setResult(undefined);
    setError(undefined);
    setDefinite(false);
    uncertain.current = false;
  }
  async function send(value: FormalScheduleAttempt) {
    if (pending) return;
    setPending(true);
    setError(undefined);
    setResult(undefined);
    setDefinite(false);
    try {
      const accepted = await submitFormalSchedule(value, principal);
      if (!mounted.current) return;
      uncertain.current = true;
      setReceipt(accepted.receipt);
      setResult(accepted);
      onAccepted(accepted);
    } catch (e) {
      if (!mounted.current) return;
      const rejected =
        e instanceof GridCrewApiError && [400, 401, 403, 404, 409, 422].includes(e.httpStatus ?? 0);
      if (!rejected) uncertain.current = true;
      setDefinite(rejected && !uncertain.current);
      setError(e instanceof Error ? e.message : "计划提交结果尚未确认");
    } finally {
      if (mounted.current) setPending(false);
    }
  }
  async function observe() {
    if (!attempt || !receipt || pending) return;
    setPending(true);
    setResult(undefined);
    setError(undefined);
    try {
      const accepted = await readAcceptedSchedule(attempt, principal, receipt);
      if (!mounted.current) return;
      setReceipt(accepted.receipt);
      setResult(accepted);
      onAccepted(accepted);
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : "原控制回执尚未确认");
    } finally {
      if (mounted.current) setPending(false);
    }
  }
  function submit() {
    if (!complete || locked || !selected || !workspace || !primary) return;
    const task: FormalTaskRequest = {
      schema_version: 2,
      ...draft,
      employee_id: selected.employee_id,
      workspace_id: workspace.id,
      employee_release_id: selected.employee_release_id,
      activation_revision: selected.activation_revision,
      release_checksum: selected.release_checksum,
      goal: draft.goal.trim(),
      reason: draft.reason.trim(),
      goal_input: { ...primary },
      sources: sources.map((s) => ({ ...s.value! })),
      approver_principal_id: draft.require_approval ? draft.approver_principal_id : null,
      escalation_principal_id: draft.require_approval ? draft.escalation_principal_id : null,
    };
    const common = {
      actorId: principal.principal_id,
      tenantId: principal.selected_tenant_id!,
      key: crypto.randomUUID(),
    };
    const value: FormalScheduleAttempt = base
      ? {
          ...common,
          operation: "revise",
          base: structuredClone(base),
          payload: {
            schema_version: 2,
            expected_version: base.version,
            spec: structuredClone(spec),
            task,
          },
        }
      : {
          ...common,
          operation: "create",
          payload: {
            schema_version: 2,
            service_principal_id: serviceId,
            spec: structuredClone(spec),
            task,
          },
        };
    setAttempt(value);
    void send(value);
  }
  if (authority.isFetching) return <Typography.Text>正在核对当前计划权限…</Typography.Text>;
  if (authority.isError) return <Alert type="error" title={authority.error.message} />;
  if (!allowed) return <Alert type="info" title="当前身份缺少计划管理或所需来源读取权限" />;
  const safe = !resources.isFetching && !resources.isError;
  const finalReceipt = result && ["acknowledged", "rejected"].includes(result.receipt.status);
  return (
    <Space orientation="vertical" className="form-stack">
      <Typography.Text type="secondary">
        新计划默认暂停。显式修订只影响后续触发，已有任务保持原版本；同批次跨版本共享预算。
      </Typography.Text>
      <Button disabled={pending} onClick={refresh}>
        刷新计划装配资料
      </Button>
      {resources.isError ? <Alert type="error" title={resources.error.message} /> : null}
      {targets.isError ? <Alert type="error" title={targets.error.message} /> : null}
      {stale && !attempt ? (
        <Alert
          type="warning"
          title="计划已更新，请重新载入后修订"
          action={<Button onClick={() => reset(schedule)}>载入当前计划配置</Button>}
        />
      ) : null}
      {safe ? (
        <Form layout="vertical" disabled={locked}>
          <Form.Item label="计划标识" required>
            <Input
              aria-label="正式计划标识"
              value={draft.business_key}
              disabled={locked || !!base}
              maxLength={128}
              onChange={(e) => change("business_key", e.target.value)}
            />
          </Form.Item>
          <Form.Item label="业务空间" required>
            <Select
              aria-label="正式计划业务空间"
              value={workspaceId}
              disabled={locked || !!base}
              options={resources.data?.workspaces.map((w) => ({ value: w.id, label: w.name }))}
              onChange={(id) => {
                setWorkspaceId(id);
                setChosen(undefined);
                setPrimary(undefined);
                setSources([]);
              }}
            />
          </Form.Item>
          {base ? (
            <Typography.Text>
              原员工版本 {base.employee_release_id}，修订 {base.current_revision.revision}
              。请明确选择后续触发使用的空间版本。
            </Typography.Text>
          ) : null}
          <Form.Item label="数字员工与后续触发版本" required>
            <Select
              aria-label="正式计划员工版本"
              value={selected ? chosen : undefined}
              options={choices.map((t) => ({
                value: targetKey(t),
                label: `${t.employee_name} · v${t.release_version} · 空间修订 ${t.activation_revision}`,
              }))}
              onChange={setChosen}
            />
          </Form.Item>
          {workspace && !targets.isFetching && !targets.isError && !choices.length ? (
            <Typography.Text>当前空间没有可供此计划选择的员工版本</Typography.Text>
          ) : null}
          {targets.hasNextPage ? (
            <Button
              disabled={locked || targets.isFetching}
              onClick={() => void targets.fetchNextPage()}
            >
              更多计划员工版本
            </Button>
          ) : null}
          <Form.Item
            label="计划服务身份"
            required
            extra="使用已批准、具备该空间任务权限的服务身份，提交时重新核验。"
          >
            {!base && actions.includes("service_identity:read") ? (
              <Select
                aria-label="正式计划服务身份"
                value={serviceId || undefined}
                options={
                  services.isFetching || services.isError
                    ? []
                    : services.data?.map((s) => ({
                        value: s.principal_id,
                        label: `${s.display_name} · ${s.business_key}`,
                      }))
                }
                onChange={setServiceId}
              />
            ) : (
              <Input
                aria-label="正式计划服务身份"
                value={serviceId}
                disabled={locked || !!base}
                placeholder="已批准的服务身份标识"
                onChange={(e) => setServiceId(e.target.value.trim())}
              />
            )}
            {services.isError ? <Alert type="error" title={services.error.message} /> : null}
          </Form.Item>
          <Form.Item label="每次任务的目标" required>
            <Input.TextArea
              aria-label="正式计划任务目标"
              value={draft.goal}
              maxLength={2000}
              onChange={(e) => change("goal", e.target.value)}
            />
          </Form.Item>
          <Form.Item label="目标原件" required>
            <InputVersion
              key={`schedule-primary:${workspaceId}:${policy}`}
              label="计划目标原件"
              identity={identity}
              artifacts={artifacts}
              value={primary}
              onChange={setPrimary}
              disabled={locked || !workspace}
            />
          </Form.Item>
          {sources.map((s, i) => (
            <Form.Item key={s.id} label={`计划来源 ${i + 1}`}>
              <InputVersion
                label={`计划来源 ${i + 1}`}
                identity={identity}
                artifacts={artifacts}
                value={s.value}
                disabled={locked}
                onChange={(value) =>
                  setSources((old) => old.map((v) => (v.id === s.id ? { ...v, value } : v)))
                }
              />
              <Button
                disabled={locked}
                onClick={() => setSources((old) => old.filter((v) => v.id !== s.id))}
              >
                移除计划来源 {i + 1}
              </Button>
            </Form.Item>
          ))}
          <Button
            disabled={locked || !workspace || sources.length >= 31}
            onClick={() => setSources((old) => [...old, { id: crypto.randomUUID() }])}
          >
            添加计划来源
          </Button>
          <Form.Item label="验收批次标识" required>
            <Input
              aria-label="正式计划验收批次"
              value={draft.budget_round_key}
              maxLength={64}
              onChange={(e) => change("budget_round_key", e.target.value)}
            />
          </Form.Item>
          <Form.Item label="风险级别">
            <Select
              aria-label="正式计划风险级别"
              value={draft.risk_level}
              options={[
                { value: "low", label: "低" },
                { value: "medium", label: "中" },
                { value: "high", label: "高" },
                { value: "critical", label: "极高" },
              ]}
              onChange={(v) => {
                change("risk_level", v);
                if (["high", "critical"].includes(v)) change("require_approval", true);
              }}
            />
          </Form.Item>
          <Checkbox
            checked={draft.require_approval}
            disabled={locked || ["high", "critical"].includes(draft.risk_level)}
            onChange={(e) => change("require_approval", e.target.checked)}
          >
            计划任务指派独立审批人
          </Checkbox>
          {draft.require_approval ? (
            <>
              <Input
                aria-label="正式计划审批人标识"
                value={draft.approver_principal_id ?? ""}
                placeholder="独立审批人身份标识"
                onChange={(e) => change("approver_principal_id", e.target.value.trim() || null)}
              />
              <Input
                aria-label="正式计划升级人标识"
                value={draft.escalation_principal_id ?? ""}
                placeholder="可选的独立升级人身份标识"
                onChange={(e) => change("escalation_principal_id", e.target.value.trim() || null)}
              />
              {actions.includes("identity:read") ? (
                <Select
                  aria-label="从可见人员选择计划审批人"
                  placeholder="或从当前可见人员选择"
                  value={draft.approver_principal_id || undefined}
                  options={humans.data?.items
                    .filter(
                      (u) =>
                        independent(u.id) &&
                        u.status === "active" &&
                        u.membership_status === "active",
                    )
                    .map((u) => ({ value: u.id, label: u.display_name }))}
                  onChange={(v) => change("approver_principal_id", v)}
                />
              ) : null}
              {humans.isError ? <Alert type="error" title={humans.error.message} /> : null}
            </>
          ) : null}
          <Form.Item label="计划节奏">
            <Select
              aria-label="正式计划节奏"
              value={spec.timing.kind}
              options={[
                { value: "daily", label: "每天指定时间" },
                { value: "interval", label: "固定间隔" },
              ]}
              onChange={(v) =>
                setSpec((s) => ({
                  ...s,
                  timing:
                    v === "daily"
                      ? { kind: "daily", hour: 9, minute: 0 }
                      : { kind: "interval", every_seconds: 3600 },
                }))
              }
            />
          </Form.Item>
          {spec.timing.kind === "daily" ? (
            <Space>
              <InputNumber
                aria-label="正式计划每日小时"
                min={0}
                max={23}
                value={spec.timing.hour}
                onChange={(v) =>
                  setSpec((s) => ({
                    ...s,
                    timing: {
                      kind: "daily",
                      hour: v ?? 9,
                      minute: s.timing.kind === "daily" ? s.timing.minute : 0,
                    },
                  }))
                }
              />
              <InputNumber
                aria-label="正式计划每日分钟"
                min={0}
                max={59}
                value={spec.timing.minute}
                onChange={(v) =>
                  setSpec((s) => ({
                    ...s,
                    timing: {
                      kind: "daily",
                      hour: s.timing.kind === "daily" ? s.timing.hour : 9,
                      minute: v ?? 0,
                    },
                  }))
                }
              />
            </Space>
          ) : (
            <InputNumber
              aria-label="正式计划间隔秒数"
              min={60}
              max={86400}
              value={spec.timing.every_seconds}
              onChange={(v) =>
                setSpec((s) => ({ ...s, timing: { kind: "interval", every_seconds: v ?? 3600 } }))
              }
            />
          )}
          <Form.Item label="计划时区">
            <Input
              aria-label="正式计划时区"
              value={spec.time_zone}
              onChange={(e) => setSpec((s) => ({ ...s, time_zone: e.target.value.trim() }))}
            />
          </Form.Item>
          <Form.Item label="重叠策略">
            <Select
              aria-label="正式计划重叠策略"
              value={spec.overlap_policy}
              options={[
                { value: "skip", label: "跳过重叠运行" },
                { value: "buffer_one", label: "最多缓冲一次" },
              ]}
              onChange={(v) => setSpec((s) => ({ ...s, overlap_policy: v }))}
            />
          </Form.Item>
          <Form.Item label="停机补发秒数上限">
            <InputNumber
              aria-label="正式计划补发秒数上限"
              min={60}
              max={86400}
              value={spec.catchup_window_seconds}
              onChange={(v) => setSpec((s) => ({ ...s, catchup_window_seconds: v ?? 300 }))}
            />
          </Form.Item>
          <Form.Item label="单次补跑数量上限">
            <InputNumber
              aria-label="正式计划补跑数量上限"
              min={0}
              max={100}
              value={spec.max_backfill_occurrences}
              onChange={(v) => setSpec((s) => ({ ...s, max_backfill_occurrences: v ?? 0 }))}
            />
          </Form.Item>
          <Form.Item label="可选起止时间（包含时区）">
            <Input
              aria-label="正式计划开始时间"
              value={spec.start_at ?? ""}
              placeholder="例如 2026-11-01T00:00:00+08:00"
              onChange={(e) => setSpec((s) => ({ ...s, start_at: e.target.value || null }))}
            />
            <Input
              aria-label="正式计划结束时间"
              value={spec.end_at ?? ""}
              onChange={(e) => setSpec((s) => ({ ...s, end_at: e.target.value || null }))}
            />
          </Form.Item>
          <Form.Item label="本次操作原因" required>
            <Input
              aria-label="正式计划操作原因"
              value={draft.reason}
              maxLength={512}
              onChange={(e) => change("reason", e.target.value)}
            />
          </Form.Item>
          <Button
            aria-label={base ? "提交正式计划修订" : "创建员工定时计划"}
            aria-busy={pending}
            type="primary"
            disabled={!complete || locked}
            loading={pending}
            onClick={submit}
          >
            {base ? "提交正式计划修订" : "创建员工定时计划"}
          </Button>
        </Form>
      ) : (
        <Typography.Text>正在重新读取当前可用范围，原请求仍保留。</Typography.Text>
      )}
      {specError ? <Alert type="warning" title={specError} /> : null}
      {duplicate ? <Alert type="warning" title="计划目标与来源必须使用不同的成果版本" /> : null}
      {error ? (
        <Alert
          type="error"
          title={error}
          description={
            definite
              ? "本次请求明确未受理，可修改后重提。"
              : "结果尚未确认，保留原内容和原请求标识。"
          }
        />
      ) : null}
      {attempt && error ? (
        <Space>
          <Button disabled={pending} onClick={() => void send(attempt)}>
            重试原正式计划请求
          </Button>
          {definite ? (
            <Button
              onClick={() => {
                setAttempt(undefined);
                setError(undefined);
                setDefinite(false);
              }}
            >
              修改未受理的计划请求
            </Button>
          ) : null}
        </Space>
      ) : null}
      {result && safe ? (
        <Alert
          type={
            result.receipt.status === "acknowledged"
              ? "success"
              : result.receipt.status === "rejected"
                ? "warning"
                : "info"
          }
          title={`原计划配置请求已回读：${result.receipt.status}`}
          description={`计划 ${result.binding.business_key}，当前生效修订 ${result.binding.current_revision.revision}。本回执表示配置控制状态，任务执行结果请查看计划运行记录。${result.receipt.error_code ?? ""}`}
        />
      ) : null}
      {receipt ? (
        <Button disabled={pending} onClick={() => void observe()}>
          核对原计划控制状态
        </Button>
      ) : null}
      {finalReceipt ? (
        <Button onClick={() => reset(base ? result.binding : undefined)}>
          {base ? "继续明确修订当前计划" : "创建另一项员工计划"}
        </Button>
      ) : null}
    </Space>
  );
}

export function FormalScheduleEditor(props: {
  principal: CurrentPrincipal;
  schedule?: ScheduleView;
  onAccepted: (value: AcceptedSchedule) => void;
}) {
  return (
    <Card title={props.schedule ? "明确修订后续员工触发" : "为数字员工创建定时计划"}>
      <section aria-label={props.schedule ? "正式计划修订表单" : "正式计划创建表单"}>
        <Editor
          key={`${props.principal.principal_id}:${props.principal.selected_tenant_id}:${props.schedule?.id ?? "new"}`}
          {...props}
        />
      </section>
    </Card>
  );
}

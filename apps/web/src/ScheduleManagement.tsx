import type {
  CreateScheduleRequest,
  CurrentPrincipal,
  ScheduleBackfillRequest,
  ScheduleControlReceiptView,
} from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  InputNumber,
  List,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useEffect, useRef, useState } from "react";

import {
  backfillSchedule,
  controlSchedule,
  createSchedule,
  getSchedule,
  getScheduleReceipt,
  getScheduleSync,
  listArtifactVersions,
  listArtifacts,
  listEmployeeReleases,
  listScheduleRuns,
  listSchedules,
  listServiceIdentities,
  listWorkspaces,
  reviseSchedule,
  GridCrewApiError,
} from "./api";
import { buildCreateScheduleRequest, requireLegacyScheduleRevisionTemplate } from "./scheduleForm";
import { FormalScheduleEditor } from "./FormalScheduleEditor";
import type { AcceptedSchedule } from "./formalScheduleApi";

const { Text, Title } = Typography;
type ControlOperation = "enable" | "pause" | "resume" | "delete" | "trigger";
type ControlInput = {
  scheduleId: string;
  operation: ControlOperation;
  version: number;
  reason: string;
  key: string;
};
type ReceiptTarget = { scheduleId: string; commandId: string };

export function ScheduleManagement({
  principal,
  actionCandidates,
}: {
  principal: CurrentPrincipal;
  actionCandidates: string[];
}) {
  const queryClient = useQueryClient();
  const tenantId = principal.selected_tenant_id;
  const readable = !!tenantId && actionCandidates.includes("schedule:read");
  const manageable = actionCandidates.includes("schedule:manage");
  const [selectedId, setSelectedId] = useState<string>();
  const [receiptTarget, setReceiptTarget] = useState<ReceiptTarget>();
  const [businessKey, setBusinessKey] = useState("");
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [releaseId, setReleaseId] = useState<string>();
  const [servicePrincipalId, setServicePrincipalId] = useState<string>();
  const [artifactId, setArtifactId] = useState<string>();
  const [artifactVersion, setArtifactVersion] = useState<number>();
  const [goal, setGoal] = useState("");
  const [revisionGoal, setRevisionGoal] = useState("");
  const [timingKind, setTimingKind] = useState<"daily" | "interval">("daily");
  const [timeZone, setTimeZone] = useState("Asia/Shanghai");
  const [hour, setHour] = useState(9);
  const [minute, setMinute] = useState(0);
  const [everySeconds, setEverySeconds] = useState(3600);
  const [overlap, setOverlap] = useState<"skip" | "buffer_one">("skip");
  const [catchupSeconds, setCatchupSeconds] = useState(300);
  const [backfillLimit, setBackfillLimit] = useState(10);
  const [reason, setReason] = useState("");
  const [backfillStart, setBackfillStart] = useState("");
  const [backfillEnd, setBackfillEnd] = useState("");
  const [formError, setFormError] = useState<string>();
  const stopIntents = useRef(
    new Map<string, { key: string; version: number; uncertain?: boolean }>(),
  );

  function acceptReceipt(value: ScheduleControlReceiptView, key?: string) {
    const stop = stopIntents.current.get(value.schedule_id);
    if (stop) {
      if (value.operation === "pause" || value.operation === "delete") {
        if (key !== stop.key) return false;
      } else {
        if (value.requested_version <= stop.version) return false;
        stopIntents.current.delete(value.schedule_id);
      }
    }
    setReceiptTarget({ scheduleId: value.schedule_id, commandId: value.command_id });
    return true;
  }

  const schedules = useQuery({
    queryKey: ["schedules", tenantId],
    queryFn: listSchedules,
    enabled: readable,
  });
  const selected = useQuery({
    queryKey: ["schedule", tenantId, selectedId],
    queryFn: () => getSchedule(selectedId ?? ""),
    enabled: readable && !!selectedId,
  });
  const sync = useQuery({
    queryKey: ["schedule-sync", tenantId, selectedId],
    queryFn: () => getScheduleSync(selectedId ?? ""),
    enabled: readable && !!selectedId,
  });
  const runs = useQuery({
    queryKey: ["schedule-runs", tenantId, selectedId],
    queryFn: () => listScheduleRuns(selectedId ?? ""),
    enabled: readable && !!selectedId,
    refetchInterval: 10_000,
  });
  const receipt = useQuery({
    queryKey: ["schedule-receipt", tenantId, receiptTarget],
    queryFn: () =>
      getScheduleReceipt(receiptTarget?.scheduleId ?? "", receiptTarget?.commandId ?? ""),
    enabled: readable && !!receiptTarget,
    refetchInterval: (query) =>
      ["acknowledged", "rejected", "quarantined"].includes(query.state.data?.status ?? "")
        ? false
        : 2_000,
  });
  useEffect(() => {
    if (
      !receiptTarget ||
      !["acknowledged", "rejected", "quarantined"].includes(receipt.data?.status ?? "")
    )
      return;
    void Promise.all([
      queryClient.invalidateQueries({ queryKey: ["schedules", tenantId] }),
      queryClient.invalidateQueries({ queryKey: ["schedule", tenantId, receiptTarget.scheduleId] }),
      queryClient.invalidateQueries({
        queryKey: ["schedule-sync", tenantId, receiptTarget.scheduleId],
      }),
      queryClient.invalidateQueries({
        queryKey: ["schedule-runs", tenantId, receiptTarget.scheduleId],
      }),
    ]);
  }, [queryClient, tenantId, receipt.data?.status, receiptTarget]);
  const workspaces = useQuery({
    queryKey: ["workspaces", tenantId],
    queryFn: listWorkspaces,
    enabled: readable && manageable,
  });
  const releases = useQuery({
    queryKey: ["employee-releases", tenantId],
    queryFn: listEmployeeReleases,
    enabled: readable && manageable,
  });
  const identities = useQuery({
    queryKey: ["service-identities", tenantId],
    queryFn: listServiceIdentities,
    enabled: readable && manageable,
  });
  const artifacts = useQuery({
    queryKey: ["artifacts", tenantId],
    queryFn: listArtifacts,
    enabled: readable && manageable,
  });
  const versions = useQuery({
    queryKey: ["artifact-versions", artifactId],
    queryFn: () => listArtifactVersions(artifactId ?? ""),
    enabled: readable && manageable && !!artifactId,
  });

  const create = useMutation({
    mutationFn: ({ payload, key }: { payload: CreateScheduleRequest; key: string }) =>
      createSchedule(payload, principal.csrf_token, key),
    onSuccess: async (value) => {
      setSelectedId(value.id);
      await queryClient.invalidateQueries({ queryKey: ["schedules", tenantId] });
    },
  });
  const control = useMutation({
    mutationFn: async (input: ControlInput) => {
      const value = await controlSchedule(
        input.scheduleId,
        input.operation,
        input.version,
        input.reason,
        principal.csrf_token,
        input.key,
      );
      if (
        value.schedule_id !== input.scheduleId ||
        value.operation !== input.operation ||
        value.requested_version !== input.version ||
        value.command_id !== value.temporal_request_id ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value.command_id)
      ) {
        throw new GridCrewApiError(
          "控制回执与原请求不符，请保留原请求标识核对。",
          "GC-WEB-UNKNOWN",
        );
      }
      return value;
    },
    onSuccess: (value, input) => {
      acceptReceipt(value, input.key);
    },
    onError: (error, input) => {
      const intent = stopIntents.current.get(input.scheduleId);
      if (
        intent?.key === input.key &&
        !intent.uncertain &&
        error instanceof GridCrewApiError &&
        [400, 401, 403, 404, 409, 422].includes(error.httpStatus ?? 0)
      ) {
        stopIntents.current.delete(input.scheduleId);
      } else if (intent?.key === input.key) {
        intent.uncertain = true;
      }
    },
  });
  const revise = useMutation({
    mutationFn: ({
      scheduleId,
      version,
      goal: newGoal,
      reason: why,
      key,
    }: {
      scheduleId: string;
      version: number;
      goal: string;
      reason: string;
      key: string;
    }) => {
      if (!selected.data) throw new Error("请先选择计划");
      const template = requireLegacyScheduleRevisionTemplate(
        selected.data.current_revision.task_template,
      );
      return reviseSchedule(
        scheduleId,
        {
          expected_version: version,
          spec: selected.data.current_revision.spec,
          task_template: { ...template, goal: newGoal },
          reason: why,
        },
        principal.csrf_token,
        key,
      );
    },
    onSuccess: (value) => {
      acceptReceipt(value);
    },
  });
  const backfill = useMutation({
    mutationFn: ({
      scheduleId,
      payload,
      key,
    }: {
      scheduleId: string;
      payload: ScheduleBackfillRequest;
      key: string;
    }) => backfillSchedule(scheduleId, payload, principal.csrf_token, key),
    onSuccess: (value) => {
      acceptReceipt(value);
    },
  });

  if (!readable) return null;
  const schedule = selected.data;
  const version = schedule?.version ?? 0;
  const selectedArtifactVersion = versions.data?.items.find(
    (item) =>
      item.version === artifactVersion &&
      item.storage_status === "available" &&
      item.scan_status === "clean",
  );
  const unresolved =
    !!receiptTarget &&
    (!receipt.data ||
      ["pending", "leased", "outcome_unknown", "quarantined"].includes(receipt.data.status));
  const formal = !!schedule && "task" in schedule.current_revision.task_template;

  function submitCreate() {
    setFormError(undefined);
    let payload: CreateScheduleRequest;
    try {
      payload = buildCreateScheduleRequest({
        businessKey,
        workspaceId,
        releaseId,
        servicePrincipalId,
        artifactId,
        artifactVersion: selectedArtifactVersion,
        goal,
        timingKind,
        hour,
        minute,
        everySeconds,
        timeZone,
        overlap,
        catchupSeconds,
        backfillLimit,
        reason,
      });
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "计划输入无效");
      return;
    }
    create.mutate({ payload, key: crypto.randomUUID() });
  }

  function submitBackfill() {
    setFormError(undefined);
    if (!schedule || !reason.trim() || !backfillStart || !backfillEnd) return;
    const start = new Date(backfillStart);
    const end = new Date(backfillEnd);
    if (
      !Number.isFinite(start.getTime()) ||
      !Number.isFinite(end.getTime()) ||
      end <= start ||
      end > new Date()
    ) {
      setFormError("补跑必须是已过去的有效起止时间");
      return;
    }
    backfill.mutate({
      scheduleId: schedule.id,
      payload: {
        expected_version: schedule.version,
        start_at: start.toISOString(),
        end_at: end.toISOString(),
        reason: reason.trim(),
      },
      key: crypto.randomUUID(),
    });
  }

  function submitControl(operation: ControlOperation) {
    if (!schedule || !reason.trim()) return;
    const key = crypto.randomUUID();
    if (formal && (operation === "pause" || operation === "delete")) {
      stopIntents.current.set(schedule.id, { key, version: schedule.version });
    }
    control.mutate({
      scheduleId: schedule.id,
      operation,
      version: schedule.version,
      reason: reason.trim(),
      key,
    });
  }

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["schedules", tenantId] }),
      queryClient.invalidateQueries({ queryKey: ["schedule", tenantId, selectedId] }),
      queryClient.invalidateQueries({ queryKey: ["schedule-sync", tenantId, selectedId] }),
      queryClient.invalidateQueries({ queryKey: ["schedule-runs", tenantId, selectedId] }),
    ]);
  }

  function acceptedFormal(value: AcceptedSchedule) {
    if (!acceptReceipt(value.receipt)) return;
    setSelectedId(value.binding.id);
    void refresh();
  }

  return (
    <section className="platform-section platform-section--wide" aria-label="定时计划管理">
      <div className="section-heading">
        <div>
          <Text className="eyebrow">TEMPORAL SCHEDULE</Text>
          <Title level={2}>定时计划</Title>
        </div>
        <Button onClick={() => void refresh()}>刷新计划</Button>
      </div>
      <div className="object-grid">
        <Card title={`可见计划 · ${schedules.data?.total ?? 0}`} loading={schedules.isLoading}>
          {schedules.isError ? <Alert type="error" title={schedules.error.message} /> : null}
          <List
            dataSource={schedules.data?.items ?? []}
            locale={{ emptyText: "暂无可见计划" }}
            renderItem={(item) => (
              <List.Item>
                <Button
                  type="link"
                  onClick={() => {
                    setSelectedId(item.id);
                    setReceiptTarget(undefined);
                  }}
                >
                  {item.business_key}
                </Button>
                <Tag>{item.status}</Tag>
              </List.Item>
            )}
          />
        </Card>
        <Card title="计划状态与执行" loading={selected.isLoading || sync.isLoading}>
          {selected.isError ? <Alert type="error" title={selected.error.message} /> : null}
          {sync.isError ? <Alert type="error" title={sync.error.message} /> : null}
          {schedule ? (
            <Space orientation="vertical" className="form-stack">
              <Descriptions column={1} size="small">
                <Descriptions.Item label="计划">{schedule.business_key}</Descriptions.Item>
                <Descriptions.Item label="状态">{schedule.status}</Descriptions.Item>
                <Descriptions.Item label="配置版本">{version}</Descriptions.Item>
                <Descriptions.Item label="当前任务">
                  {schedule.current_revision.task_template.goal}
                </Descriptions.Item>
                <Descriptions.Item label="Temporal 实时校验">
                  <Tag color={sync.data?.status === "current" ? "green" : "orange"}>
                    {sync.data?.status ?? "未完成"}
                  </Tag>
                </Descriptions.Item>
              </Descriptions>
              {sync.data?.differences.length ? (
                <Alert type="warning" title={`配置差异：${sync.data.differences.join("、")}`} />
              ) : null}
              {runs.isError ? <Alert type="error" title={runs.error.message} /> : null}
              <List
                size="small"
                dataSource={runs.data?.items ?? []}
                locale={{ emptyText: "尚无实际运行" }}
                renderItem={(item) => (
                  <List.Item>
                    <Text>
                      {item.trigger_kind} · {item.scheduled_at} · {item.result}
                    </Text>
                  </List.Item>
                )}
              />
              {runs.data?.next_cursor ? (
                <Text type="secondary">仅显示最新 100 条，请缩小查询范围。</Text>
              ) : null}
            </Space>
          ) : (
            <Text type="secondary">从左侧选择计划查看真实状态与任务运行。</Text>
          )}
        </Card>
      </div>
      {manageable ? (
        <FormalScheduleEditor principal={principal} onAccepted={acceptedFormal} />
      ) : null}
      {manageable ? (
        <Card title="验收快照计划（兼容入口，默认暂停）">
          <Space orientation="vertical" className="form-stack">
            <Input
              aria-label="计划标识"
              placeholder="例如 daily-check"
              value={businessKey}
              onChange={(e) => setBusinessKey(e.target.value)}
            />
            <Select
              aria-label="计划空间"
              placeholder="选择空间"
              value={workspaceId}
              onChange={setWorkspaceId}
              options={(workspaces.data?.items ?? []).map((item) => ({
                value: item.id,
                label: item.name,
              }))}
            />
            <Select
              aria-label="员工发布版本"
              placeholder="选择可执行员工"
              value={releaseId}
              onChange={setReleaseId}
              options={(releases.data?.items ?? [])
                .filter(
                  (item) =>
                    item.status === "executable" && item.source_kind === "acceptance_import",
                )
                .map((item) => ({
                  value: item.id,
                  label: `员工 ${item.employee_id.slice(0, 8)} · 版本 ${item.release_version}`,
                }))}
            />
            <Select
              aria-label="计划服务身份"
              placeholder="选择服务身份"
              value={servicePrincipalId}
              onChange={setServicePrincipalId}
              options={(identities.data?.items ?? [])
                .filter((item) => item.status === "active")
                .map((item) => ({ value: item.principal_id, label: item.display_name }))}
            />
            <Select
              aria-label="计划输入成果"
              placeholder="选择成果"
              value={artifactId}
              onChange={(value) => {
                setArtifactId(value);
                setArtifactVersion(undefined);
              }}
              options={(artifacts.data?.items ?? []).map((item) => ({
                value: item.id,
                label: item.title,
              }))}
            />
            <Select
              aria-label="计划输入版本"
              placeholder="选择已验证版本"
              value={artifactVersion}
              onChange={setArtifactVersion}
              options={(versions.data?.items ?? [])
                .filter(
                  (item) => item.storage_status === "available" && item.scan_status === "clean",
                )
                .map((item) => ({ value: item.version, label: `版本 ${item.version}` }))}
            />
            <Input.TextArea
              aria-label="计划任务目标"
              placeholder="本计划每次运行要完成什么"
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              maxLength={2000}
            />
            <Select
              aria-label="计划节奏"
              value={timingKind}
              onChange={setTimingKind}
              options={[
                { value: "daily", label: "每天指定时间" },
                { value: "interval", label: "固定间隔" },
              ]}
            />
            {timingKind === "daily" ? (
              <Space>
                <InputNumber
                  aria-label="每日小时"
                  min={0}
                  max={23}
                  value={hour}
                  onChange={(value) => setHour(value ?? 9)}
                />
                <InputNumber
                  aria-label="每日分钟"
                  min={0}
                  max={59}
                  value={minute}
                  onChange={(value) => setMinute(value ?? 0)}
                />
              </Space>
            ) : (
              <InputNumber
                aria-label="间隔秒数"
                min={60}
                max={86400}
                value={everySeconds}
                onChange={(value) => setEverySeconds(value ?? 3600)}
              />
            )}
            <Input
              aria-label="计划时区"
              value={timeZone}
              onChange={(e) => setTimeZone(e.target.value)}
              placeholder="例如 Asia/Shanghai"
            />
            <Select
              aria-label="重叠策略"
              value={overlap}
              onChange={setOverlap}
              options={[
                { value: "skip", label: "跳过重叠运行" },
                { value: "buffer_one", label: "最多缓冲一次" },
              ]}
            />
            <Space>
              <InputNumber
                aria-label="停机补发秒数上限"
                min={60}
                max={86400}
                value={catchupSeconds}
                onChange={(value) => setCatchupSeconds(value ?? 300)}
              />
              <InputNumber
                aria-label="单次补跑数量上限"
                min={0}
                max={100}
                value={backfillLimit}
                onChange={(value) => setBackfillLimit(value ?? 10)}
              />
            </Space>
            <Text type="secondary">本入口用于既有验收快照。正式员工请使用上方员工计划入口。</Text>
            <Input
              aria-label="计划操作原因"
              placeholder="填写本次操作原因"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={512}
            />
            <Button
              type="primary"
              loading={create.isPending}
              disabled={!selectedArtifactVersion || !goal.trim() || !reason.trim()}
              onClick={submitCreate}
            >
              创建暂停计划
            </Button>
            {formError ? <Alert type="error" title={formError} /> : null}
            {create.isError && create.variables ? (
              <Button onClick={() => create.mutate(create.variables)}>用原请求标识重试创建</Button>
            ) : null}
            {create.isError ? <Alert type="error" title={create.error.message} /> : null}
            {create.isSuccess ? (
              <Alert type="success" title="计划已保存为暂停，启用需单独授权操作。" />
            ) : null}
          </Space>
        </Card>
      ) : null}
      {schedule ? (
        <Card title="计划控制（先接收命令，再查看真实运行）">
          <Space orientation="vertical" className="form-stack">
            <Input
              aria-label="控制操作原因"
              placeholder="填写操作原因"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={512}
            />
            <Space wrap>
              {schedule.status === "paused" && actionCandidates.includes("schedule:enable") ? (
                <Button
                  disabled={!reason.trim() || !!unresolved}
                  onClick={() => submitControl("enable")}
                >
                  启用／恢复
                </Button>
              ) : null}
              {(schedule.status === "enabled" || (formal && schedule.status === "paused")) &&
              manageable ? (
                <Button
                  disabled={!reason.trim() || (formal ? control.isPending : !!unresolved)}
                  onClick={() => submitControl("pause")}
                >
                  暂停后续触发
                </Button>
              ) : null}
              {schedule.status !== "deleted" && actionCandidates.includes("schedule:trigger") ? (
                <Button
                  disabled={!reason.trim() || !!unresolved}
                  onClick={() => submitControl("trigger")}
                >
                  手动运行一次
                </Button>
              ) : null}
              {schedule.status !== "deleted" && manageable ? (
                <Button
                  danger
                  disabled={!reason.trim() || (formal ? control.isPending : !!unresolved)}
                  onClick={() => submitControl("delete")}
                >
                  删除计划
                </Button>
              ) : null}
            </Space>
            {manageable &&
            schedule.status !== "deleted" &&
            "task" in schedule.current_revision.task_template ? (
              <FormalScheduleEditor
                principal={principal}
                schedule={schedule}
                onAccepted={acceptedFormal}
              />
            ) : null}
            {manageable &&
            schedule.status !== "deleted" &&
            !("task" in schedule.current_revision.task_template) ? (
              <Space orientation="vertical" className="form-stack">
                <Input
                  aria-label="修订任务目标"
                  placeholder="新的任务目标"
                  value={revisionGoal}
                  onChange={(e) => setRevisionGoal(e.target.value)}
                  maxLength={2000}
                />
                <Button
                  disabled={!revisionGoal.trim() || !reason.trim() || !!unresolved}
                  loading={revise.isPending}
                  onClick={() =>
                    revise.mutate({
                      scheduleId: schedule.id,
                      version,
                      goal: revisionGoal.trim(),
                      reason: reason.trim(),
                      key: crypto.randomUUID(),
                    })
                  }
                >
                  提交新修订
                </Button>
              </Space>
            ) : null}
            {schedule.status !== "deleted" && actionCandidates.includes("schedule:backfill") ? (
              <Space orientation="vertical" className="form-stack">
                <Text>有界补跑：窗口须已过去，数量受当前修订上限控制。</Text>
                <input
                  aria-label="补跑开始时间"
                  type="datetime-local"
                  value={backfillStart}
                  onChange={(e) => setBackfillStart(e.target.value)}
                />
                <input
                  aria-label="补跑结束时间"
                  type="datetime-local"
                  value={backfillEnd}
                  onChange={(e) => setBackfillEnd(e.target.value)}
                />
                <Button
                  disabled={!reason.trim() || !backfillStart || !backfillEnd || !!unresolved}
                  loading={backfill.isPending}
                  onClick={submitBackfill}
                >
                  提交补跑
                </Button>
              </Space>
            ) : null}
            {receiptTarget ? (
              <Text>
                控制回执 {receiptTarget.commandId}：{receipt.data?.status ?? "查询中"}
              </Text>
            ) : null}
            {receipt.data?.error_code ? (
              <Alert type="warning" title={`回执原因：${receipt.data.error_code}`} />
            ) : null}
            {formError ? <Alert type="error" title={formError} /> : null}
            {receipt.isError ? <Alert type="error" title={receipt.error.message} /> : null}
            {[control, revise, backfill].map((mutation, index) =>
              mutation.isError ? (
                <Alert key={index} type="error" title={mutation.error.message} />
              ) : null,
            )}
            {control.isError && control.variables ? (
              <Button onClick={() => control.mutate(control.variables)}>
                用原请求标识重试控制
              </Button>
            ) : null}
            {revise.isError && revise.variables ? (
              <Button onClick={() => revise.mutate(revise.variables)}>用原请求标识重试修订</Button>
            ) : null}
            {backfill.isError && backfill.variables ? (
              <Button onClick={() => backfill.mutate(backfill.variables)}>
                用原请求标识重试补跑
              </Button>
            ) : null}
            <Text type="secondary">
              {formal ? "停止请求待确认时会阻止新增任务；历史未知请求继续保留。" : ""}
              “已接收”仅表示 Temporal
              接受控制命令；是否实际启动或完成，请查看上方运行记录。删除不取消已运行任务。
            </Text>
            <Button onClick={() => void refresh()}>核对最新状态</Button>
          </Space>
        </Card>
      ) : null}
    </section>
  );
}

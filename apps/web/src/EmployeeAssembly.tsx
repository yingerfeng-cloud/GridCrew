import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  List,
  Select,
  Space,
  Steps,
  Tag,
  Typography,
} from "antd";
import { useRef, useState } from "react";

import { GridCrewApiError } from "./api";
import { CreateAssemblyEmployee } from "./CreateAssemblyEmployee";
import { CandidateEvaluationPreview } from "./CandidateEvaluationPreview";
import { CandidateSandboxTest } from "./CandidateSandboxTest";
import { EvaluationRuns } from "./EvaluationRuns";
import { PublicationFundingCheck } from "./PublicationFundingCheck";
import { CandidateHistory } from "./CandidateHistory";
import { AssemblyGovernance } from "./AssemblyGovernance";
import { EmployeeRoster } from "./EmployeeRoster";
import { AssemblyDependencies } from "./AssemblyDependencies";
import {
  buildAssemblyCandidate,
  createAssemblyDraft,
  listAssemblyDrafts,
  listAssemblyEmployees,
  loadAssemblyChoices,
  loadAssemblyDraft,
  loadAssemblyPosition,
  referenceKey,
  saveAssemblyDraft,
  type AssemblyContent,
  type AssetReference,
  type Capability,
  type ChoiceField,
  type DraftView,
  type Employee,
} from "./assemblyApi";

const { Paragraph, Text, Title } = Typography;
const stages = [
  "岗位模板",
  "员工身份",
  "职责边界",
  "执行能力",
  "资料与工具",
  "运行治理",
  "候选沙箱",
  "评测与发布",
];
const labels: Record<ChoiceField, string> = {
  workflow: "任务流程",
  skills: "员工技能",
  tools: "工具",
  connectors: "连接器",
  environments: "连接环境",
  knowledge: "知识快照",
  model_policy: "模型与费用策略",
  autonomy_policy: "自治策略",
  memory_policy: "记忆策略",
  data_scope_policy: "数据范围策略",
  prompt: "职责指令",
  permission_policies: "权限策略",
};
const multiple = new Set<ChoiceField>([
  "skills",
  "tools",
  "connectors",
  "environments",
  "knowledge",
  "permission_policies",
]);

export function normalizedAssemblyContent(content: AssemblyContent): AssemblyContent {
  const clean = (values?: string[]) => (values ?? []).map((v) => v.trim()).filter(Boolean);
  return {
    ...content,
    responsibilities: clean(content.responsibilities),
    prohibited_goals: clean(content.prohibited_goals),
    escalation_rules: clean(content.escalation_rules),
  };
}

export function candidateMissing(content: AssemblyContent): string[] {
  const value = normalizedAssemblyContent(content);
  const missing: string[] = [];
  if (!value.responsibilities?.length) missing.push("职责");
  if (!value.prohibited_goals?.length) missing.push("禁区");
  if (!value.skills?.length) missing.push("员工技能");
  for (const key of [
    "workflow",
    "model_policy",
    "autonomy_policy",
    "memory_policy",
    "data_scope_policy",
    "prompt",
  ] as const) {
    if (!value[key]) missing.push(labels[key]);
  }
  if (!value.permission_policies?.length) missing.push("权限策略");
  return missing;
}

function explanation(error: Error): string {
  if (error instanceof GridCrewApiError && error.code === "GC-CONFLICT-VERSION") {
    return "草稿已被其他人修改。本地内容已保留，请重新载入后合并修改。";
  }
  return error.message;
}

function AssetSelect({
  field,
  employee,
  principal,
  actions,
  content,
  onChange,
  disabled,
}: {
  field: ChoiceField;
  employee: Employee;
  principal: CurrentPrincipal;
  actions: string[];
  content: AssemblyContent;
  onChange: (content: AssemblyContent) => void;
  disabled: boolean;
}) {
  const readAction: Record<ChoiceField, string> = {
    workflow: "workflow_definition:read",
    skills: "skill:read",
    tools: "tool:read",
    connectors: "connector:read",
    environments: "connector:read",
    knowledge: "knowledge_snapshot:read",
    model_policy: "model_policy:read",
    autonomy_policy: "autonomy_policy:read",
    memory_policy: "memory_policy:read",
    data_scope_policy: "data_scope_policy:read",
    prompt: "prompt_template:read",
    permission_policies: "policy:read",
  };
  const canRead = actions.includes(readAction[field]);
  const [requested, setRequested] = useState(false);
  const choices = useQuery({
    queryKey: [
      "assembly-choices",
      employee.tenant_id,
      employee.organization_id,
      principal.principal_id,
      field,
    ],
    queryFn: () => loadAssemblyChoices(field, employee),
    enabled: canRead && requested,
  });
  const value = content[field];
  const values = Array.isArray(value) ? value : value ? [value] : [];
  const refs = values.map((v) => ("reference" in v ? v.reference : v));
  const options =
    (canRead && !choices.isError ? choices.data : undefined)?.map((choice) => ({
      value: referenceKey(choice.reference),
      label: choice.label,
    })) ?? [];
  // Historical pins remain visible even when current read permissions crop their selection list.
  for (const ref of refs) {
    if (!options.some((option) => option.value === referenceKey(ref))) {
      options.push({ value: referenceKey(ref), label: `已保存版本 v${ref.version}` });
    }
  }
  function choose(selected: string | string[] | undefined) {
    const keys = Array.isArray(selected) ? selected : selected ? [selected] : [];
    const selectedValues = keys
      .map((key) => {
        const choice = choices.data?.find((v) => referenceKey(v.reference) === key);
        if (choice) return choice.dependency ?? choice.reference;
        return values.find((v) => referenceKey("reference" in v ? v.reference : v) === key);
      })
      .filter((v): v is AssetReference | Capability => Boolean(v));
    onChange({
      ...content,
      [field]: multiple.has(field) ? selectedValues : (selectedValues[0] ?? null),
    });
  }
  return (
    <div className="assembly-field">
      <label htmlFor={`assembly-${field}`}>{labels[field]}</label>
      <Select
        id={`assembly-${field}`}
        aria-label={labels[field]}
        style={{ width: "100%" }}
        mode={multiple.has(field) ? "multiple" : undefined}
        allowClear
        showSearch
        optionFilterProp="label"
        value={
          multiple.has(field) ? refs.map(referenceKey) : refs[0] ? referenceKey(refs[0]) : undefined
        }
        options={options}
        onChange={choose}
        onOpenChange={(open) => {
          if (open && canRead) setRequested(true);
        }}
        loading={canRead && choices.isLoading}
        disabled={disabled || !canRead || choices.isError}
        placeholder="选择实际已保存的版本"
        notFoundContent={choices.isLoading ? "正在载入" : "没有可选版本"}
      />
      {!canRead ? (
        <Alert type="info" title={`当前身份缺少${labels[field]}读取权限`} />
      ) : choices.isError ? (
        <Alert
          type="error"
          title={`${labels[field]}载入失败`}
          description={choices.error.message}
          action={<Button onClick={() => void choices.refetch()}>重试</Button>}
        />
      ) : null}
    </div>
  );
}

function DraftEditor({
  initial,
  employee,
  principal,
  canManage,
  actions,
  onSaved,
  onClose,
}: {
  initial: DraftView;
  employee: Employee;
  principal: CurrentPrincipal;
  canManage: boolean;
  actions: string[];
  onSaved: (value: DraftView) => void;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(initial);
  const [content, setContent] = useState(initial.snapshot.content);
  const [step, setStep] = useState(0);
  const [reason, setReason] = useState("");
  const saveAttempt = useRef<{ payload: string; key: string } | null>(null);
  const buildAttempt = useRef<{ payload: string; key: string } | null>(null);
  const position = useQuery({
    queryKey: ["assembly-position", principal.selected_tenant_id, employee.position_id],
    queryFn: () => loadAssemblyPosition(employee.position_id),
  });
  const clean = normalizedAssemblyContent(content);
  const dirty = JSON.stringify(clean) !== JSON.stringify(draft.snapshot.content);
  const missing = candidateMissing(content);

  const save = useMutation({
    mutationFn: () => {
      const request = {
        draft_id: draft.snapshot.draft_id,
        revision: draft.current_revision,
        content: clean,
        reason: reason.trim(),
      };
      const payload = JSON.stringify(request);
      if (saveAttempt.current?.payload !== payload)
        saveAttempt.current = { payload, key: crypto.randomUUID() };
      return saveAssemblyDraft(
        draft,
        clean,
        request.reason,
        principal.csrf_token,
        saveAttempt.current.key,
      );
    },
    onSuccess: (value) => {
      setDraft(value);
      setContent(value.snapshot.content);
      saveAttempt.current = null;
      onSaved(value);
    },
  });
  const build = useMutation({
    mutationFn: () => {
      if (dirty || missing.length) throw new Error("请先保存完整草稿");
      const payload = JSON.stringify({
        id: draft.snapshot.draft_id,
        revision: draft.current_revision,
        reason: reason.trim(),
      });
      if (buildAttempt.current?.payload !== payload)
        buildAttempt.current = { payload, key: crypto.randomUUID() };
      return buildAssemblyCandidate(
        draft,
        reason.trim(),
        principal.csrf_token,
        buildAttempt.current.key,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["assembly-candidates", principal.selected_tenant_id, employee.id],
      });
    },
  });
  const reload = useMutation({
    mutationFn: () => loadAssemblyDraft(draft.snapshot.draft_id),
    onSuccess: (value) => {
      setDraft(value);
      setContent(value.snapshot.content);
      save.reset();
      build.reset();
      onSaved(value);
    },
  });
  const busy = save.isPending || build.isPending || reload.isPending;
  const fields =
    step === 3
      ? (["workflow", "skills"] as const)
      : step === 4
        ? (["knowledge", "environments", "tools", "connectors"] as const)
        : step === 5
          ? ([
              "prompt",
              "model_policy",
              "autonomy_policy",
              "memory_policy",
              "data_scope_policy",
              "permission_policies",
            ] as const)
          : [];

  return (
    <Card
      className="assembly-editor"
      title={`${draft.snapshot.employee.display_name} · 草稿修订 ${draft.current_revision}`}
    >
      <Steps
        size="small"
        current={step}
        onChange={busy ? undefined : setStep}
        items={stages.map((title) => ({ title }))}
      />
      <div className="assembly-step" aria-label={stages[step]}>
        {step === 0 ? (
          <>
            <Title level={4}>已绑定岗位模板</Title>
            {position.isError ? (
              <Alert type="error" title="岗位模板载入失败" description={position.error.message} />
            ) : (
              <Card loading={position.isLoading}>
                {position.data &&
                position.data.position.version !== draft.snapshot.content.position.version ? (
                  <Alert
                    type="warning"
                    title="员工岗位已更新"
                    description="当前岗位与此草稿锁定版本不同，请基于新岗位另建草稿。下方显示员工当前模板。"
                  />
                ) : null}
                <Text strong>{position.data?.template.name}</Text>
                <Paragraph>
                  模板版本 {position.data?.template.version} · 岗位版本{" "}
                  {draft.snapshot.content.position.version}
                </Paragraph>
                <List
                  dataSource={position.data?.template.responsibilities ?? []}
                  renderItem={(item) => <List.Item>{item}</List.Item>}
                />
              </Card>
            )}
            <Paragraph type="secondary">
              岗位不自动授予权限。此草稿使用已保存员工的岗位；变更岗位后需要重新保存草稿。
            </Paragraph>
          </>
        ) : null}
        {step === 1 ? (
          <Descriptions column={1}>
            <Descriptions.Item label="员工">
              {draft.snapshot.employee.display_name}
            </Descriptions.Item>
            <Descriptions.Item label="员工标识">
              {draft.snapshot.employee.business_key}
            </Descriptions.Item>
            <Descriptions.Item label="身份来源">已保存的员工记录</Descriptions.Item>
            <Descriptions.Item label="责任人">
              {draft.snapshot.employee.owner_principal_id}
            </Descriptions.Item>
          </Descriptions>
        ) : null}
        {step === 2
          ? (
              [
                ["responsibilities", "可接受的职责"],
                ["prohibited_goals", "禁止接受的目标"],
                ["escalation_rules", "需要升级处理的情况"],
              ] as const
            ).map(([field, label]) => (
              <div className="assembly-field" key={field}>
                <label htmlFor={`assembly-${field}`}>{label}（每行一项）</label>
                <Input.TextArea
                  id={`assembly-${field}`}
                  aria-label={label}
                  rows={4}
                  maxLength={64000}
                  disabled={!canManage || busy}
                  value={(content[field] ?? []).join("\n")}
                  onChange={(e) => setContent({ ...content, [field]: e.target.value.split("\n") })}
                />
              </div>
            ))
          : null}
        {fields.map((field) => (
          <AssetSelect
            key={field}
            field={field}
            employee={employee}
            principal={principal}
            actions={actions}
            content={content}
            onChange={setContent}
            disabled={!canManage || busy}
          />
        ))}
        {step === 3 || step === 4 ? (
          <AssemblyDependencies
            content={content}
            employee={employee}
            principal={principal}
            actions={actions}
            stage={step === 3 ? "capabilities" : "resources"}
          />
        ) : null}
        {step === 5 ? (
          <AssemblyGovernance
            content={content}
            employee={employee}
            principal={principal}
            actions={actions}
          />
        ) : null}
        {step === 6 ? (
          <>
            <Title level={4}>冻结评测候选</Title>
            <Paragraph>
              使用当前已保存修订锁定依赖，并创建独立评测身份和空间。构建候选不会运行评测。
            </Paragraph>
            {missing.length ? (
              <Alert
                type="info"
                title="草稿尚未完整"
                description={`还需配置：${missing.join("、")}`}
              />
            ) : null}
            <Button
              onClick={() => build.mutate()}
              loading={build.isPending}
              disabled={!canManage || busy || dirty || Boolean(missing.length) || !reason.trim()}
            >
              构建候选
            </Button>
            {build.isError ? (
              <Alert type="error" title="候选构建失败" description={explanation(build.error)} />
            ) : null}
            {build.data ? (
              <Card title={`候选版本 ${build.data.snapshot.release_version}`}>
                <Descriptions column={1}>
                  <Descriptions.Item label="来源草稿">
                    修订 {build.data.snapshot.draft_revision}
                  </Descriptions.Item>
                  <Descriptions.Item label="锁定依赖">
                    {build.data.snapshot.dependency_manifest.nodes.length} 个版本
                  </Descriptions.Item>
                  <Descriptions.Item label="隔离空间与身份">已建立</Descriptions.Item>
                  <Descriptions.Item label="评测">在评测与发布步骤查询已登记运行</Descriptions.Item>
                  <Descriptions.Item label="发布">在评测与发布步骤核对发布回执</Descriptions.Item>
                  <Descriptions.Item label="候选摘要">
                    <Text copyable>{build.data.checksum}</Text>
                  </Descriptions.Item>
                </Descriptions>
              </Card>
            ) : null}
            {build.data ? (
              <CandidateSandboxTest
                principal={principal}
                candidate={build.data}
                actions={actions}
              />
            ) : null}
          </>
        ) : null}
        {step === 7 ? (
          <>
            <Title level={4}>评测与发布</Title>
            <Alert
              type="info"
              title="选择评测结果后可提交发布核验"
              description="已保存结果仍需核验当前权限和来源。草稿、候选须通过全部发布门禁后才能入职。"
            />
            {build.data ? (
              <>
                <CandidateEvaluationPreview
                  key={`${build.data.release_id}:${build.data.checksum}`}
                  principal={principal}
                  candidate={build.data}
                  actions={actions}
                />
                <EvaluationRuns
                  key={`runs:${principal.selected_tenant_id}:${principal.principal_id}:${build.data.release_id}:${build.data.checksum}`}
                  principal={principal}
                  candidate={build.data}
                  actions={actions}
                />
                <PublicationFundingCheck
                  candidate={build.data}
                  principal={principal}
                  actions={actions}
                />
              </>
            ) : null}
            <Space>
              <Button href={`#employee-workspace-governance-${employee.id}`}>
                查看入职与空间版本
              </Button>
            </Space>
          </>
        ) : null}
      </div>
      <div className="assembly-field">
        <label htmlFor="assembly-reason">本次修改或构建说明</label>
        <Input
          id="assembly-reason"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={512}
          disabled={busy || !canManage}
        />
      </div>
      <Space wrap>
        <Button onClick={onClose} disabled={busy || dirty}>
          返回草稿列表
        </Button>
        <Button
          type="primary"
          onClick={() => save.mutate()}
          loading={save.isPending}
          disabled={!canManage || busy || !dirty || !reason.trim()}
        >
          保存草稿
        </Button>
        <Button onClick={() => reload.mutate()} disabled={busy || dirty}>
          重新载入
        </Button>
        {dirty ? (
          <Button
            disabled={busy}
            onClick={() => {
              setContent(draft.snapshot.content);
              save.reset();
            }}
          >
            撤销本地修改
          </Button>
        ) : null}
        <Tag>{dirty ? "有未保存修改" : "当前内容已保存"}</Tag>
        <Button disabled={step === 0 || busy} onClick={() => setStep(step - 1)}>
          上一步
        </Button>
        <Button disabled={step === 7 || busy} onClick={() => setStep(step + 1)}>
          下一步
        </Button>
      </Space>
      {save.isError ? (
        <Alert type="error" title="保存失败" description={explanation(save.error)} />
      ) : null}
      {save.isSuccess ? (
        <Alert type="success" title={`草稿修订 ${save.data.current_revision} 已保存`} />
      ) : null}
      {reload.isError ? (
        <Alert type="error" title="载入失败" description={reload.error.message} />
      ) : null}
    </Card>
  );
}

function EmployeeDrafts({
  employee,
  principal,
  canManage,
  actions,
  onLockChange,
  initialDraft,
}: {
  employee: Employee;
  principal: CurrentPrincipal;
  canManage: boolean;
  actions: string[];
  onLockChange: (locked: boolean) => void;
  initialDraft?: DraftView;
}) {
  const queryClient = useQueryClient();
  const [opened, setOpened] = useState<DraftView | undefined>(initialDraft);
  const [editorGeneration, setEditorGeneration] = useState(0);
  const createKey = useRef(crypto.randomUUID());
  const drafts = useQuery({
    queryKey: ["assembly-drafts", employee.tenant_id, employee.id],
    queryFn: () => listAssemblyDrafts(employee.id),
  });
  const create = useMutation({
    onMutate: () => onLockChange(true),
    onError: () => onLockChange(false),
    mutationFn: () => createAssemblyDraft(employee.id, principal.csrf_token, createKey.current),
    onSuccess: (value) => {
      setOpened(value);
      setEditorGeneration((v) => v + 1);
      createKey.current = crypto.randomUUID();
      void queryClient.invalidateQueries({
        queryKey: ["assembly-drafts", employee.tenant_id, employee.id],
      });
    },
  });
  const open = useMutation({
    onMutate: () => onLockChange(true),
    onError: () => onLockChange(false),
    mutationFn: loadAssemblyDraft,
    onSuccess: (value) => {
      setOpened(value);
      setEditorGeneration((v) => v + 1);
    },
  });
  return (
    <>
      {opened ? (
        <DraftEditor
          key={editorGeneration}
          initial={opened}
          employee={employee}
          principal={principal}
          canManage={canManage}
          actions={actions}
          onClose={() => {
            setOpened(undefined);
            onLockChange(false);
          }}
          onSaved={() =>
            void queryClient.invalidateQueries({
              queryKey: ["assembly-drafts", employee.tenant_id, employee.id],
            })
          }
        />
      ) : (
        <>
          <Button
            type="primary"
            onClick={() => create.mutate()}
            loading={create.isPending}
            disabled={!canManage || open.isPending}
          >
            新建装配草稿
          </Button>
          {create.isError ? (
            <Alert type="error" title="创建失败" description={create.error.message} />
          ) : null}
          {open.isError ? (
            <Alert type="error" title="载入失败" description={open.error.message} />
          ) : null}
          {drafts.isError ? (
            <Alert type="error" title="草稿列表载入失败" description={drafts.error.message} />
          ) : (
            <List
              loading={drafts.isLoading}
              dataSource={drafts.data ?? []}
              locale={{ emptyText: "尚无装配草稿" }}
              renderItem={(item) => (
                <List.Item
                  actions={[
                    <Button
                      key="open"
                      onClick={() => open.mutate(item.snapshot.draft_id)}
                      disabled={open.isPending || create.isPending}
                    >
                      继续装配
                    </Button>,
                  ]}
                >
                  <List.Item.Meta
                    title={`草稿修订 ${item.current_revision}`}
                    description={
                      item.snapshot.content.responsibilities?.join("；") || "职责尚待配置"
                    }
                  />
                </List.Item>
              )}
            />
          )}
        </>
      )}
    </>
  );
}

export function EmployeeAssembly({
  principal,
  actionCandidates,
}: {
  principal: CurrentPrincipal;
  actionCandidates: string[];
}) {
  const [employeeId, setEmployeeId] = useState<string>();
  const [showCreate, setShowCreate] = useState(false);
  const [created, setCreated] = useState<{ employee: Employee; draft: DraftView }>();
  const [editorLocked, setEditorLocked] = useState(false);
  const readable =
    actionCandidates.includes("employee_assembly:read") && principal.selected_tenant_id !== null;
  const employees = useQuery({
    queryKey: ["assembly-employees", principal.selected_tenant_id, principal.principal_id],
    queryFn: listAssemblyEmployees,
    enabled: readable && actionCandidates.includes("digital_employee:read"),
  });
  const visibleEmployees =
    readable && actionCandidates.includes("digital_employee:read") && !employees.isError
      ? (employees.data?.filter((v) => v.tenant_id === principal.selected_tenant_id) ?? [])
      : [];
  const employee = visibleEmployees.find((v) => v.id === employeeId);
  return (
    <section className="platform-section platform-section--wide" aria-label="数字员工装配">
      <div className="section-heading">
        <Title level={2}>数字员工装配</Title>
        <Tag color="blue">草稿与候选</Tag>
      </div>
      {!readable ? (
        <Alert type="info" title="当前身份尚未获得员工装配读取权限" />
      ) : (
        <Card>
          {actionCandidates.includes("position_template:read") && !employeeId ? (
            <>
              <Button onClick={() => setShowCreate((v) => !v)}>
                {showCreate ? "返回已保存员工" : "从模板创建员工"}
              </Button>
              {showCreate ? (
                <CreateAssemblyEmployee
                  principal={principal}
                  actions={actionCandidates}
                  onCreated={(value) => {
                    setCreated(value);
                    setEmployeeId(value.employee.id);
                    setEditorLocked(true);
                    setShowCreate(false);
                  }}
                />
              ) : null}
            </>
          ) : null}
          <EmployeeRoster
            principal={principal}
            actions={actionCandidates}
            employees={visibleEmployees}
            loading={employees.isLoading}
            error={employees.error}
            selectedId={employeeId}
            locked={editorLocked || showCreate}
            onSelect={setEmployeeId}
            onRefresh={() => void employees.refetch()}
          />
          <label htmlFor="assembly-employee">选择已保存的员工</label>
          <Select
            id="assembly-employee"
            aria-label="选择已保存的员工"
            style={{ width: "100%" }}
            loading={employees.isLoading}
            value={employeeId}
            onChange={setEmployeeId}
            disabled={
              editorLocked || showCreate || !actionCandidates.includes("digital_employee:read")
            }
            placeholder="选择员工开始装配"
            options={visibleEmployees.map((v) => ({
              value: v.id,
              label: v.display_name,
            }))}
          />
          {employee ? (
            <>
              {employee.status === "disabled" ? (
                <Alert
                  type="info"
                  title="此员工已停用"
                  description="可以查看已保存草稿和候选历史，当前界面不开放草稿修改。"
                />
              ) : null}
              <EmployeeDrafts
                key={employee.id}
                employee={employee}
                principal={principal}
                canManage={
                  employee.status === "active" &&
                  actionCandidates.includes("employee_assembly:manage")
                }
                actions={actionCandidates}
                onLockChange={setEditorLocked}
                initialDraft={created?.employee.id === employee.id ? created.draft : undefined}
              />
              <CandidateHistory
                key={`history-${employee.id}`}
                principal={principal}
                employeeId={employee.id}
                organizationId={employee.organization_id}
                onGovernanceChanged={() => void employees.refetch()}
                actions={actionCandidates}
              />
            </>
          ) : null}
        </Card>
      )}
    </section>
  );
}

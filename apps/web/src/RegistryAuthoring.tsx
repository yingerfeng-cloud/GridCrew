import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Collapse, Input, InputNumber, Select, Space, Typography } from "antd";
import { useRef, useState } from "react";

import { ScopedObjectForm } from "./ScopedObjectForm";
import {
  createRegistryObject,
  createRegistryVersion,
  registryDependencyChoices,
  registryImplementations,
  type Dependency,
  type Governance,
  type Implementation,
} from "./registryAuthoringApi";
import { registryFamilies, type RegistryKind, type RegistryObject } from "./registryApi";

export const registryManageAction = (kind: RegistryKind) =>
  registryFamilies[kind].action.replace(":read", ":manage");
const lines = (value: string) =>
  value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

export function NewRegistryObjectForm({
  principal,
  kind,
  onCreated,
}: {
  principal: CurrentPrincipal;
  kind: RegistryKind;
  onCreated: (object: RegistryObject) => void;
}) {
  return (
    <ScopedObjectForm
      noun="能力"
      label={registryFamilies[kind].label}
      principal={principal}
      onCreate={(payload, csrf, operation) =>
        createRegistryObject(kind, principal.selected_tenant_id ?? "", payload, csrf, operation)
      }
      onCreated={onCreated}
    />
  );
}

type VersionAttempt = {
  object: RegistryObject;
  implementation: Implementation;
  name: string;
  governance: Governance;
  dependencies: Dependency[];
  reason: string;
  operation: string;
};

export function RegistryVersionEditor({
  object,
  principal,
  onSaved,
}: {
  object: RegistryObject;
  principal: CurrentPrincipal;
  onSaved: () => Promise<unknown>;
}) {
  const identity = `${object.tenant_id}:${principal.principal_id}`;
  const [bindingId, setBindingId] = useState<string>();
  const [name, setName] = useState(object.name);
  const [summary, setSummary] = useState("");
  const [responsibilities, setResponsibilities] = useState("");
  const [forbidden, setForbidden] = useState("");
  const [requiredActions, setRequiredActions] = useState("");
  const [risk, setRisk] = useState<NonNullable<Governance["risk_level"]>>("low");
  const [autonomy, setAutonomy] = useState<NonNullable<Governance["maximum_autonomy"]>>("L1");
  const [timeout, setTimeout] = useState(60);
  const [reason, setReason] = useState("");
  const [selected, setSelected] = useState<Record<string, string>>({});
  const attempt = useRef<VersionAttempt | null>(null);
  const implementations = useQuery({
    queryKey: [
      "registry-authoring-implementations",
      identity,
      object.kind,
      object.organization_id,
      object.workspace_id,
    ],
    queryFn: () =>
      registryImplementations(object.kind, {
        tenant_id: object.tenant_id,
        organization_id: object.organization_id,
        workspace_id: object.workspace_id,
      }),
  });
  const implementation = implementations.isError
    ? undefined
    : implementations.data?.find((item) => item.binding_id === bindingId);
  const choices = useQuery({
    queryKey: ["registry-authoring-dependencies", identity, object.id, implementation],
    queryFn: () => registryDependencyChoices(object, implementation!),
    enabled: Boolean(implementation),
  });
  const save = useMutation({
    mutationFn: () => {
      if (!attempt.current) {
        if (
          !implementation ||
          !name.trim() ||
          !summary.trim() ||
          !reason.trim() ||
          choices.isError ||
          !choices.data
        )
          throw new Error("请选择受控实现，填写版本名称、用途和修改说明，并完成依赖读取");
        const dependencies = implementation.required_bindings.map((requirement) => {
          const key = `${requirement.kind}:${requirement.binding_id}`;
          const choice = choices.data?.[key]?.find(
            (item) =>
              `${item.dependency.reference.object_id}:${item.dependency.reference.version}:${item.dependency.reference.checksum}` ===
              selected[key],
          );
          if (!choice) throw new Error("请为每项必需依赖选择可读取的固定版本");
          return choice.dependency;
        });
        attempt.current = {
          object,
          implementation,
          name: name.trim(),
          governance: {
            summary: summary.trim(),
            responsibilities: lines(responsibilities),
            forbidden_actions: lines(forbidden),
            required_actions: lines(requiredActions),
            risk_level: risk,
            maximum_autonomy: autonomy,
            timeout_seconds: timeout,
          },
          dependencies,
          reason: reason.trim(),
          operation: crypto.randomUUID(),
        };
      }
      const value = attempt.current;
      return createRegistryVersion(
        value.object,
        value.implementation,
        value.name,
        value.governance,
        value.dependencies,
        value.reason,
        principal.csrf_token,
        value.operation,
      );
    },
    onSuccess: async () => {
      await onSaved();
    },
  });
  const locked = save.isPending || attempt.current !== null;
  return (
    <Card size="small" title="保存新的固定版本">
      <Space orientation="vertical" className="form-stack">
        <Typography.Text type="secondary">
          原版本保持不变。实现目录来自服务端安装内容，运行可用性另行验证。保存时会重新核对当前权限、依赖和版本修订。
        </Typography.Text>
        {implementations.isError ? (
          <Alert
            type="error"
            title="受控实现目录读取失败"
            description={implementations.error.message}
            action={<Button onClick={() => void implementations.refetch()}>重试实现目录</Button>}
          />
        ) : null}
        <Select
          aria-label="选择受控实现"
          placeholder="选择服务端受控实现"
          value={implementation?.binding_id}
          disabled={locked || implementations.isError}
          loading={implementations.isLoading}
          options={(implementations.isError ? [] : (implementations.data ?? [])).map((item) => ({
            value: item.binding_id,
            label: item.name,
          }))}
          onChange={(value) => {
            setBindingId(value);
            setSelected({});
          }}
        />
        {implementation ? (
          <Typography.Paragraph>{implementation.summary}</Typography.Paragraph>
        ) : null}
        {implementation && choices.isError ? (
          <Alert
            type="error"
            title="必需依赖读取失败"
            description={choices.error.message}
            action={<Button onClick={() => void choices.refetch()}>重试依赖</Button>}
          />
        ) : null}
        {implementation?.required_bindings.map((requirement, index) => {
          const key = `${requirement.kind}:${requirement.binding_id}`;
          return (
            <Select
              key={`${key}:${choices.isError}`}
              aria-label={`必需依赖 ${index + 1}`}
              placeholder={`选择必需的${registryFamilies[requirement.kind].label}固定版本`}
              disabled={locked || choices.isError}
              loading={choices.isLoading}
              value={choices.isError ? undefined : selected[key]}
              options={(choices.isError ? [] : (choices.data?.[key] ?? [])).map((item) => ({
                value: `${item.dependency.reference.object_id}:${item.dependency.reference.version}:${item.dependency.reference.checksum}`,
                label: item.label,
              }))}
              onChange={(value) => setSelected({ ...selected, [key]: value })}
            />
          );
        })}
        <Input
          aria-label="能力版本名称"
          value={name}
          maxLength={256}
          disabled={locked}
          onChange={(event) => setName(event.target.value)}
        />
        <Input.TextArea
          aria-label="能力版本用途"
          placeholder="能力用途"
          value={summary}
          maxLength={1000}
          disabled={locked}
          onChange={(event) => setSummary(event.target.value)}
        />
        <Input.TextArea
          aria-label="能力职责"
          placeholder="职责，每行一项"
          value={responsibilities}
          disabled={locked}
          onChange={(event) => setResponsibilities(event.target.value)}
        />
        <Input.TextArea
          aria-label="能力禁止动作"
          placeholder="禁止动作，每行一项"
          value={forbidden}
          disabled={locked}
          onChange={(event) => setForbidden(event.target.value)}
        />
        <Collapse
          items={[
            {
              key: "governance",
              label: "权限与执行边界",
              children: (
                <Space orientation="vertical" className="form-stack">
                  <Input.TextArea
                    aria-label="能力所需权限"
                    placeholder="权限动作标识，每行一项；保存时由服务端检查"
                    value={requiredActions}
                    disabled={locked}
                    onChange={(event) => setRequiredActions(event.target.value)}
                  />
                  <Select
                    aria-label="能力风险等级"
                    value={risk}
                    disabled={locked}
                    options={[
                      { value: "low", label: "低风险" },
                      { value: "medium", label: "中风险" },
                      { value: "high", label: "高风险" },
                      { value: "critical", label: "极高风险" },
                    ]}
                    onChange={setRisk}
                  />
                  <Select
                    aria-label="能力最高自治等级"
                    value={autonomy}
                    disabled={locked}
                    options={["L0", "L1", "L2", "L3"].map((value) => ({ value, label: value }))}
                    onChange={setAutonomy}
                  />
                  <InputNumber
                    aria-label="能力执行时限秒数"
                    min={1}
                    max={180}
                    precision={0}
                    value={timeout}
                    disabled={locked}
                    onChange={(value) => setTimeout(value ?? 60)}
                  />
                </Space>
              ),
            },
          ]}
        />
        <Input.TextArea
          aria-label="能力版本修改说明"
          placeholder="本次修改说明"
          value={reason}
          maxLength={512}
          disabled={locked}
          onChange={(event) => setReason(event.target.value)}
        />
        <Button
          type="primary"
          loading={save.isPending}
          disabled={
            save.isSuccess ||
            (!attempt.current &&
              (!implementation || choices.isLoading || choices.isError || implementations.isError))
          }
          onClick={() => save.mutate()}
        >
          {attempt.current && !save.isSuccess ? "重试保存同一版本" : "保存固定版本"}
        </Button>
        {save.isError ? (
          <Alert
            type="error"
            title="新版本尚未确认保存"
            description={`${save.error.message}。可重试同一操作；如需调整，请关闭编辑并重新读取当前版本。`}
          />
        ) : null}
        {save.isSuccess ? (
          <Alert
            type="success"
            title={`固定版本 ${save.data.snapshot.version} 已保存`}
            description="这是版本保存回执，运行、评测和发布资格另行检查。"
          />
        ) : null}
      </Space>
    </Card>
  );
}

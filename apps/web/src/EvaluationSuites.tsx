import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Input, Select, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";

import { listWorkspaces, request } from "./api";
import { suiteOptions } from "./evaluationSuiteApi";

type Schemas = components["schemas"];
type Suite = Schemas["EvaluationSuiteView"];
type Version = Schemas["EvaluationSuiteVersionView"];

export function EvaluationSuites({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const client = useQueryClient();
  const cache = [principal.selected_tenant_id, principal.principal_id];
  const readable =
    Boolean(principal.selected_tenant_id) &&
    actions.includes("evaluation:read") &&
    actions.includes("workspace:read");
  const writable =
    readable &&
    ["evaluation:manage", "model_policy:read", "autonomy_policy:read", "connector:read"].every(
      (v) => actions.includes(v),
    );
  const [selected, setSelected] = useState<Suite>();
  const [historyVersion, setHistoryVersion] = useState(1);
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [datasetId, setDatasetId] = useState<string>();
  const [datasetVersion, setDatasetVersion] = useState(1);
  const [modelKey, setModelKey] = useState<string>();
  const [autonomyKey, setAutonomyKey] = useState<string>();
  const [environmentIds, setEnvironmentIds] = useState<string[]>([]);
  const [position, setPosition] = useState<"source_cite" | "file_verify" | "delivery_review">(
    "source_cite",
  );
  const [businessKey, setBusinessKey] = useState("");
  const [name, setName] = useState("");
  const attempt = useRef<{ body: string; key: string } | null>(null);
  const suites = useQuery({
    queryKey: ["evaluation-suites", ...cache],
    queryFn: () => request<Schemas["EvaluationSuiteList"]>("/api/v1/evaluation-suites?limit=50"),
    enabled: readable,
  });
  const workspaces = useQuery({
    queryKey: ["suite-workspaces", ...cache],
    queryFn: listWorkspaces,
    enabled: writable,
  });
  const workspace = !workspaces.isError
    ? workspaces.data?.items.find(
        (v) => v.id === workspaceId && v.tenant_id === principal.selected_tenant_id,
      )
    : undefined;
  const options = useQuery({
    queryKey: ["suite-options", ...cache, workspaceId],
    queryFn: () => {
      if (!workspace) throw new Error("请先选择空间");
      return suiteOptions(workspace);
    },
    enabled: writable && Boolean(workspace),
  });
  const datasets = useQuery({
    queryKey: ["suite-datasets", ...cache],
    queryFn: () =>
      request<Schemas["EvaluationDatasetList"]>("/api/v1/evaluation-datasets?limit=50"),
    enabled: writable,
  });
  const dataset = !datasets.isError
    ? datasets.data?.items.find(
        (v) =>
          v.id === datasetId &&
          v.tenant_id === principal.selected_tenant_id &&
          v.workspace_id === workspaceId,
      )
    : undefined;
  const dataVersion = useQuery({
    queryKey: ["suite-dataset-version", ...cache, datasetId, datasetVersion],
    queryFn: () =>
      request<Schemas["EvaluationDatasetVersionView"]>(
        `/api/v1/evaluation-datasets/${datasetId}/versions/${datasetVersion}`,
      ),
    enabled: writable && Boolean(dataset),
  });
  const detail = useQuery({
    queryKey: ["suite-version", ...cache, selected?.id, historyVersion],
    queryFn: () =>
      request<Version>(`/api/v1/evaluation-suites/${selected?.id}/versions/${historyVersion}`),
    enabled: readable && Boolean(selected),
  });
  const save = useMutation({
    mutationFn: async () => {
      const model = options.data?.models.find(
        (v) => `${v.reference.object_id}:${v.reference.version}` === modelKey,
      );
      const autonomy = options.data?.autonomy.find(
        (v) => `${v.reference.object_id}:${v.reference.version}` === autonomyKey,
      );
      const environments =
        options.data?.environments
          .filter((v) => environmentIds.includes(`${v.id}:${v.reference.version}`))
          .map((v) => v.reference) ?? [];
      if (
        !writable ||
        !workspace ||
        !dataset ||
        !dataVersion.data ||
        dataVersion.data.snapshot.dataset_id !== dataset.id ||
        dataVersion.data.snapshot.version !== datasetVersion ||
        dataVersion.data.snapshot.workspace_id !== workspace.id ||
        dataVersion.data.snapshot.tenant_id !== principal.selected_tenant_id ||
        dataVersion.isError ||
        options.isError ||
        !model ||
        !autonomy ||
        !environments.length ||
        environments.length !== environmentIds.length
      )
        throw new Error("请确认固定数据集、策略与全部来源环境");
      const definition: Schemas["EvaluationSuiteDefinition"] = {
        dataset: {
          dataset_id: dataset.id,
          version: dataVersion.data.snapshot.version,
          checksum: dataVersion.data.checksum,
        },
        candidate_position_key: position,
        model_policy: model.reference,
        autonomy_policy: autonomy.reference,
        environments,
      };
      const body = JSON.stringify(
        selected
          ? { expected_version: selected.current_version, definition }
          : {
              workspace_id: workspace.id,
              business_key: businessKey.trim(),
              name: name.trim(),
              definition,
            },
      );
      if (attempt.current && attempt.current.body !== body)
        throw new Error("原操作参数已保留，请继续同一提交或重新开始");
      attempt.current ??= { body, key: crypto.randomUUID() };
      const result = await request<Version>(
        selected
          ? `/api/v1/evaluation-suites/${selected.id}/versions`
          : "/api/v1/evaluation-suites",
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": principal.csrf_token,
            "Idempotency-Key": attempt.current.key,
          },
          body,
        },
      );
      if (
        result.suite.tenant_id !== principal.selected_tenant_id ||
        result.snapshot.workspace_id !== workspace.id ||
        result.snapshot.definition.dataset.checksum !== dataVersion.data.checksum ||
        result.snapshot.rules.case_count !== 60 ||
        result.snapshot.rules.complete_rounds !== 3
      )
        throw new Error("套件回执与当前范围、数据集或固定规则不匹配");
      return result;
    },
    onSuccess: (result) => {
      attempt.current = null;
      setSelected(result.suite);
      setHistoryVersion(result.snapshot.version);
      void client.invalidateQueries({ queryKey: ["evaluation-suites", ...cache] });
      void client.invalidateQueries({ queryKey: ["suite-version", ...cache] });
    },
  });
  if (!readable) return null;
  const current =
    !detail.isError &&
    detail.data?.suite.tenant_id === principal.selected_tenant_id &&
    detail.data.suite.id === selected?.id
      ? detail.data
      : undefined;
  const locked = save.isPending || Boolean(attempt.current);
  return (
    <section className="platform-section platform-section--wide" aria-label="评测套件">
      <Card title="评测套件">
        <Typography.Paragraph>
          绑定固定数据集、策略、环境及逐候选规则。配置登记不会启动模型调用，也不表示评测或发布通过。
        </Typography.Paragraph>
        {suites.isError ? (
          <Alert type="error" title="套件载入失败" description={suites.error.message} />
        ) : (
          <Table
            rowKey="id"
            size="small"
            pagination={false}
            loading={suites.isLoading}
            dataSource={suites.data?.items.filter(
              (v) => v.tenant_id === principal.selected_tenant_id,
            )}
            locale={{ emptyText: "暂无可读取的套件" }}
            columns={[
              { title: "套件", dataIndex: "name", key: "name" },
              { title: "当前版本", dataIndex: "current_version", key: "version" },
              {
                title: "操作",
                key: "action",
                render: (_, v) => (
                  <Button
                    disabled={save.isPending}
                    onClick={() => {
                      attempt.current = null;
                      save.reset();
                      setSelected(v);
                      setDatasetId(undefined);
                      setModelKey(undefined);
                      setAutonomyKey(undefined);
                      setEnvironmentIds([]);
                      setWorkspaceId(v.workspace_id);
                      setHistoryVersion(v.current_version);
                    }}
                  >
                    查看套件版本
                  </Button>
                ),
              },
            ]}
          />
        )}
        {selected ? (
          <Select
            aria-label="套件历史版本"
            value={historyVersion}
            disabled={save.isPending}
            options={Array.from({ length: Math.min(selected.current_version, 100) }, (_, i) => ({
              value: selected.current_version - i,
              label: `版本 ${selected.current_version - i}`,
            }))}
            onChange={setHistoryVersion}
          />
        ) : null}
        {detail.isError ? (
          <Alert type="error" title="套件版本读取失败" description={detail.error.message} />
        ) : null}
        {current ? (
          <Space orientation="vertical" className="form-stack">
            <Descriptions column={1} title="固定套件配置">
              <Descriptions.Item label="配置摘要">{current.checksum}</Descriptions.Item>
              <Descriptions.Item label="数据集摘要">
                {current.snapshot.definition.dataset.checksum}
              </Descriptions.Item>
              <Descriptions.Item label="规则">
                {current.snapshot.rules.case_count} 案例 / {current.snapshot.rules.complete_rounds}{" "}
                轮 / 正常路由至少 {current.snapshot.rules.minimum_correct_routing} /{" "}
                {current.snapshot.rules.normal_cases_per_candidate_round}
              </Descriptions.Item>
              <Descriptions.Item label="规则摘要">
                {current.snapshot.rules.candidate_expectations_checksum}
              </Descriptions.Item>
              <Descriptions.Item label="预算上限">
                {current.snapshot.model_settings.budgets ? (
                  <>
                    {current.snapshot.model_settings.budgets.total / 1000000} /{" "}
                    {current.snapshot.model_settings.budgets.daily / 1000000} /{" "}
                    {current.snapshot.model_settings.budgets.round / 1000000} /{" "}
                    {current.snapshot.model_settings.budgets.task / 1000000} 元
                  </>
                ) : (
                  "未返回预算配置"
                )}
              </Descriptions.Item>
              <Descriptions.Item label="岗位">
                {current.snapshot.definition.candidate_position_key}
              </Descriptions.Item>
              <Descriptions.Item label="固定模型策略">
                {current.snapshot.definition.model_policy.object_id} · 版本{" "}
                {current.snapshot.definition.model_policy.version}
              </Descriptions.Item>
              <Descriptions.Item label="固定自治策略">
                {current.snapshot.definition.autonomy_policy.object_id} · 版本{" "}
                {current.snapshot.definition.autonomy_policy.version}
              </Descriptions.Item>
              <Descriptions.Item label="固定环境">
                {current.snapshot.definition.environments
                  .map((v) => `${v.object_id} · 版本 ${v.version}`)
                  .join("；")}
              </Descriptions.Item>
              <Descriptions.Item label="资格">配置已登记，账户与运行验证待完成</Descriptions.Item>
            </Descriptions>
            {writable ? (
              <Button
                disabled={locked}
                onClick={() => {
                  const definition = current.snapshot.definition;
                  setDatasetId(definition.dataset.dataset_id);
                  setDatasetVersion(definition.dataset.version);
                  setPosition(definition.candidate_position_key);
                  setModelKey(
                    `${definition.model_policy.object_id}:${definition.model_policy.version}`,
                  );
                  setAutonomyKey(
                    `${definition.autonomy_policy.object_id}:${definition.autonomy_policy.version}`,
                  );
                  setEnvironmentIds(
                    definition.environments.map((v) => `${v.object_id}:${v.version}`),
                  );
                }}
              >
                以此固定版本编辑新版本
              </Button>
            ) : null}
          </Space>
        ) : null}
        {writable ? (
          <Space orientation="vertical" className="form-stack">
            <Select
              aria-label="套件目标空间"
              placeholder="选择目标空间"
              value={workspaceId}
              disabled={locked || Boolean(selected)}
              options={
                workspaces.isError
                  ? []
                  : workspaces.data?.items
                      .filter((v) => v.tenant_id === principal.selected_tenant_id)
                      .map((v) => ({ value: v.id, label: v.name }))
              }
              onChange={(id) => {
                setWorkspaceId(id);
                setDatasetId(undefined);
                setEnvironmentIds([]);
                setModelKey(undefined);
                setAutonomyKey(undefined);
              }}
            />
            {!selected ? (
              <>
                <Input
                  aria-label="套件标识"
                  placeholder="套件标识"
                  value={businessKey}
                  maxLength={128}
                  disabled={locked}
                  onChange={(e) => setBusinessKey(e.target.value)}
                />
                <Input
                  aria-label="套件名称"
                  placeholder="套件名称"
                  value={name}
                  maxLength={256}
                  disabled={locked}
                  onChange={(e) => setName(e.target.value)}
                />
              </>
            ) : null}
            <Select
              aria-label="套件岗位"
              value={position}
              disabled={locked}
              onChange={setPosition}
              options={[
                { value: "source_cite", label: "资料引用员" },
                { value: "file_verify", label: "文件核验员" },
                { value: "delivery_review", label: "交付复核员" },
              ]}
            />
            <Select
              aria-label="套件数据集"
              placeholder="选择已登记数据集"
              value={datasetId}
              disabled={locked}
              options={
                datasets.isError
                  ? []
                  : datasets.data?.items
                      .filter(
                        (v) =>
                          v.workspace_id === workspaceId &&
                          v.tenant_id === principal.selected_tenant_id &&
                          v.status === "active",
                      )
                      .map((v) => ({ value: v.id, label: v.name }))
              }
              onChange={(id) => {
                setDatasetId(id);
                setDatasetVersion(1);
              }}
            />
            {dataset ? (
              <Select
                aria-label="套件数据集版本"
                value={datasetVersion}
                disabled={locked}
                options={Array.from({ length: Math.min(dataset.current_version, 100) }, (_, i) => ({
                  value: dataset.current_version - i,
                  label: `版本 ${dataset.current_version - i}`,
                }))}
                onChange={setDatasetVersion}
              />
            ) : null}
            <Select
              aria-label="套件模型策略"
              placeholder="选择模型策略固定版本"
              value={modelKey}
              disabled={locked}
              options={
                options.isError
                  ? []
                  : options.data?.models.map((v) => ({
                      value: `${v.reference.object_id}:${v.reference.version}`,
                      label: v.label,
                    }))
              }
              onChange={setModelKey}
            />
            <Select
              aria-label="套件自治策略"
              placeholder="选择自治策略固定版本"
              value={autonomyKey}
              disabled={locked}
              options={
                options.isError
                  ? []
                  : options.data?.autonomy.map((v) => ({
                      value: `${v.reference.object_id}:${v.reference.version}`,
                      label: v.label,
                    }))
              }
              onChange={setAutonomyKey}
            />
            <Select
              aria-label="套件来源环境"
              mode="multiple"
              placeholder="选择全部固定来源环境"
              value={environmentIds}
              disabled={locked}
              options={
                options.isError
                  ? []
                  : options.data?.environments.map((v) => ({
                      value: `${v.id}:${v.reference.version}`,
                      label: `${v.name} · 版本 ${v.reference.version}`,
                    }))
              }
              onChange={setEnvironmentIds}
            />
            {options.isError ? (
              <Alert type="error" title="策略或环境载入失败" description={options.error.message} />
            ) : null}
            {dataVersion.isError ? (
              <Alert
                type="error"
                title="固定数据集读取失败"
                description={dataVersion.error.message}
              />
            ) : null}
            <Button
              type="primary"
              loading={save.isPending}
              disabled={
                !workspace ||
                !dataset ||
                !modelKey ||
                !autonomyKey ||
                !environmentIds.length ||
                (!selected && (!businessKey.trim() || !name.trim()))
              }
              onClick={() => save.mutate()}
            >
              {selected ? "登记新的套件版本" : "登记套件配置"}
            </Button>
            {save.isError ? (
              <Alert type="error" title="套件登记未完成" description={save.error.message} />
            ) : null}
            {save.data && save.data.suite.tenant_id === principal.selected_tenant_id ? (
              <Alert
                type="success"
                title="套件配置已登记"
                description="尚未启动实际评测或取得发布资格。"
              />
            ) : null}
            <Button
              disabled={save.isPending}
              onClick={() => {
                attempt.current = null;
                save.reset();
                setSelected(undefined);
                setBusinessKey("");
                setName("");
              }}
            >
              开始另一项套件登记
            </Button>
          </Space>
        ) : (
          <Alert type="info" title="套件管理还需管理、模型策略、自治策略和连接器读取权限" />
        )}
      </Card>
    </section>
  );
}

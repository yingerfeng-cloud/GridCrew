import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Descriptions, Input, Select, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";

import { listWorkspaces, request } from "./api";

type Schemas = components["schemas"];
type Dataset = Schemas["EvaluationDatasetView"];
type Version = Schemas["EvaluationDatasetVersionView"];
type Fixture = Schemas["EvaluationFixtureBinding"];

export function EvaluationDatasets({
  principal,
  actions,
}: {
  principal: CurrentPrincipal;
  actions: string[];
}) {
  const client = useQueryClient();
  const readable =
    Boolean(principal.selected_tenant_id) &&
    actions.includes("evaluation:read") &&
    actions.includes("workspace:read");
  const writable = readable && actions.includes("evaluation:manage");
  const [workspaceId, setWorkspaceId] = useState<string>();
  const [selected, setSelected] = useState<Dataset>();
  const [version, setVersion] = useState<number>(1);
  const [businessKey, setBusinessKey] = useState("");
  const [name, setName] = useState("");
  const [choices, setChoices] = useState<Record<string, string>>({});
  const attempt = useRef<{ body: string; key: string } | null>(null);
  const cache = [principal.selected_tenant_id, principal.principal_id];
  const workspaces = useQuery({
    queryKey: ["evaluation-workspaces", ...cache],
    queryFn: listWorkspaces,
    enabled: readable,
  });
  const datasets = useQuery({
    queryKey: ["evaluation-datasets", ...cache],
    queryFn: () =>
      request<Schemas["EvaluationDatasetList"]>("/api/v1/evaluation-datasets?limit=50"),
    enabled: readable,
  });
  const preset = useQuery({
    queryKey: ["evaluation-preset", ...cache, workspaceId],
    queryFn: () =>
      request<Schemas["EvaluationDatasetPreset"]>(
        `/api/v1/evaluation-dataset-presets?workspace_id=${workspaceId}`,
      ),
    enabled: readable && Boolean(workspaceId),
  });
  const sources = useQuery({
    queryKey: ["evaluation-source-options", ...cache],
    queryFn: () =>
      request<Schemas["SourceIntentList"]>("/api/v1/connector-source-intents?limit=50"),
    enabled:
      writable &&
      actions.includes("connector:read") &&
      actions.includes("artifact:read") &&
      actions.includes("evidence:read"),
  });
  const detail = useQuery({
    queryKey: ["evaluation-dataset-version", ...cache, selected?.id, version],
    queryFn: () =>
      request<Version>(`/api/v1/evaluation-datasets/${selected?.id}/versions/${version}`),
    enabled: readable && Boolean(selected),
  });
  const bindings: Fixture[] =
    preset.data?.fixtures.flatMap((f) => {
      const id = choices[`${f.fixture_key}:${f.source_version}`];
      return id
        ? [
            {
              fixture_key: f.fixture_key,
              source_version: f.source_version,
              source_registration_id: id,
            },
          ]
        : [];
    }) ?? [];
  const save = useMutation({
    mutationFn: async () => {
      if (!writable || !workspaceId || !preset.data || bindings.length !== 20)
        throw new Error("请确认空间和全部 20 项真实来源版本");
      const body = JSON.stringify(
        selected
          ? { fixtures: bindings, expected_version: selected.current_version }
          : {
              workspace_id: workspaceId,
              business_key: businessKey.trim(),
              name: name.trim(),
              fixtures: bindings,
            },
      );
      if (attempt.current && attempt.current.body !== body)
        throw new Error("原提交参数已保留，请重试同一操作或重新开始");
      attempt.current ??= { body, key: crypto.randomUUID() };
      const result = await request<Version>(
        selected
          ? `/api/v1/evaluation-datasets/${selected.id}/versions`
          : "/api/v1/evaluation-datasets",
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
        result.dataset.tenant_id !== principal.selected_tenant_id ||
        result.snapshot.workspace_id !== workspaceId ||
        result.snapshot.case_count !== 60 ||
        result.snapshot.preset_checksum !== preset.data.checksum
      )
        throw new Error("数据集回执与当前范围或冻结规格不匹配");
      return result;
    },
    onSuccess: (result) => {
      setSelected(result.dataset);
      setVersion(result.snapshot.version);
      void client.invalidateQueries({ queryKey: ["evaluation-datasets", ...cache] });
      void client.invalidateQueries({ queryKey: ["evaluation-dataset-version", ...cache] });
    },
  });
  const pending = save.isPending;
  const reset = () => {
    attempt.current = null;
    save.reset();
    setSelected(undefined);
    setChoices({});
    setBusinessKey("");
    setName("");
  };
  if (!readable) return null;
  const current =
    !detail.isError &&
    detail.data?.dataset.tenant_id === principal.selected_tenant_id &&
    detail.data.dataset.id === selected?.id
      ? detail.data
      : undefined;
  return (
    <section className="platform-section platform-section--wide" aria-label="评测数据集">
      <Card title="评测数据集">
        <Typography.Paragraph>
          固定 60 个案例和原判定规则，逐项绑定已登记来源。数据集版本登记不代表评测运行或发布通过。
        </Typography.Paragraph>
        {datasets.isError ? (
          <Alert type="error" title="数据集载入失败" description={datasets.error.message} />
        ) : (
          <Table
            rowKey="id"
            size="small"
            pagination={false}
            loading={datasets.isLoading}
            dataSource={datasets.data?.items.filter(
              (v) => v.tenant_id === principal.selected_tenant_id,
            )}
            locale={{ emptyText: "暂无可读取的数据集" }}
            columns={[
              { title: "数据集", dataIndex: "name", key: "name" },
              { title: "当前版本", dataIndex: "current_version", key: "version" },
              {
                title: "操作",
                key: "action",
                render: (_, v) => (
                  <Button
                    disabled={pending}
                    onClick={() => {
                      attempt.current = null;
                      save.reset();
                      setSelected(v);
                      setVersion(v.current_version);
                      setWorkspaceId(v.workspace_id);
                      setChoices({});
                    }}
                  >
                    查看固定版本
                  </Button>
                ),
              },
            ]}
          />
        )}
        {selected ? (
          <Select
            aria-label="数据集历史版本"
            value={version}
            options={Array.from({ length: Math.min(selected.current_version, 100) }, (_, i) => ({
              value: i + 1,
              label: `版本 ${i + 1}`,
            }))}
            onChange={setVersion}
            disabled={pending}
          />
        ) : null}
        {detail.isError ? (
          <Alert type="error" title="版本读取失败" description={detail.error.message} />
        ) : null}
        {current ? (
          <Descriptions column={1} title="固定数据集版本">
            <Descriptions.Item label="版本摘要">{current.checksum}</Descriptions.Item>
            <Descriptions.Item label="冻结规格摘要">
              {current.snapshot.preset_checksum}
            </Descriptions.Item>
            <Descriptions.Item label="案例与来源">
              {current.snapshot.case_count} 个案例 / {current.snapshot.fixtures.length} 个来源版本
            </Descriptions.Item>
            <Descriptions.Item label="资格">已登记来源，运行验证待完成</Descriptions.Item>
          </Descriptions>
        ) : null}
        {writable ? (
          <Space orientation="vertical" className="form-stack">
            <Select
              aria-label="数据集目标空间"
              placeholder="选择目标空间"
              value={workspaceId}
              disabled={pending || Boolean(selected) || Boolean(attempt.current)}
              options={
                workspaces.isError
                  ? []
                  : workspaces.data?.items
                      .filter((v) => v.tenant_id === principal.selected_tenant_id)
                      .map((v) => ({ value: v.id, label: v.name }))
              }
              onChange={(id) => {
                setWorkspaceId(id);
                setChoices({});
              }}
            />
            {!selected ? (
              <>
                <Input
                  aria-label="数据集标识"
                  placeholder="数据集标识"
                  value={businessKey}
                  maxLength={128}
                  disabled={pending || Boolean(attempt.current)}
                  onChange={(e) => setBusinessKey(e.target.value)}
                />
                <Input
                  aria-label="数据集名称"
                  placeholder="数据集名称"
                  value={name}
                  maxLength={256}
                  disabled={pending || Boolean(attempt.current)}
                  onChange={(e) => setName(e.target.value)}
                />
              </>
            ) : null}
            {preset.isError ? (
              <Alert type="error" title="冻结规格载入失败" description={preset.error.message} />
            ) : null}
            {sources.isError ? (
              <Alert type="error" title="来源关联载入失败" description={sources.error.message} />
            ) : null}
            {preset.data && !preset.isError ? (
              <Table
                rowKey={(v) => `${v.fixture_key}:${v.source_version}`}
                size="small"
                pagination={false}
                dataSource={preset.data.fixtures}
                columns={[
                  {
                    title: "固定来源",
                    key: "fixture",
                    render: (_, f) => `${f.display_name} · 版本 ${f.source_version}`,
                  },
                  {
                    title: "已登记来源",
                    key: "source",
                    render: (_, f) => (
                      <Select
                        aria-label={`评测来源 ${f.fixture_key} ${f.source_version}`}
                        placeholder="选择字节已核对的来源"
                        value={choices[`${f.fixture_key}:${f.source_version}`]}
                        disabled={pending || Boolean(attempt.current)}
                        options={
                          sources.isError
                            ? []
                            : sources.data?.items
                                .filter(
                                  (v) =>
                                    v.intent.tenant_id === principal.selected_tenant_id &&
                                    v.intent.actor_id === principal.principal_id &&
                                    v.workspace.id === workspaceId &&
                                    v.source.input.document_key === f.fixture_key &&
                                    v.source.input.document_version === f.source_version &&
                                    v.source.input.expected_checksum === f.checksum &&
                                    v.provenance?.link_status === "active" &&
                                    v.provenance.evidence_verification_status === "verified",
                                )
                                .map((v) => ({
                                  value: v.provenance?.id ?? "",
                                  label: `${v.intent.title} · ${v.provenance?.id}`,
                                }))
                        }
                        onChange={(id) =>
                          setChoices((old) => ({
                            ...old,
                            [`${f.fixture_key}:${f.source_version}`]: id,
                          }))
                        }
                      />
                    ),
                  },
                ]}
              />
            ) : null}
            <Button
              type="primary"
              loading={pending}
              disabled={
                !workspaceId ||
                bindings.length !== 20 ||
                (!selected && (!businessKey.trim() || !name.trim()))
              }
              onClick={() => save.mutate()}
            >
              {selected ? "登记新的数据集版本" : "登记数据集"}
            </Button>
            {save.isError ? (
              <Alert type="error" title="数据集登记未完成" description={save.error.message} />
            ) : null}
            {save.data && save.data.dataset.tenant_id === principal.selected_tenant_id ? (
              <Alert
                type="success"
                title="数据集版本已登记"
                description="来源固定版本已核对；实际评测仍待运行。"
              />
            ) : null}
            <Button disabled={pending} onClick={reset}>
              开始另一项登记
            </Button>
          </Space>
        ) : (
          <Alert type="info" title="当前身份可读取数据集，管理操作另需 evaluation:manage 权限" />
        )}
      </Card>
    </section>
  );
}

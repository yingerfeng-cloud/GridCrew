import { randomUUID } from "node:crypto";
import { expect, test as base, type Locator, type Page, type Response } from "@playwright/test";

import {
  browserEndpoints,
  fieldKinds,
  loadProfile,
  loadSession,
  record,
  roleKeys,
  type BrowserProfile,
  type Choice,
  type ChoiceField,
  type Reference,
} from "./profile.mts";
import { authenticated } from "./session";

const endpoints = browserEndpoints();
const api = endpoints.api;
const labels: Record<ChoiceField, string> = {
  workflow: "任务流程",
  skills: "员工技能",
  tools: "工具",
  connectors: "连接器",
  environments: "连接环境",
  knowledge: "知识快照",
  prompt: "职责指令",
  model_policy: "模型与费用策略",
  autonomy_policy: "自治策略",
  memory_policy: "记忆策略",
  data_scope_policy: "数据范围策略",
  permission_policies: "权限策略",
};

const test = base.extend<{ profile: BrowserProfile }>({
  profile: async ({ baseURL }, provide) => {
    expect(baseURL).toBe(endpoints.web);
    await provide(await loadProfile());
  },
  storageState: async ({ profile }, provide) => {
    // Loading does not authenticate a fabricated identity: the actual API must
    // still validate the real pre-existing session, selected tenant and grants.
    expect(profile.schema_version).toBe(1);
    await provide(await loadSession());
  },
});

async function body(response: Response, status: number): Promise<Record<string, unknown>> {
  // Do not attach raw responses, headers or session data to failure reports.
  expect(response.status()).toBe(status);
  return record(await response.json());
}

function mutation(page: Page, method: string, path: string | RegExp) {
  return page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      url.origin === api &&
      response.request().method() === method &&
      (typeof path === "string" ? url.pathname === path : path.test(url.pathname))
    );
  });
}

async function secureMutation(response: Response, expectedRevision?: number): Promise<void> {
  const headers = await response.request().allHeaders();
  expect(Boolean(headers["x-csrf-token"])).toBe(true);
  expect(
    /^[0-9a-f-]{36}(?:\.(?:position|employee|draft))?$/.test(headers["idempotency-key"] ?? ""),
  ).toBe(true);
  if (expectedRevision !== undefined) expect(headers["if-match"]).toBe(String(expectedRevision));
}

async function choose(page: Page, control: Locator, label: string, search = false): Promise<void> {
  await expect(control).toBeEnabled();
  await control.click();
  if (search) await control.fill(label);
  const option = page.locator(".ant-select-dropdown:visible").getByText(label, { exact: true });
  // The non-searchable platform list virtualizes older and newer versions.
  // Navigate the actual widget so the requested option is rendered before clicking.
  if (!search) {
    for (let index = 0; index < 50 && (await option.count()) === 0; index += 1) {
      await control.press("ArrowDown");
    }
  }
  await expect(option).toHaveCount(1);
  await option.click();
  await control.press("Escape");
}

async function step(region: Locator, title: string): Promise<void> {
  await region.getByText(title, { exact: true }).first().click();
}

async function reopen(page: Page, runKey: string): Promise<Locator> {
  const region = page.getByRole("region", { name: "数字员工装配", exact: true });
  await region.getByRole("textbox", { name: "搜索员工名称或工号", exact: true }).fill(runKey);
  await region.getByRole("button", { name: `查看员工 ${runKey}`, exact: true }).click();
  await region.getByRole("button", { name: "继续装配", exact: true }).click();
  await step(region, "职责边界");
  return region;
}

function sameReference(value: unknown, expected: Reference): void {
  const outer = record(value);
  const ref = "reference" in outer ? record(outer.reference) : outer;
  for (const key of ["kind", "object_id", "version", "checksum", "schema_version"] as const) {
    expect(ref[key]).toBe(key === "schema_version" ? (expected[key] ?? 1) : expected[key]);
  }
  const scope = record(ref.scope);
  expect(scope.tenant_id).toBe(expected.scope.tenant_id);
  expect(scope.organization_id ?? null).toBe(expected.scope.organization_id ?? null);
  expect(scope.workspace_id ?? null).toBe(expected.scope.workspace_id ?? null);
}

function selectedReferences(
  content: Record<string, unknown>,
  choices: Record<ChoiceField, Choice[]>,
): void {
  const arrayFields = new Set<ChoiceField>([
    "skills",
    "tools",
    "connectors",
    "environments",
    "knowledge",
    "permission_policies",
  ]);
  for (const field of Object.keys(fieldKinds) as ChoiceField[]) {
    const values = arrayFields.has(field) ? content[field] : [content[field]];
    if (!Array.isArray(values)) throw new Error("m3.browser.saved_references_missing");
    expect(values.length).toBe(choices[field].length);
    for (const choice of choices[field]) {
      const matches = values.filter((value: unknown) => {
        const outer = record(value);
        const ref = "reference" in outer ? record(outer.reference) : outer;
        return (
          ref.kind === choice.reference.kind &&
          ref.object_id === choice.reference.object_id &&
          ref.version === choice.reference.version
        );
      });
      expect(matches.length).toBe(1);
      sameReference(matches[0], choice.reference);
    }
  }
}

for (const role of roleKeys) {
  test(`${role}: real template, employee, saved draft, reload and immutable candidate`, async ({
    page,
    profile,
  }) => {
    const runKey = `m3-browser-${randomUUID()}`;
    const displayName = `合成浏览器验收 ${role} ${runKey}`;
    const marker = `${runKey}：仅使用合成验收资料。`;
    const choices = profile.roles[role];
    const writes: string[] = [];
    page.on("request", (request) => {
      if (["POST", "PATCH", "PUT", "DELETE"].includes(request.method()))
        writes.push(new URL(request.url()).pathname);
    });
    await authenticated(page, profile, endpoints);
    const region = page.getByRole("region", { name: "数字员工装配", exact: true });
    await expect(region.getByRole("heading", { name: "数字员工装配", exact: true })).toBeVisible();
    await region.getByRole("button", { name: "从模板创建员工", exact: true }).click();

    const catalogResponse = await page.request.get(`${api}/api/v1/platform-position-templates`);
    expect(catalogResponse.status()).toBe(200);
    const catalog = record(await catalogResponse.json());
    if (!Array.isArray(catalog.items)) throw new Error("m3.browser.template_catalog_unavailable");
    const template = catalog.items
      .map(record)
      .filter((item) => item.key === role && typeof item.version === "number")
      .sort((a, b) => Number(b.version) - Number(a.version))[0];
    if (!template || typeof template.name !== "string" || typeof template.version !== "number") {
      throw new Error("m3.browser.template_source_unavailable");
    }
    await choose(
      page,
      region.locator("#assembly-platform-source"),
      `${template.name} · V${template.version}`,
    );
    await region.getByLabel("租户模板标识", { exact: true }).fill(`${runKey}.template`);
    await region.getByLabel("创建或复制说明", { exact: true }).fill("M3 合成资料浏览器装配验收");
    const importing = mutation(page, "POST", "/api/v1/position-templates/platform-imports");
    await region.getByRole("button", { name: "复制到当前租户", exact: true }).click();
    const importedResponse = await importing;
    const imported = await body(importedResponse, 201);
    await secureMutation(importedResponse);
    expect(record(importedResponse.request().postDataJSON()).source).toEqual({
      key: role,
      version: template.version,
      checksum: template.checksum,
    });

    await choose(page, region.locator("#assembly-new-organization"), profile.organization_label);
    await region.getByLabel("员工名称", { exact: true }).fill(displayName);
    await region.getByLabel("员工标识", { exact: true }).fill(runKey);
    const creating = mutation(page, "POST", "/api/v1/digital-employees");
    const opening = mutation(
      page,
      "POST",
      /^\/api\/v1\/digital-employees\/[0-9a-f-]{36}\/assembly-drafts$/,
    );
    const positioning = mutation(page, "POST", "/api/v1/positions");
    await region.getByRole("button", { name: "创建员工并开始装配", exact: true }).click();
    const positionResponse = await positioning;
    const position = await body(positionResponse, 201);
    const positionRequest = record(positionResponse.request().postDataJSON());
    expect(positionRequest.organization_id).toBe(profile.organization_id);
    expect(positionRequest.template_id).toBe(imported.template_id);
    expect(positionRequest.template_version).toBe(imported.version);
    const employeeResponse = await creating;
    const employee = await body(employeeResponse, 201);
    await secureMutation(employeeResponse);
    expect(employee.tenant_id).toBe(profile.tenant_id);
    expect(employee.organization_id).toBe(profile.organization_id);
    expect(employee.business_key).toBe(runKey);
    expect(employee.owner_principal_id).toBe(profile.principal_id);
    expect(employee.position_id).toBe(position.id);
    const draftResponse = await opening;
    const draft = await body(draftResponse, 201);
    await secureMutation(draftResponse);
    const snapshot = record(draft.snapshot);
    expect(record(snapshot.employee).employee_id).toBe(employee.id);
    expect(typeof snapshot.draft_id).toBe("string");
    expect(draft.current_revision).toBe(1);

    await step(region, "员工身份");
    await expect(region.getByText(runKey, { exact: true }).last()).toBeVisible();
    await step(region, "职责边界");
    const escalation = region.getByRole("textbox", { name: "需要升级处理的情况", exact: true });
    const escalationValue = `${await escalation.inputValue()}\n${marker}`;
    await escalation.fill(escalationValue);
    for (const [title, fields] of [
      ["执行能力", ["workflow", "skills"]],
      ["资料与工具", ["knowledge", "environments", "tools", "connectors"]],
      [
        "运行治理",
        [
          "prompt",
          "model_policy",
          "autonomy_policy",
          "memory_policy",
          "data_scope_policy",
          "permission_policies",
        ],
      ],
    ] as const) {
      await step(region, title);
      for (const field of fields) {
        for (const choice of choices[field]) {
          await choose(
            page,
            region.getByRole("combobox", { name: labels[field], exact: true }),
            choice.label,
            true,
          );
        }
      }
    }
    await region
      .getByLabel("本次修改或构建说明", { exact: true })
      .fill("保存合成验收装配及固定依赖");
    const draftPath = `/api/v1/employee-assembly-drafts/${String(snapshot.draft_id)}`;
    const saving = mutation(page, "PATCH", draftPath);
    await region.getByRole("button", { name: "保存草稿", exact: true }).click();
    const savedResponse = await saving;
    const saved = await body(savedResponse, 200);
    await secureMutation(savedResponse, 1);
    expect(saved.current_revision).toBe(2);
    const savedContent = record(record(saved.snapshot).content);
    selectedReferences(savedContent, choices);
    expect(savedContent.escalation_rules).toContain(marker);

    await page.reload();
    await reopen(page, runKey);
    await expect(
      region.getByRole("textbox", { name: "需要升级处理的情况", exact: true }),
    ).toHaveValue(escalationValue.trim());
    const reloaded = await page.request.get(`${api}${draftPath}`);
    expect(reloaded.status()).toBe(200);
    const persisted = record(await reloaded.json());
    expect(persisted.checksum).toBe(saved.checksum);
    expect(persisted.current_revision).toBe(2);
    selectedReferences(record(record(persisted.snapshot).content), choices);

    let candidateRevision = 2;
    let sourceDraftChecksum = persisted.checksum;
    if (role === "file_verify") {
      const concurrent = await page.context().newPage();
      try {
        await authenticated(concurrent, profile, endpoints);
        const other = await reopen(concurrent, runKey);
        const competingValue = `${escalationValue.trim()}\n${runKey}：并发已保存修订。`;
        await other
          .getByRole("textbox", { name: "需要升级处理的情况", exact: true })
          .fill(competingValue);
        await other
          .getByLabel("本次修改或构建说明", { exact: true })
          .fill("保存并发修订，核验旧修订拒绝");
        const competingSave = mutation(concurrent, "PATCH", draftPath);
        await other.getByRole("button", { name: "保存草稿", exact: true }).click();
        const competingResponse = await competingSave;
        const competing = await body(competingResponse, 200);
        await secureMutation(competingResponse, 2);
        expect(competing.current_revision).toBe(3);

        const refocusing = mutation(page, "GET", "/api/v1/me");
        await page.bringToFront();
        // Headless Chromium keeps tabs visible; supply the page-return event.
        await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
        const refocused = await body(await refocusing, 200);
        expect(refocused.principal_id).toBe(profile.principal_id);
        expect(refocused.selected_tenant_id).toBe(profile.tenant_id);
        const staleValue = `${escalationValue.trim()}\n${runKey}：未保存的旧修订编辑。`;
        await region
          .getByRole("textbox", { name: "需要升级处理的情况", exact: true })
          .fill(staleValue);
        await region
          .getByLabel("本次修改或构建说明", { exact: true })
          .fill("旧修订提交应被拒绝且保留本地内容");
        const conflicting = mutation(page, "PATCH", draftPath);
        await region.getByRole("button", { name: "保存草稿", exact: true }).click();
        const conflict = await conflicting;
        expect(conflict.status()).toBe(409);
        await secureMutation(conflict, 2);
        await expect(
          region.getByText("草稿已被其他人修改。本地内容已保留，请重新载入后合并修改。", {
            exact: true,
          }),
        ).toBeVisible();
        await expect(
          region.getByRole("textbox", { name: "需要升级处理的情况", exact: true }),
        ).toHaveValue(staleValue);
        const currentResponse = await page.request.get(`${api}${draftPath}`);
        expect(currentResponse.status()).toBe(200);
        const current = record(await currentResponse.json());
        expect(current.current_revision).toBe(3);
        expect(current.checksum).toBe(competing.checksum);
        sourceDraftChecksum = current.checksum;
        selectedReferences(record(record(current.snapshot).content), choices);

        await region.getByRole("button", { name: "撤销本地修改", exact: true }).click();
        const refreshed = mutation(page, "GET", draftPath);
        await region.getByRole("button", { name: "重新载入", exact: true }).click();
        await body(await refreshed, 200);
        await expect(
          region.getByRole("textbox", { name: "需要升级处理的情况", exact: true }),
        ).toHaveValue(competingValue);
        candidateRevision = 3;
      } finally {
        await concurrent.close();
      }
    }

    await step(region, "候选沙箱");
    await region.getByLabel("本次修改或构建说明", { exact: true }).fill("冻结本次已保存合成候选");
    const building = mutation(page, "POST", `${draftPath}/candidates`);
    await region.getByRole("button", { name: "构建候选", exact: true }).click();
    const candidateResponse = await building;
    const candidate = await body(candidateResponse, 201);
    await secureMutation(candidateResponse, candidateRevision);
    expect(candidate.evaluation_state).toBe("not_started");
    expect(candidate.publication_state).toBe("not_published");
    const frozen = record(candidate.snapshot);
    expect(frozen.draft_revision).toBe(candidateRevision);
    expect(frozen.draft_checksum).toBe(sourceDraftChecksum);
    expect(record(frozen.employee).employee_id).toBe(employee.id);
    selectedReferences(record(frozen.content), choices);
    expect(typeof candidate.checksum).toBe("string");
    const frozenResponse = await page.request.get(
      `${api}/api/v1/employee-releases/${String(candidate.release_id)}/assembly-snapshot`,
    );
    expect(frozenResponse.status()).toBe(200);
    const candidateHistory = record(await frozenResponse.json());
    const storedCandidate = record(candidateHistory.receipt);
    expect(storedCandidate.checksum).toBe(candidate.checksum);
    expect(storedCandidate.snapshot).toEqual(candidate.snapshot);
    await step(region, "评测与发布");
    await expect(region.getByRole("button", { name: "核对评测配置", exact: true })).toBeDisabled();
    await expect(region.getByRole("button", { name: "开始三轮评测", exact: true })).toHaveCount(0);
    await expect(region.getByRole("button", { name: "提交发布核验", exact: true })).toHaveCount(0);
    await expect(
      region.getByRole("button", { name: "激活到所选空间", exact: true }),
    ).toBeDisabled();
    await expect(
      region.getByRole("button", { name: "按所选空间灰度切换", exact: true }),
    ).toBeDisabled();
    expect(
      writes.some((path) => /\/evaluation-runs(?:\/|$)|\/publication-requests(?:\/|$)/.test(path)),
    ).toBe(false);
  });
}

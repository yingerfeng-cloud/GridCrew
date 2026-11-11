import { expect, test } from "@playwright/test";

const enabled = process.env.GRIDCREW_E2E_M2_S7_CREATE === "true";
const credential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;
const businessKey = process.env.GRIDCREW_E2E_M2_S7_BUSINESS_KEY;
const workspaceId = process.env.GRIDCREW_E2E_M2_S7_WORKSPACE_ID;
const employeeId = process.env.GRIDCREW_E2E_M2_S7_EMPLOYEE_ID;
const releaseId = process.env.GRIDCREW_E2E_M2_S7_RELEASE_ID;
const artifactId = process.env.GRIDCREW_E2E_M2_S7_ARTIFACT_ID;
const checksum = process.env.GRIDCREW_E2E_M2_S7_CHECKSUM;

test("real browser creates a fixed-release file task and reloads pending truth", async ({
  page,
}) => {
  test.setTimeout(120_000);
  test.skip(
    !enabled ||
      !credential ||
      !businessKey ||
      !workspaceId ||
      !employeeId ||
      !releaseId ||
      !artifactId ||
      !checksum,
    "owned S7 OIDC identity, release and real input bytes are required",
  );

  await page.goto("/account");
  await page.getByRole("button", { name: "使用组织身份登录" }).click();
  await page.getByLabel("Username or email").fill("local-member");
  await page.getByLabel("Password", { exact: true }).fill(credential ?? "");
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
  await page
    .getByRole("navigation", { name: "工作区导航" })
    .getByRole("link", { name: "任务与审批" })
    .click();
  const section = page.getByRole("region", { name: "正式任务执行" });
  await expect(section.getByRole("heading", { name: "正式任务执行" })).toBeVisible();
  const create = section.locator(".ant-card").filter({
    has: page.locator(".ant-card-head-title").filter({ hasText: /^发起文件核验任务$/ }),
  });

  await create.getByRole("textbox", { name: "任务标识", exact: true }).fill(businessKey ?? "");
  await create.getByRole("combobox", { name: "任务空间", exact: true }).click();
  await page.getByText("Operations", { exact: true }).last().click();
  await create.getByRole("combobox", { name: "员工运行快照", exact: true }).click();
  await page.getByText(`${employeeId} · v1`, { exact: true }).last().click();
  await create.getByRole("combobox", { name: "任务输入成果", exact: true }).click();
  await page
    .getByText(new RegExp(`Input file · input-${artifactId}`))
    .last()
    .click();
  await create.getByRole("combobox", { name: "任务输入版本", exact: true }).click();
  await page
    .getByText(`版本 1 · ${checksum?.slice(0, 12)}`, { exact: true })
    .last()
    .click();
  await create
    .getByRole("textbox", { name: "任务目标", exact: true })
    .fill("核验隔离环境中的真实文件字节");
  await create.getByRole("textbox", { name: "发起原因", exact: true }).fill("M2 S7 浏览器真实验收");

  const requestPromise = page.waitForRequest(
    (request) => new URL(request.url()).pathname === "/api/v1/tasks" && request.method() === "POST",
  );
  const responsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/tasks" &&
      response.request().method() === "POST",
  );
  await create.getByRole("button", { name: "提交任务请求", exact: true }).click();
  const request = await requestPromise;
  const body = request.postDataJSON();
  expect(body).toMatchObject({
    business_key: businessKey,
    workspace_id: workspaceId,
    employee_release_id: releaseId,
    artifact_id: artifactId,
    artifact_version: 1,
    expected_checksum: checksum,
    require_approval: false,
  });
  expect(request.headers()["idempotency-key"]).toMatch(/^[0-9a-f-]{36}$/);
  expect(request.headers()["x-csrf-token"]).toBeTruthy();
  const response = await responsePromise;
  expect(response.status()).toBe(202);
  const created = await response.json();
  expect(created.id).toMatch(/^[0-9a-f-]{36}$/);
  expect(created.dispatch_status).toBe("pending");
  await expect(section.getByText("任务请求已保存；请查看下方递送和执行状态")).toBeVisible();

  await page.reload();
  await section.getByRole("combobox", { name: "查看正式任务" }).click();
  await page
    .getByText(new RegExp(`^${businessKey} ·`))
    .last()
    .click();
  await expect(section.getByText(created.id, { exact: true })).toBeVisible();
  await expect(section.getByText("pending", { exact: true })).toBeVisible();
  await expect(section.getByText("尚无可核验执行引用")).toBeVisible();
});

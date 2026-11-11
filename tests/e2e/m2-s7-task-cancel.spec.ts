import { expect, test } from "@playwright/test";

const taskId = process.env.GRIDCREW_E2E_M2_S3_TASK_ID;
const businessKey = process.env.GRIDCREW_E2E_M2_S3_BUSINESS_KEY;
const credential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;

test("real owner requests cancellation and re-login reads the original cancelled Run", async ({
  page,
}) => {
  test.setTimeout(120_000);
  test.skip(
    process.env.GRIDCREW_E2E_M2_S7_CANCEL !== "true" || !taskId || !businessKey || !credential,
    "owned waiting approval task and real owner identity are required",
  );
  async function login() {
    await page.goto("/account");
    await page.getByRole("button", { name: "使用组织身份登录" }).click();
    const username = page.getByLabel("Username or email");
    await expect
      .poll(async () => {
        if (await username.isVisible()) return "credentials";
        if (await page.getByRole("button", { name: "退出登录" }).isVisible()) return "sso";
        return "redirecting";
      })
      .not.toBe("redirecting");
    if (await username.isVisible()) {
      await username.fill("local-member");
      await page.getByLabel("Password", { exact: true }).fill(credential ?? "");
      await page.getByRole("button", { name: "Sign In" }).click();
    }
    await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
    await page
      .getByRole("navigation", { name: "工作区导航" })
      .getByRole("link", { name: "任务与审批" })
      .click();
    await expect(
      page.getByRole("region", { name: "当前登录与租户" }).getByText("M2 owner", { exact: true }),
    ).toBeVisible();
  }
  async function select() {
    const section = page.getByRole("region", { name: "正式任务执行" });
    await section.getByRole("combobox", { name: "查看正式任务" }).click();
    await page
      .getByText(new RegExp(`^${businessKey} ·`))
      .last()
      .click();
    await expect(section.getByText(taskId ?? "", { exact: true })).toBeVisible();
    return section;
  }
  await login();
  const section = await select();
  await expect(section.getByText("waiting_approval", { exact: true })).toBeVisible();
  await section
    .getByRole("textbox", { name: "取消原因" })
    .fill("Browser owner withdraws the waiting task");
  const accepted = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === `/api/v1/tasks/${taskId}/cancel-requests` &&
      response.request().method() === "POST",
  );
  await section.getByRole("button", { name: "请求取消任务" }).click();
  const response = await accepted;
  expect(response.status()).toBe(202);
  const receipt = await response.json();
  expect(receipt.task_id).toBe(taskId);
  expect(receipt.command_id).toMatch(/^[0-9a-f-]{36}$/);
  await expect(section.getByText("cancelled", { exact: true })).toBeVisible();
  await expect(section.getByRole("button", { name: "请求取消任务" })).toHaveCount(0);
  await page.reload();
  await expect((await select()).getByText("cancelled", { exact: true })).toBeVisible();
  const logout = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/auth/logout" && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "退出登录" }).click();
  expect((await logout).status()).toBe(200);
  const confirmation = page.getByRole("button", { name: /log out/i });
  if (await confirmation.isVisible({ timeout: 1500 }).catch(() => false))
    await confirmation.click();
  await login();
  const closed = await select();
  await expect(closed.getByText("cancelled", { exact: true })).toBeVisible();
  await expect(closed.getByRole("button", { name: "下载并核验字节" })).toHaveCount(0);
});

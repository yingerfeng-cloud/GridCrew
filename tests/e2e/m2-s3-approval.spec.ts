import { expect, test, type Page } from "@playwright/test";

const taskId = process.env.GRIDCREW_E2E_M2_S3_TASK_ID;
const adminCredential = process.env.GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD;
const memberCredential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;

async function login(page: Page, username: string, credential: string) {
  await page.goto("/account");
  await page.getByRole("button", { name: "使用组织身份登录" }).click();
  const usernameField = page.getByLabel("Username or email");
  await expect
    .poll(async () => {
      if (await usernameField.isVisible()) return "credentials";
      if (await page.getByRole("button", { name: "退出登录" }).isVisible()) return "sso";
      return "redirecting";
    })
    .not.toBe("redirecting");
  if (await usernameField.isVisible()) {
    await usernameField.fill(username);
    await page.getByLabel("Password", { exact: true }).fill(credential);
    await page.getByRole("button", { name: "Sign In" }).click();
  }
  await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
}

test("real two-user approval survives refresh and re-login", async ({ browser, page }) => {
  test.setTimeout(120_000);
  test.skip(
    process.env.GRIDCREW_E2E_M2_S3 !== "true" || !taskId || !adminCredential || !memberCredential,
    "isolated M2 S3 task and real OIDC credentials are required",
  );

  await login(page, "local-admin", adminCredential ?? "");
  await expect(page.getByRole("heading", { name: "M2 S3 approver" })).toBeVisible();
  await expect(page.getByText(`任务 ${taskId} · 第 1 轮`)).toBeVisible();
  await page.getByRole("textbox", { name: "审批原因" }).fill("已核对真实文件和摘要");
  await page.getByRole("button", { name: "提交审批命令" }).click();
  await expect(page.getByText("最近命令回执")).toBeVisible();
  await expect(page.getByText("approved", { exact: true })).toBeVisible();

  await page.reload();
  await expect(page.getByRole("heading", { name: "M2 S3 approver" })).toBeVisible();
  await expect(page.getByText("审批历史")).toBeVisible();
  await expect(page.getByText(`任务 ${taskId} · 第 1 轮`)).toBeVisible();
  await expect(page.getByText("approved", { exact: true })).toBeVisible();

  const logoutResponse = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/auth/logout" && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "退出登录" }).click();
  expect((await logoutResponse).status()).toBe(200);
  const confirmation = page.getByRole("button", { name: /log out/i });
  if (await confirmation.isVisible({ timeout: 1_500 }).catch(() => false)) {
    await confirmation.click();
  }
  await login(page, "local-admin", adminCredential ?? "");
  await expect(page.getByText(`任务 ${taskId} · 第 1 轮`)).toBeVisible();
  await expect(page.getByText("approved", { exact: true })).toBeVisible();

  const ownerContext = await browser.newContext();
  try {
    const ownerPage = await ownerContext.newPage();
    await login(ownerPage, "local-member", memberCredential ?? "");
    await expect(ownerPage.getByRole("heading", { name: "M2 owner" })).toBeVisible();
    await expect(ownerPage.getByText("我的待审批 · 0")).toBeVisible();
    await expect(ownerPage.getByRole("combobox", { name: "选择任务" })).toBeVisible();
  } finally {
    await ownerContext.close();
  }
});

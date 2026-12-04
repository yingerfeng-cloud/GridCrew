import { expect, test, type Page } from "@playwright/test";

const taskId = process.env.GRIDCREW_E2E_M2_S3_TASK_ID;
const businessKey = process.env.GRIDCREW_E2E_M2_S3_BUSINESS_KEY;
const supplement = process.env.GRIDCREW_E2E_M2_S7_INPUT === "true";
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
  await page
    .getByRole("navigation", { name: "工作区导航" })
    .getByRole("link", { name: "任务与审批" })
    .click();
}

test("real two-user input revision and re-approval survive refresh and re-login", async ({
  browser,
  page,
}) => {
  test.setTimeout(120_000);
  test.skip(
    process.env.GRIDCREW_E2E_M2_S3 !== "true" ||
      !taskId ||
      (supplement && !businessKey) ||
      !adminCredential ||
      !memberCredential,
    "isolated M2 S3 task and real OIDC credentials are required",
  );

  await login(page, "local-admin", adminCredential ?? "");
  await expect(
    page
      .getByRole("region", { name: "当前登录与租户" })
      .getByText("M2 S3 approver", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText(`任务 ${taskId} · 第 1 轮`)).toBeVisible();
  if (supplement) {
    await page.getByRole("combobox", { name: "审批决定" }).click();
    await page.getByText("退回补充", { exact: true }).last().click();
  }
  await page.getByRole("textbox", { name: "审批原因" }).fill("请补充现场核验说明后重新审批");
  await page.getByRole("button", { name: "提交审批命令" }).click();
  await expect(page.getByText("最近命令回执")).toBeVisible();
  if (supplement) {
    await expect(
      page
        .getByRole("region", { name: "任务补参与审批" })
        .getByText("changes_requested", { exact: true }),
    ).toBeVisible();

    const ownerContext = await browser.newContext();
    try {
      const ownerPage = await ownerContext.newPage();
      await login(ownerPage, "local-member", memberCredential ?? "");
      await expect(
        ownerPage
          .getByRole("region", { name: "当前登录与租户" })
          .getByText("M2 owner", { exact: true }),
      ).toBeVisible();
      await expect(ownerPage.getByText("我的待审批 · 0")).toBeVisible();
      await ownerPage.getByRole("combobox", { name: "选择任务" }).click();
      await ownerPage
        .getByText(new RegExp(`^${businessKey} ·`))
        .last()
        .click();
      await ownerPage
        .getByRole("textbox", { name: "补充说明" })
        .fill("Browser field inspection confirms source integrity");
      await ownerPage.getByRole("textbox", { name: "补充原因" }).fill("按第一轮审批要求补充");
      const inputResponse = ownerPage.waitForResponse(
        (response) =>
          new URL(response.url()).pathname ===
            `/api/v1/tasks/${taskId}/input-requests/1/revisions` &&
          response.request().method() === "POST",
      );
      await ownerPage.getByRole("button", { name: "提交补参命令" }).click();
      expect((await inputResponse).status()).toBe(202);
      await expect(ownerPage.getByText("input_revision_added", { exact: true })).toBeVisible();
      await ownerPage.reload();
      await ownerPage.getByRole("combobox", { name: "选择任务" }).click();
      await ownerPage
        .getByText(new RegExp(`^${businessKey} ·`))
        .last()
        .click();
      await expect(ownerPage.getByRole("textbox", { name: "补充说明" })).toHaveCount(0);
    } finally {
      await ownerContext.close();
    }

    await page.reload();
    await expect(page.getByText(`任务 ${taskId} · 第 2 轮`)).toBeVisible();
    await page.getByRole("textbox", { name: "审批原因" }).fill("已核对补充说明、真实文件和新摘要");
    await page.getByRole("button", { name: "提交审批命令" }).click();
  } else {
    const ownerContext = await browser.newContext();
    try {
      const ownerPage = await ownerContext.newPage();
      await login(ownerPage, "local-member", memberCredential ?? "");
      await expect(
        ownerPage
          .getByRole("region", { name: "当前登录与租户" })
          .getByText("M2 owner", { exact: true }),
      ).toBeVisible();
      await expect(ownerPage.getByText("我的待审批 · 0")).toBeVisible();
      await expect(ownerPage.getByRole("combobox", { name: "选择任务" })).toBeVisible();
    } finally {
      await ownerContext.close();
    }
  }
  await expect(page.getByText("approved", { exact: true })).toBeVisible();

  await page.reload();
  await expect(
    page
      .getByRole("region", { name: "当前登录与租户" })
      .getByText("M2 S3 approver", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("审批历史")).toBeVisible();
  await expect(page.getByText(`任务 ${taskId} · 第 ${supplement ? 2 : 1} 轮`)).toBeVisible();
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
  await expect(page.getByText(`任务 ${taskId} · 第 ${supplement ? 2 : 1} 轮`)).toBeVisible();
  await expect(page.getByText("approved", { exact: true })).toBeVisible();
});

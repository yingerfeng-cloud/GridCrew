import { expect, test, type Page } from "@playwright/test";

const scheduleId = process.env.GRIDCREW_E2E_M2_S4_SCHEDULE_ID;
const businessKey = process.env.GRIDCREW_E2E_M2_S4_BUSINESS_KEY;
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

test("real Schedule control survives refresh and is hidden from a non-manager", async ({
  browser,
  page,
}) => {
  test.setTimeout(150_000);
  test.skip(
    process.env.GRIDCREW_E2E_M2_S4 !== "true" ||
      !scheduleId ||
      !businessKey ||
      !adminCredential ||
      !memberCredential,
    "isolated S4 Schedule and real OIDC credentials are required",
  );

  await login(page, "local-admin", adminCredential ?? "");
  await expect(page.getByRole("heading", { name: "定时计划" })).toBeVisible();
  await page.getByRole("button", { name: businessKey }).click();
  await expect(page.getByText("尚无实际运行")).toBeVisible();
  const initialSync = await page.request.get(
    `http://127.0.0.1:8000/api/v1/schedules/${scheduleId}/sync`,
  );
  expect(initialSync.status()).toBe(200);
  expect((await initialSync.json()).status).toBe("current");
  await expect(page.getByText("current", { exact: true })).toBeVisible();
  await page.getByRole("textbox", { name: "控制操作原因" }).fill("浏览器验证一次手动运行");
  await page.getByRole("button", { name: "手动运行一次" }).click();
  await expect(page.getByText(/控制回执 .*：acknowledged/)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/manual · .* · completed/)).toBeVisible({ timeout: 60_000 });

  await page.reload();
  await page.getByRole("button", { name: businessKey }).click();
  await expect(page.getByText(/manual · .* · completed/)).toBeVisible();

  const memberContext = await browser.newContext();
  try {
    const memberPage = await memberContext.newPage();
    await login(memberPage, "local-member", memberCredential ?? "");
    await expect(memberPage.getByRole("heading", { name: "定时计划" })).toHaveCount(0);
    const response = await memberPage.request.get(
      `http://127.0.0.1:8000/api/v1/schedules/${scheduleId}`,
    );
    expect([403, 404]).toContain(response.status());
  } finally {
    await memberContext.close();
  }

  await page.getByRole("textbox", { name: "控制操作原因" }).fill("浏览器验证删除只停止未来触发");
  await page.getByRole("button", { name: "删除计划" }).click();
  await expect(page.getByText(/控制回执 .*：acknowledged/)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("deleted", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/manual · .* · completed/)).toBeVisible();
});

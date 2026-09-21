import { expect, test } from "@playwright/test";

test("shows real platform health and completes the Temporal smoke path", async ({ page }) => {
  const credential = process.env.GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD;
  test.skip(!credential, "real administrator credentials are required");

  await page.goto("/account");
  await page.getByRole("button", { name: "使用组织身份登录" }).click();
  await page.getByLabel("Username or email").fill("local-admin");
  await page.getByLabel("Password", { exact: true }).fill(credential ?? "");
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
  await page.goto("/health");

  await expect(page.getByRole("heading", { name: "平台健康工作台" })).toBeVisible();
  await expect(page.getByText("PostgreSQL")).toBeVisible();
  await expect(page.getByText("Temporal", { exact: true })).toBeVisible();
  await expect(page.getByText("Agent Worker")).toBeVisible();
  await expect(page.getByText("不可用")).toHaveCount(0);

  await page.getByRole("button", { name: "运行平台烟雾测试" }).click();
  await expect(page.getByText(/gridcrew-smoke-/)).toBeVisible({ timeout: 120_000 });
  await expect(page.getByText("已验证")).toBeVisible();
  await expect(page.getByText(/^[0-9a-f]{32}$/)).toBeVisible();
});

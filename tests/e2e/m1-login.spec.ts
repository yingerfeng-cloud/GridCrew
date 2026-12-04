import { expect, test } from "@playwright/test";

const enabled = process.env.GRIDCREW_E2E_AUTH === "true";
const username = process.env.GRIDCREW_KEYCLOAK_LOCAL_ADMIN_USERNAME ?? "local-admin";
const credential = process.env.GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD;
const issuer = new URL(
  process.env.GRIDCREW_OIDC_ISSUER ?? "http://127.0.0.1:8081/realms/gridcrew-local",
);

test("completes real OIDC login, tenant context, and logout", async ({ page }) => {
  test.skip(!enabled || !credential, "real M1 identity stack and credentials are required");

  await page.goto("/account");
  await page.getByRole("button", { name: "使用组织身份登录" }).click();
  await expect(page).toHaveURL(
    (url) => url.origin === issuer.origin && url.pathname.startsWith(issuer.pathname),
  );

  await page.getByLabel("Username or email").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(credential);
  await page.getByRole("button", { name: "Sign In" }).click();

  await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
  await expect(
    page.getByRole("region", { name: "当前登录与租户" }).getByText("Local Admin", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("combobox", { name: "当前租户" })).toBeVisible();
  await expect(page.getByText("GridCrew Local")).toBeVisible();

  const logoutResponse = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/auth/logout" && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "退出登录" }).click();
  expect((await logoutResponse).status()).toBe(200);
  const confirmation = page.getByRole("button", { name: /log out/i });
  if (await confirmation.isVisible().catch(() => false)) {
    await confirmation.click();
  }
  await page.goto("/account");
  await expect(page.getByRole("button", { name: "使用组织身份登录" })).toBeVisible();
});

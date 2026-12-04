import { expect, test, type Page } from "@playwright/test";

const enabled = process.env.GRIDCREW_E2E_M1_PLATFORM === "true";
const adminCredential = process.env.GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD;
const memberCredential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;

async function login(page: Page, username: string, password: string) {
  await page.goto("/account");
  await page.getByRole("button", { name: "使用组织身份登录" }).click();
  await page.getByLabel("Username or email").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
}

async function logout(page: Page) {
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
}

test("completes the real M1 browser artifact and authorization workflow", async ({
  browser,
  page,
}) => {
  test.setTimeout(120_000);
  test.skip(
    !enabled || !adminCredential || !memberCredential,
    "the full M1 identity, API, database, and object-store stack is required",
  );

  await login(page, "local-admin", adminCredential ?? "");
  await expect(
    page.getByRole("region", { name: "当前登录与租户" }).getByText("Local Admin", { exact: true }),
  ).toBeVisible();
  await page
    .getByRole("navigation", { name: "工作区导航" })
    .getByRole("link", { name: "组织与运行" })
    .click();
  await expect(page.getByText("Local Test Operations")).toBeVisible();
  await expect(page.getByText("Local Test Artifact Workspace")).toBeVisible();
  await expect(page.getByText("服务端授权快照")).toBeVisible();

  await page
    .getByRole("navigation", { name: "工作区导航" })
    .getByRole("link", { name: "成果与证据" })
    .click();

  const unique = Date.now();
  await page.getByRole("combobox", { name: "成果所属空间" }).click();
  await page.getByText("Local Test Artifact Workspace", { exact: true }).last().click();
  await page.getByLabel("成果标识").fill(`e2e-report-${unique}`);
  await page.getByLabel("成果标题").fill(`E2E Report ${unique}`);
  await page.getByRole("button", { name: "创建成果" }).click();
  await expect(
    page.getByLabel("可见成果").getByText(`E2E Report ${unique} · e2e-report-${unique}`),
  ).toBeVisible();

  const content = JSON.stringify({ gridcrew: "m1", unique });
  await page.getByLabel("选择文件").setInputFiles({
    name: `e2e-report-${unique}.json`,
    mimeType: "application/json",
    buffer: Buffer.from(content),
  });
  await page.getByRole("button", { name: "上传版本" }).click();
  await expect(page.getByText("版本 1 已提交")).toBeVisible();
  await expect(page.getByText(new RegExp(`e2e-report-${unique}\\.json`))).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: /下\s*载/ }).click();
  const download = await downloadPromise;
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(Buffer.from(chunk));
  expect(Buffer.concat(chunks).toString("utf8")).toBe(content);
  await expect(page.getByText(/下载完成，服务端摘要 [0-9a-f]{64}/)).toBeVisible();

  await logout(page);
  await page.goto("/account");
  await expect(page.getByRole("button", { name: "使用组织身份登录" })).toBeVisible();

  const memberContext = await browser.newContext();
  const memberPage = await memberContext.newPage();
  await login(memberPage, "local-member", memberCredential ?? "");
  const denied = await memberPage.evaluate(async () => {
    const current = await fetch("http://127.0.0.1:8000/api/v1/me", {
      credentials: "include",
    }).then((response) => response.json());
    const response = await fetch("http://127.0.0.1:8000/api/v1/organizations", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
        "X-CSRF-Token": current.csrf_token,
      },
      body: JSON.stringify({ business_key: `denied-${Date.now()}`, name: "Denied" }),
    });
    return { status: response.status, payload: await response.json() };
  });
  expect(denied.status).toBe(403);
  expect(denied.payload.error.code).toBe("GC-AUTHZ-DENIED");

  await memberPage.reload();
  await expect(
    memberPage
      .getByRole("region", { name: "当前登录与租户" })
      .getByText("Local Member", { exact: true }),
  ).toBeVisible();
  await logout(memberPage);
  await memberPage.goto("/account");
  await expect(memberPage.getByRole("button", { name: "使用组织身份登录" })).toBeVisible();
  await memberContext.close();
});

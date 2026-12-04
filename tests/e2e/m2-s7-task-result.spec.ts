import { createHash } from "node:crypto";

import { expect, test } from "@playwright/test";

const enabled = process.env.GRIDCREW_E2E_M2_S7_RESULT === "true";
const credential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;
const businessKey = process.env.GRIDCREW_E2E_M2_S7_BUSINESS_KEY;
const taskId = process.env.GRIDCREW_E2E_M2_S7_TASK_ID;
const outputChecksum = process.env.GRIDCREW_E2E_M2_S7_OUTPUT_CHECKSUM;

test("real browser reads the closed Run, downloads bytes and matches Evidence", async ({
  page,
}) => {
  test.setTimeout(120_000);
  test.skip(
    !enabled || !credential || !businessKey || !taskId || !outputChecksum,
    "owned S7 completed task and real OIDC identity are required",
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
  await section.getByRole("combobox", { name: "查看正式任务" }).click();
  await page
    .getByText(new RegExp(`^${businessKey} ·`))
    .last()
    .click();
  await expect(section.getByText(taskId ?? "", { exact: true })).toBeVisible();
  await expect(section.getByText("completed", { exact: true })).toBeVisible();
  await expect(section.getByText("真实 Run 链")).toBeVisible();
  await expect(
    section.getByRole("region", { name: "任务真实时间线" }).getByText(/#\d+ · completed ·/),
  ).toBeVisible();
  await expect(section.getByText(outputChecksum ?? "", { exact: false })).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await section.getByRole("button", { name: "下载并核验字节" }).click();
  const download = await downloadPromise;
  const stream = await download.createReadStream();
  const digest = createHash("sha256");
  for await (const chunk of stream) digest.update(chunk);
  expect(digest.digest("hex")).toBe(outputChecksum);
  await expect(section.getByText(`下载字节和交付摘要一致：${outputChecksum}`)).toBeVisible();

  await section.getByRole("button", { name: "查看证据" }).click();
  await expect(section.getByText("Evidence 与交付摘要及核验状态一致")).toBeVisible();
  await page.reload();
  await section.getByRole("combobox", { name: "查看正式任务" }).click();
  await page
    .getByText(new RegExp(`^${businessKey} ·`))
    .last()
    .click();
  await expect(section.getByText("completed", { exact: true })).toBeVisible();
  await expect(
    section.getByRole("region", { name: "任务真实时间线" }).getByText(/#\d+ · completed ·/),
  ).toBeVisible();
});

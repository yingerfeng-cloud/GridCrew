import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

interface OriginalTask {
  name: string;
  business_key: string;
  task_id: string;
  workflow_id: string;
  run_id: string;
  final_state: "completed" | "cancelled";
  checksum: string;
}

test("restored browser reads all original tasks, Runs, delivered bytes and retained Evidence", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const media = process.env.GRIDCREW_E2E_M2_RESTORE_TASKS;
  const credential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;
  test.skip(
    process.env.GRIDCREW_E2E_M2_RESTORE !== "true" || !media || !credential,
    "owned original-task restoration and real identity are required",
  );
  const original = JSON.parse(readFileSync(media ?? "", "utf8")) as {
    schema_version: number;
    tasks: OriginalTask[];
  };
  expect(original.schema_version).toBe(1);
  expect(original.tasks.map((task) => task.name).sort()).toEqual(
    [
      "completed",
      "waiting_input",
      "waiting_approval",
      "compensation_pending",
      "scheduled_completed",
    ].sort(),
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
  for (const task of original.tasks) {
    await section.getByRole("combobox", { name: "查看正式任务" }).click();
    await page
      .getByText(new RegExp(`^${task.business_key} ·`))
      .last()
      .click();
    await expect(section.getByText(task.task_id, { exact: true })).toBeVisible();
    await expect(section.getByText(task.workflow_id, { exact: true })).toBeVisible();
    await expect(section.getByText(task.run_id, { exact: false })).toBeVisible();
    await expect(section.getByText(task.final_state, { exact: true })).toBeVisible();
    const downloadButton = section.getByRole("button", { name: "下载并核验字节" });
    if (task.final_state === "cancelled") {
      await expect(downloadButton).toBeDisabled();
      await expect(
        section.getByText(`abandoned · SHA-256 ${task.checksum}`, { exact: false }),
      ).toBeVisible();
    } else {
      const downloaded = page.waitForEvent("download");
      await downloadButton.click();
      const stream = await (await downloaded).createReadStream();
      const digest = createHash("sha256");
      for await (const chunk of stream) digest.update(chunk);
      expect(digest.digest("hex")).toBe(task.checksum);
      await expect(section.getByText(`下载字节和交付摘要一致：${task.checksum}`)).toBeVisible();
    }
    await section.getByRole("button", { name: "查看证据" }).click();
    await expect(section.getByText(task.checksum, { exact: true })).toBeVisible();
    await expect(section.getByText("Evidence 与交付摘要及核验状态一致")).toBeVisible();
    await page.reload();
    await section.getByRole("combobox", { name: "查看正式任务" }).click();
    await page
      .getByText(new RegExp(`^${task.business_key} ·`))
      .last()
      .click();
    await expect(section.getByText(task.task_id, { exact: true })).toBeVisible();
    await expect(section.getByText(task.run_id, { exact: false })).toBeVisible();
    await expect(section.getByText(task.final_state, { exact: true })).toBeVisible();
  }
});

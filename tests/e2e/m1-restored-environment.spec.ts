import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

const enabled = process.env.GRIDCREW_E2E_M1_RESTORE === "true";
const manifestPath = process.env.GRIDCREW_E2E_M1_RESTORE_MANIFEST;
const adminCredential = process.env.GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD;
const memberCredential = process.env.GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD;

interface ArtifactReference {
  key: string;
  sha256: string;
  size_bytes: number;
}

interface RestoredArtifact {
  id: string;
  title: string;
  businessKey: string;
  version: number;
  checksum: string;
}

async function login(page: Page, username: string, password: string) {
  await page.goto("/account");
  await page.getByRole("button", { name: "使用组织身份登录" }).click();
  await page.getByLabel("Username or email").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/127\.0\.0\.1:5173\/account/);
}

async function logout(page: Page) {
  const response = page.waitForResponse(
    (candidate) =>
      new URL(candidate.url()).pathname === "/auth/logout" &&
      candidate.request().method() === "POST",
  );
  await page.getByRole("button", { name: "退出登录" }).click();
  expect((await response).status()).toBe(200);
}

test("uses restored identity, authorization, evidence, and artifact bytes", async ({
  browser,
  page,
}) => {
  test.setTimeout(120_000);
  test.skip(
    !enabled || !manifestPath || !adminCredential || !memberCredential,
    "an isolated restored M1 stack and its backup manifest are required",
  );

  const manifest = JSON.parse(readFileSync(manifestPath ?? "", "utf8")) as {
    databases: { gridcrew: { artifact_objects: ArtifactReference[] } };
  };
  const references = manifest.databases.gridcrew.artifact_objects;
  expect(references.length).toBeGreaterThan(0);
  const restoredChecksums = references.map((reference) => reference.sha256);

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

  const artifact = await page.evaluate(async (checksums): Promise<RestoredArtifact | null> => {
    const artifacts = (await fetch("http://127.0.0.1:8000/api/v1/artifacts?limit=100", {
      credentials: "include",
    }).then((response) => response.json())) as {
      items: Array<{ id: string; title: string; business_key: string }>;
    };
    for (const candidate of artifacts.items) {
      const versions = (await fetch(
        `http://127.0.0.1:8000/api/v1/artifacts/${candidate.id}/versions`,
        { credentials: "include" },
      ).then((response) => response.json())) as {
        items: Array<{ version: number; checksum: string; storage_status: string }>;
      };
      const match = versions.items.find(
        (version) => version.storage_status === "available" && checksums.includes(version.checksum),
      );
      if (match) {
        return {
          id: candidate.id,
          title: candidate.title,
          businessKey: candidate.business_key,
          version: match.version,
          checksum: match.checksum,
        };
      }
    }
    return null;
  }, restoredChecksums);
  expect(artifact).not.toBeNull();
  if (!artifact) throw new Error("restored artifact was not visible through the API");

  await expect(page.getByText(artifact.checksum, { exact: true }).first()).toBeVisible();
  await page.getByRole("combobox", { name: "选择成果" }).click();
  await page
    .getByText(`${artifact.title} · ${artifact.businessKey}`, { exact: true })
    .last()
    .click();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: `下载版本 ${artifact.version}` }).click();
  const download = await downloadPromise;
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(Buffer.from(chunk));
  const bytes = Buffer.concat(chunks);
  expect(createHash("sha256").update(bytes).digest("hex")).toBe(artifact.checksum);
  expect(bytes.length).toBe(
    references.find((reference) => reference.sha256 === artifact.checksum)?.size_bytes,
  );
  await expect(page.getByText(`下载完成，服务端摘要 ${artifact.checksum}`)).toBeVisible();
  await logout(page);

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
      body: JSON.stringify({ business_key: `restored-denied-${Date.now()}`, name: "Denied" }),
    });
    return { status: response.status, payload: await response.json() };
  });
  expect(denied.status).toBe(403);
  expect(denied.payload.error.code).toBe("GC-AUTHZ-DENIED");
  await memberContext.close();
});

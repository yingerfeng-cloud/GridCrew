// Native browser platform proof for the production journal module only.
// This does not launch GridCrew, authenticate, call models or run a business E2E.
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

process.umask(0o077);
const root = fs.realpathSync(fileURLToPath(new URL("../", import.meta.url)));
assert.equal(process.argv.length, 3, "Provide one fresh private output directory");
const output = path.resolve(process.argv[2]);
assert.ok(output.startsWith(path.join(root, ".tools") + path.sep));
assert.equal(fs.realpathSync(path.dirname(output)), path.dirname(output));
assert.ok(!fs.existsSync(output), "Output directory must be new and owned by this run");
fs.mkdirSync(output, { mode: 0o700 });
const require = createRequire(path.join(root, "apps/web/package.json"));
const { chromium } = require("@playwright/test");
const ts = require("typescript");
const sdkVersion = require("@playwright/test/package.json").version;
assert.equal(sdkVersion, "1.60.0");
assert.equal(ts.version, "5.9.3");
const fromTest = createRequire(require.resolve("@playwright/test/package.json"));
const fromPlaywright = createRequire(fromTest.resolve("playwright/package.json"));
const core = fromPlaywright.resolve("playwright-core/package.json");
const browserManifest = JSON.parse(
  fs.readFileSync(path.join(path.dirname(core), "browsers.json"), "utf8"),
);
const browserPin = browserManifest.browsers.find((item) => item.name === "chromium-headless-shell");
assert.equal(browserPin.revision, "1223");
const sourcePath = path.join(root, "apps/web/src/evaluationStartJournal.ts");
const source = fs.readFileSync(sourcePath, "utf8");
const compiled = ts.transpileModule(source, {
  fileName: sourcePath,
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  reportDiagnostics: true,
});
assert.ok(
  !(compiled.diagnostics ?? []).some((item) => item.category === ts.DiagnosticCategory.Error),
);
assert.ok(!/^import\s/m.test(compiled.outputText), "Journal must have no runtime imports");
fs.writeFileSync(path.join(output, "journal.js"), compiled.outputText, { flag: "wx", mode: 0o600 });

const fixture = JSON.parse(
  fs.readFileSync(path.join(root, "apps/web/tests/fixtures/evaluation-read.json"), "utf8"),
);
const scope = {
  actor: fixture.run.created_by,
  tenant: fixture.run.scope.tenant_id,
  release: fixture.candidate.release_id,
};
const record = {
  profile: "gridcrew.evaluation.start-recovery.v1",
  archived: false,
  attempt: {
    actor: scope.actor,
    tenant: scope.tenant,
    key: crypto.randomUUID(),
    mayHaveCommitted: true,
    payload: {
      release_id: scope.release,
      candidate_checksum: fixture.candidate.checksum,
      suite_id: fixture.run.suite_id,
      suite_version: fixture.run.suite_version,
      suite_checksum: fixture.run.suite_checksum,
      human_approval: { approver_principal_id: "10000000-0000-4000-8000-000000000001" },
    },
    expected: {
      organization_id: fixture.run.scope.organization_id ?? null,
      workspace_id: fixture.run.scope.workspace_id,
      release_version: fixture.candidate.snapshot.release_version,
      configuration_checksum: fixture.run.configuration_checksum,
      dataset: fixture.run.dataset,
      case_ids: fixture.result.judgment.cases
        .filter((item) => item.round_number === 1)
        .map((item) => item.case_id),
    },
  },
};
const html =
  '<!doctype html><title>Recovery journal platform probe</title><script type="module">import * as journal from "/journal.js";globalThis.journal=journal;</script>';
const server = http.createServer((request, response) => {
  const known = request.url === "/" || request.url === "/journal.js";
  response.writeHead(known ? 200 : 404, {
    "Content-Type":
      request.url === "/journal.js" ? "text/javascript; charset=utf-8" : "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    Connection: "close",
  });
  response.end(request.url === "/journal.js" ? compiled.outputText : known ? html : "Not found");
});
const cases = [];
let context;
let browserVersion;
let stage = "listener";
try {
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const address = server.address();
  assert.ok(address && typeof address !== "string");
  const origin = `http://127.0.0.1:${address.port}`;
  const profile = path.join(output, "profile");
  async function browserContext() {
    const value = await chromium.launchPersistentContext(profile, { headless: true });
    await value.route("**/*", (route) => {
      const url = new URL(route.request().url());
      return url.origin === origin && ["/", "/journal.js"].includes(url.pathname)
        ? route.continue()
        : route.abort();
    });
    return value;
  }
  async function page() {
    const value = await context.newPage();
    await value.goto(origin);
    await value.waitForFunction(() => Boolean(globalThis.journal));
    return value;
  }
  stage = "browser";
  context = await browserContext();
  const browser = context.browser();
  assert.ok(browser);
  browserVersion = browser.version();
  assert.equal(browserVersion, browserPin.browserVersion);
  const first = await page();
  const second = await page();
  await second.evaluate((scope) => {
    globalThis.changes = 0;
    globalThis.journal.watchEvaluationRecovery(scope, () => {
      globalThis.changes += 1;
    });
  }, scope);
  stage = "cross_tab_storage";
  const held = first.evaluate(
    ({ scope, record }) =>
      globalThis.journal.withEvaluationRecovery(scope, async (journal) => {
        journal.write(record);
        globalThis.holding = true;
        await new Promise((resolve) => {
          globalThis.releaseLock = resolve;
        });
      }),
    { scope, record },
  );
  const heldResult = held.then(
    () => "completed",
    () => "owner_closed",
  );
  await first.waitForFunction(() => globalThis.holding === true);
  await second.waitForFunction(() => globalThis.changes > 0);
  assert.deepEqual(
    await second.evaluate((scope) => globalThis.journal.readEvaluationRecovery(scope), scope),
    record,
  );
  assert.equal(
    await second.evaluate((scope) => globalThis.journal.readEvaluationRecovery(scope), {
      ...scope,
      actor: crypto.randomUUID(),
    }),
    null,
  );
  cases.push({ name: stage, status: "passed" });
  stage = "exclusive_lock";
  const blocked = await second.evaluate(async (scope) => {
    try {
      await globalThis.journal.withEvaluationRecovery(scope, async () => "unexpected");
      return { blocked: false };
    } catch (error) {
      return { blocked: true, unknown: error.outcomeUnknown };
    }
  }, scope);
  assert.deepEqual(blocked, { blocked: true, unknown: true });
  cases.push({ name: stage, status: "passed" });
  stage = "owner_close_and_reload";
  await first.close();
  assert.equal(await heldResult, "owner_closed");
  assert.equal(
    await second.evaluate(
      (scope) =>
        globalThis.journal.withEvaluationRecovery(
          scope,
          async (journal) => journal.read().attempt.key,
        ),
      scope,
    ),
    record.attempt.key,
  );
  await second.reload();
  await second.waitForFunction(() => Boolean(globalThis.journal));
  assert.deepEqual(
    await second.evaluate((scope) => globalThis.journal.readEvaluationRecovery(scope), scope),
    record,
  );
  cases.push({ name: stage, status: "passed" });
  stage = "browser_restart";
  await context.close();
  assert.equal(browser.isConnected(), false);
  context = await browserContext();
  const restored = await page();
  assert.deepEqual(
    await restored.evaluate((scope) => globalThis.journal.readEvaluationRecovery(scope), scope),
    record,
  );
  cases.push({ name: stage, status: "passed" });
} catch (error) {
  fs.writeFileSync(
    path.join(output, "failure.json"),
    JSON.stringify({ stage, cases, error: String(error) }, null, 2),
    { flag: "wx", mode: 0o600 },
  );
  throw error;
} finally {
  try {
    await context?.close();
  } finally {
    if (server.listening)
      await new Promise((resolve, reject) =>
        server.close((error) => (error ? reject(error) : resolve())),
      );
  }
}
const sha = (value) => crypto.createHash("sha256").update(value).digest("hex");
fs.writeFileSync(
  path.join(output, "result.json"),
  JSON.stringify(
    {
      status: "passed",
      cases,
      sdkVersion,
      typescriptVersion: ts.version,
      browserVersion,
      browserRevision: browserPin.revision,
      source: "apps/web/src/evaluationStartJournal.ts",
      sourceSha256: sha(source),
      compiledSha256: sha(compiled.outputText),
      applicationPreview: false,
      realModelCalls: 0,
      listenersClosed: !server.listening,
    },
    null,
    2,
  ) + "\n",
  { flag: "wx", mode: 0o600 },
);
console.log(
  JSON.stringify({ nativeBrowserPlatformCases: cases.length, browserVersion, status: "passed" }),
);

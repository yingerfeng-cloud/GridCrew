// Software configuration vectors only; no browser, API, OIDC account or real cookie.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { chmod, link, mkdir, mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import {
  browserEndpoints,
  fieldKinds,
  loadProfile,
  loadSession,
  parseProfile,
  parseSession,
  record,
  roleKeys,
} from "./profile.mts";

await test("browser origins default together without opening files or services", () => {
  assert.deepEqual(browserEndpoints({}), {
    web: "http://127.0.0.1:5173",
    api: "http://127.0.0.1:8000",
  });
});

await test("owned runtime can select its explicit pair of dedicated loopback ports", () => {
  assert.deepEqual(
    browserEndpoints({
      GRIDCREW_M3_BROWSER_WEB_BASE_URL: "http://127.0.0.1:52219",
      GRIDCREW_M3_BROWSER_API_BASE_URL: "http://127.0.0.1:36556",
    }),
    { web: "http://127.0.0.1:52219", api: "http://127.0.0.1:36556" },
  );
});

for (const [name, web, api] of [
  ["missing API", "http://127.0.0.1:52219", undefined],
  ["missing Web", undefined, "http://127.0.0.1:36556"],
  ["same endpoint", "http://127.0.0.1:52219", "http://127.0.0.1:52219"],
  ["outside host", "http://example.com:52219", "http://127.0.0.1:36556"],
  ["DNS loopback alias", "http://localhost:52219", "http://127.0.0.1:36556"],
  ["missing HTTP port", "http://127.0.0.1", "http://127.0.0.1:36556"],
  ["privileged port", "http://127.0.0.1:22", "http://127.0.0.1:36556"],
  ["invalid port", "http://127.0.0.1:65536", "http://127.0.0.1:36556"],
  ["credentials", "http://synthetic:private@127.0.0.1:52219", "http://127.0.0.1:36556"],
  ["path", "http://127.0.0.1:52219/account", "http://127.0.0.1:36556"],
  ["query", "http://127.0.0.1:52219?private=marker", "http://127.0.0.1:36556"],
  ["fragment", "http://127.0.0.1:52219#marker", "http://127.0.0.1:36556"],
  ["unreviewed secure cookie mode", "https://127.0.0.1:52219", "http://127.0.0.1:36556"],
  ["noncanonical slash", "http://127.0.0.1:52219/", "http://127.0.0.1:36556"],
  ["noncanonical port", "http://127.0.0.1:052219", "http://127.0.0.1:36556"],
  ["API host outside loopback", "http://127.0.0.1:52219", "http://example.com:36556"],
] as const) {
  await test(`browser rejects ${name} before service access`, () => {
    assert.throws(
      () =>
        browserEndpoints({
          GRIDCREW_M3_BROWSER_WEB_BASE_URL: web,
          GRIDCREW_M3_BROWSER_API_BASE_URL: api,
        }),
      { message: "m3.browser.private_configuration_rejected" },
    );
  });
}

function vector() {
  const tenant = randomUUID();
  const organization = randomUUID();
  const choices = Object.fromEntries(
    Object.entries(fieldKinds).map(([field, kind]) => [
      field,
      [
        {
          label: `Software ${field} v1`,
          reference: {
            kind,
            object_id: randomUUID(),
            version: 1,
            schema_version: 1,
            checksum: "a".repeat(64),
            scope: { tenant_id: tenant, organization_id: organization },
          },
        },
      ],
    ]),
  );
  return {
    schema_version: 1,
    tenant_id: tenant,
    organization_id: organization,
    organization_label: "Software organization",
    principal_id: randomUUID(),
    roles: Object.fromEntries(roleKeys.map((role) => [role, structuredClone(choices)])),
  };
}

function session() {
  return {
    cookies: [
      {
        name: "gridcrew_session",
        value: "software-only-cookie-never-an-account",
        domain: "127.0.0.1",
        path: "/",
        expires: 2_000_000_000,
        httpOnly: true,
        secure: false,
        sameSite: "Lax",
      },
    ],
    origins: [
      {
        origin: "http://127.0.0.1:5173",
        localStorage: [{ name: "private-marker", value: "software-marker" }],
      },
    ],
  };
}

await test("three-role profile preserves exact versioned references and ordinary prompt kind", () => {
  const value = vector();
  const parsed = parseProfile(value);
  assert.equal(parsed.principal_id, value.principal_id);
  assert.deepEqual(Object.keys(parsed.roles), [...roleKeys]);
  assert.equal(parsed.roles.file_verify.prompt[0]?.reference.kind, "prompt");
  assert.equal(parsed.roles.file_verify.skills[0]?.reference.checksum, "a".repeat(64));
});

for (const [name, change] of [
  [
    "unknown field",
    (value: Record<string, unknown>) => {
      value.api_key = "test-secret-marker";
    },
  ],
  [
    "missing role",
    (value: Record<string, unknown>) => {
      delete record(value.roles).source_cite;
    },
  ],
  [
    "wrong tenant",
    (value: Record<string, unknown>) => {
      value.tenant_id = randomUUID();
    },
  ],
  [
    "nil principal",
    (value: Record<string, unknown>) => {
      value.principal_id = "00000000-0000-0000-0000-000000000000";
    },
  ],
  [
    "missing choices",
    (value: Record<string, unknown>) => {
      record(record(value.roles).file_verify).skills = [];
    },
  ],
  [
    "duplicate choice",
    (value: Record<string, unknown>) => {
      const choices = record(record(value.roles).file_verify).skills as unknown[];
      choices.push(choices[0]);
    },
  ],
  [
    "wrong field kind",
    (value: Record<string, unknown>) => {
      const choices = record(record(value.roles).file_verify).skills as unknown[];
      record(record(choices[0]).reference).kind = "prompt";
    },
  ],
  [
    "non-integral version",
    (value: Record<string, unknown>) => {
      const choices = record(record(value.roles).file_verify).skills as unknown[];
      record(record(choices[0]).reference).version = 1.5;
    },
  ],
  [
    "unsupported schema",
    (value: Record<string, unknown>) => {
      const choices = record(record(value.roles).file_verify).skills as unknown[];
      record(record(choices[0]).reference).schema_version = 0;
    },
  ],
  [
    "workspace without organization",
    (value: Record<string, unknown>) => {
      const choices = record(record(value.roles).file_verify).skills as unknown[];
      const scope = record(record(record(choices[0]).reference).scope);
      scope.workspace_id = randomUUID();
      delete scope.organization_id;
    },
  ],
] as const) {
  await test(`profile rejects ${name} with a finite error`, () => {
    const value = record(vector());
    change(value);
    assert.throws(() => parseProfile(value), {
      message: "m3.browser.private_configuration_rejected",
    });
  });
}

await test("session input keeps only the actual app cookie, without origins or IDP cookies", () => {
  const value = session();
  value.cookies.push({ ...value.cookies[0]!, name: "IDP_COOKIE" });
  const parsed = parseSession(value, 1_000_000_000);
  assert.equal(parsed.cookies.length, 1);
  assert.equal(parsed.cookies[0]?.name, "gridcrew_session");
  assert.deepEqual(parsed.origins, []);
});

for (const change of ["expired", "domain", "path", "not_httponly", "duplicate", "empty"] as const) {
  await test(`session rejects ${change}`, () => {
    const value = session();
    const cookie = value.cookies[0]!;
    if (change === "expired") cookie.expires = 1;
    else if (change === "domain") cookie.domain = "example.com";
    else if (change === "path") cookie.path = "/other";
    else if (change === "not_httponly") cookie.httpOnly = false;
    else if (change === "duplicate") value.cookies.push({ ...cookie });
    else value.cookies = [];
    assert.throws(() => parseSession(value, 1_000_000_000), {
      message: "m3.browser.private_configuration_rejected",
    });
  });
}

await test("private file loading accepts only bounded owned single-link JSON", async () => {
  const root = await mkdtemp(join(tmpdir(), "gridcrew-m3-browser-unit-"));
  try {
    await chmod(root, 0o700);
    const path = join(root, "profile.json");
    await writeFile(path, JSON.stringify(vector()), { mode: 0o600, flag: "wx" });
    assert.equal((await loadProfile(path)).schema_version, 1);
    await chmod(path, 0o644);
    await assert.rejects(loadProfile(path), {
      message: "m3.browser.private_configuration_rejected",
    });
    await chmod(path, 0o600);
    await symlink(path, join(root, "alias.json"));
    await assert.rejects(loadProfile(join(root, "alias.json")), {
      message: "m3.browser.private_configuration_rejected",
    });
    await link(path, join(root, "hard.json"));
    await assert.rejects(loadProfile(path), {
      message: "m3.browser.private_configuration_rejected",
    });
    await writeFile(join(root, "large.json"), Buffer.alloc(65_537), { mode: 0o600 });
    await assert.rejects(loadProfile(join(root, "large.json")), {
      message: "m3.browser.private_configuration_rejected",
    });
    await writeFile(join(root, "invalid.json"), Buffer.from([0xff, 0xfe]), { mode: 0o600 });
    await assert.rejects(loadProfile(join(root, "invalid.json")), {
      message: "m3.browser.private_configuration_rejected",
    });
    await mkdir(join(root, "directory.json"), { mode: 0o700 });
    await assert.rejects(loadProfile(join(root, "directory.json")), {
      message: "m3.browser.private_configuration_rejected",
    });
    const state = join(root, "session.json");
    await writeFile(state, JSON.stringify(session()), { mode: 0o600 });
    assert.equal((await loadSession(state)).cookies.length, 1);
    await assert.rejects(loadSession(join(root, "missing.json")), {
      message: "m3.browser.private_configuration_rejected",
    });
  } finally {
    await rm(root, { recursive: true });
  }
});

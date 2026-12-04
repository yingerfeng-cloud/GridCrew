import { constants } from "node:fs";
import { open, type FileHandle } from "node:fs/promises";
import type { components } from "../../packages/ts/contracts/src/generated.ts";

export type Reference = components["schemas"]["AssetVersionContract"];

export const roleKeys = ["source_cite", "file_verify", "delivery_review"] as const;
export type RoleKey = (typeof roleKeys)[number];
export const fieldKinds = {
  workflow: "workflow",
  skills: "skill",
  tools: "tool",
  connectors: "connector",
  environments: "connector_environment",
  knowledge: "knowledge_snapshot",
  model_policy: "model_policy",
  autonomy_policy: "autonomy_policy",
  memory_policy: "memory_policy",
  data_scope_policy: "data_scope_policy",
  prompt: "prompt",
  permission_policies: "permission_policy",
} as const satisfies Partial<
  Record<keyof components["schemas"]["AssemblyContent"], Reference["kind"]>
>;
export type ChoiceField = keyof typeof fieldKinds;
export interface Choice {
  label: string;
  reference: Reference;
}
export interface BrowserProfile {
  schema_version: 1;
  tenant_id: string;
  organization_id: string;
  organization_label: string;
  principal_id: string;
  roles: Record<RoleKey, Record<ChoiceField, Choice[]>>;
}
export interface SessionCookie {
  name: string;
  value: string;
  domain: string;
  path: string;
  expires: number;
  httpOnly: boolean;
  secure: boolean;
  sameSite: "Strict" | "Lax" | "None";
}

export interface BrowserEndpoints {
  web: string;
  api: string;
}

const uuid = /^(?!0{8}-0{4}-0{4}-0{4}-0{12}$)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const checksum = /^[0-9a-f]{64}$/;
const multiple = new Set<ChoiceField>([
  "skills",
  "tools",
  "connectors",
  "environments",
  "knowledge",
  "permission_policies",
]);

function rejected(): never {
  // Values and file contents may include protected data. Keep all failures finite.
  throw new Error("m3.browser.private_configuration_rejected");
}

export function browserEndpoints(
  environment: Record<string, string | undefined> = process.env,
): BrowserEndpoints {
  const web = environment.GRIDCREW_M3_BROWSER_WEB_BASE_URL;
  const api = environment.GRIDCREW_M3_BROWSER_API_BASE_URL;
  if (web === undefined && api === undefined) {
    return { web: "http://127.0.0.1:5173", api: "http://127.0.0.1:8000" };
  }
  function origin(value: string | undefined): string {
    if (value === undefined) return rejected();
    try {
      const parsed = new URL(value);
      const port = Number(parsed.port);
      if (
        parsed.protocol !== "http:" ||
        parsed.hostname !== "127.0.0.1" ||
        !Number.isInteger(port) ||
        port < 1024 ||
        port > 65535 ||
        parsed.origin !== value
      )
        return rejected();
      return parsed.origin;
    } catch {
      return rejected();
    }
  }
  const endpoints = { web: origin(web), api: origin(api) };
  if (endpoints.web === endpoints.api) return rejected();
  return endpoints;
}

export function record(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return rejected();
  return value as Record<string, unknown>;
}

function exact(value: Record<string, unknown>, allowed: readonly string[]): void {
  if (Object.keys(value).some((key) => !allowed.includes(key))) rejected();
}

function identifier(value: unknown): string {
  return typeof value === "string" && uuid.test(value) ? value : rejected();
}

function label(value: unknown): string {
  return typeof value === "string" && value.trim() && value.length <= 512 ? value : rejected();
}

export function parseProfile(value: unknown): BrowserProfile {
  const input = record(value);
  exact(input, [
    "schema_version",
    "tenant_id",
    "organization_id",
    "organization_label",
    "principal_id",
    "roles",
  ]);
  if (input.schema_version !== 1) rejected();
  const tenant = identifier(input.tenant_id);
  const organization = identifier(input.organization_id);
  const roles = record(input.roles);
  exact(roles, roleKeys);
  const parsed = {} as BrowserProfile["roles"];
  for (const key of roleKeys) {
    const choices = record(roles[key]);
    exact(choices, Object.keys(fieldKinds));
    const result = {} as Record<ChoiceField, Choice[]>;
    for (const field of Object.keys(fieldKinds) as ChoiceField[]) {
      const values = choices[field];
      if (
        !Array.isArray(values) ||
        values.length > 16 ||
        (!multiple.has(field) && values.length !== 1)
      )
        rejected();
      if (["skills", "permission_policies"].includes(field) && values.length === 0) rejected();
      const seen = new Set<string>();
      result[field] = values.map((item: unknown) => {
        const choice = record(item);
        exact(choice, ["label", "reference"]);
        const ref = record(choice.reference);
        exact(ref, ["kind", "object_id", "version", "checksum", "schema_version", "scope"]);
        const scope = record(ref.scope);
        exact(scope, ["tenant_id", "organization_id", "workspace_id"]);
        const id = identifier(ref.object_id);
        const schema = ref.schema_version === undefined ? 1 : ref.schema_version;
        if (
          ref.kind !== fieldKinds[field] ||
          !Number.isSafeInteger(ref.version) ||
          (ref.version as number) < 1 ||
          !Number.isSafeInteger(schema) ||
          (schema as number) < 1 ||
          typeof ref.checksum !== "string" ||
          !checksum.test(ref.checksum) ||
          identifier(scope.tenant_id) !== tenant ||
          (scope.organization_id != null && identifier(scope.organization_id) !== organization) ||
          (scope.workspace_id != null && scope.organization_id == null) ||
          (scope.workspace_id != null && !uuid.test(identifier(scope.workspace_id)))
        )
          rejected();
        const version = ref.version as number;
        const identity = `${id}:${version}`;
        if (seen.has(identity)) rejected();
        seen.add(identity);
        return {
          label: label(choice.label),
          reference: {
            kind: fieldKinds[field],
            object_id: id,
            version,
            checksum: ref.checksum,
            schema_version: schema as number,
            scope: {
              tenant_id: tenant,
              ...(scope.organization_id == null ? {} : { organization_id: organization }),
              ...(scope.workspace_id == null
                ? {}
                : { workspace_id: identifier(scope.workspace_id) }),
            },
          },
        };
      });
    }
    parsed[key] = result;
  }
  return {
    schema_version: 1,
    tenant_id: tenant,
    organization_id: organization,
    organization_label: label(input.organization_label),
    principal_id: identifier(input.principal_id),
    roles: parsed,
  };
}

async function privateJSON(path: string | undefined, limit: number): Promise<unknown> {
  if (!path) return rejected();
  let file: FileHandle | undefined;
  try {
    file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const info = await file.stat();
    if (
      !info.isFile() ||
      info.nlink !== 1 ||
      info.uid !== process.getuid?.() ||
      (info.mode & 0o777) !== 0o600 ||
      info.size > limit
    )
      return rejected();
    const bytes = Buffer.alloc(limit + 1);
    const count = (await file.read(bytes, 0, bytes.length, 0)).bytesRead;
    if (count > limit) return rejected();
    const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, count));
    return JSON.parse(text) as unknown;
  } catch {
    return rejected();
  } finally {
    await file?.close();
  }
}

export async function loadProfile(
  path = process.env.GRIDCREW_M3_BROWSER_PROFILE_PATH,
): Promise<BrowserProfile> {
  return parseProfile(await privateJSON(path, 65_536));
}

export function parseSession(
  value: unknown,
  now = Date.now() / 1000,
): { cookies: SessionCookie[]; origins: [] } {
  const state = record(value);
  if (!Array.isArray(state.cookies) || state.cookies.length > 64) return rejected();
  const matches = state.cookies.map(record).filter((cookie) => cookie.name === "gridcrew_session");
  if (matches.length !== 1) return rejected();
  const cookie = matches[0]!;
  if (
    typeof cookie.value !== "string" ||
    !/^[A-Za-z0-9_.-]{16,4096}$/.test(cookie.value) ||
    cookie.domain !== "127.0.0.1" ||
    cookie.path !== "/" ||
    cookie.httpOnly !== true ||
    cookie.secure !== false ||
    !["Strict", "Lax"].includes(String(cookie.sameSite)) ||
    typeof cookie.expires !== "number" ||
    !Number.isFinite(cookie.expires) ||
    (cookie.expires !== -1 && cookie.expires <= now)
  )
    return rejected();
  // Only the existing app session travels to the new context; no IDP cookies,
  // localStorage, model credentials or client assertions are copied into it.
  return {
    cookies: [
      {
        name: "gridcrew_session",
        value: cookie.value,
        domain: "127.0.0.1",
        path: "/",
        expires: cookie.expires,
        httpOnly: true,
        secure: false,
        sameSite: cookie.sameSite as "Strict" | "Lax",
      },
    ],
    origins: [],
  };
}

export async function loadSession(path = process.env.GRIDCREW_M3_BROWSER_STORAGE_STATE_PATH) {
  return parseSession(await privateJSON(path, 262_144));
}

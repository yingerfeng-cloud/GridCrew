import type { components, CurrentPrincipal, TaskView } from "@gridcrew/contracts";
import type { FormalTargetList, FormalTaskRequest } from "../src/formalTaskApi";
import raw from "./fixtures/formal-tasks.json";
type S = components["schemas"];
export const fixture = raw as unknown as {
  principal: CurrentPrincipal;
  request: FormalTaskRequest;
  task: TaskView;
  location: string;
  authority: S["CurrentAuthorizationScope"];
  workspaces: S["WorkspaceList"];
  artifacts: S["ArtifactList"];
  targets: FormalTargetList;
  gray_targets: FormalTargetList;
  versions: Record<string, S["ArtifactVersionList"]>;
};
export const response = (body: unknown, status = 200, headers?: HeadersInit) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
export type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
export const url = (input: RequestInfo | URL) =>
  new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url);

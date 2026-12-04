import type {
  components,
  CreateFormalScheduleRequest,
  CurrentPrincipal,
  ReviseFormalScheduleRequest,
  ScheduleControlReceiptView,
  ScheduleView,
} from "@gridcrew/contracts";
import type { FormalTargetList } from "../src/formalTaskApi";
import raw from "./fixtures/formal-schedules.json";
type S = components["schemas"];
export const fixture = raw as unknown as {
  principal: CurrentPrincipal;
  request: CreateFormalScheduleRequest;
  revision_request: ReviseFormalScheduleRequest;
  authority: S["CurrentAuthorizationScope"];
  workspaces: S["WorkspaceList"];
  artifacts: S["ArtifactList"];
  services: S["ServiceIdentityList"];
  versions: Record<string, S["ArtifactVersionList"]>;
  targets: FormalTargetList;
  gray_targets: FormalTargetList;
  created: ScheduleView;
  revised: ScheduleView;
  created_receipt: ScheduleControlReceiptView;
  created_ack: ScheduleControlReceiptView;
  revision_receipt: ScheduleControlReceiptView;
  revision_ack: ScheduleControlReceiptView;
  location: string;
};
export { response, url, type Fetch } from "./formalTaskTestFixture";

import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useQuery } from "@tanstack/react-query";
import { loadFormalArtifacts, loadFormalWorkspaces } from "./formalTaskApi";

export function useFormalResources(
  principal: CurrentPrincipal,
  policy: string,
  workspaceId: string | undefined,
  allowed: boolean,
) {
  const identity = `${principal.principal_id}:${principal.selected_tenant_id}`;
  const key = ["formal-resources", identity, policy];
  const spaces = useQuery({
    queryKey: [...key, "workspaces"],
    queryFn: ({ signal }) => loadFormalWorkspaces(principal, signal),
    enabled: allowed,
    refetchOnWindowFocus: "always",
  });
  const spacesReady = allowed && spaces.isSuccess && !spaces.isFetching;
  const workspaces = spacesReady ? spaces.data : [];
  const workspace = workspaces.find((w) => w.id === workspaceId);
  const inputs = useQuery({
    queryKey: [...key, "artifacts", workspace?.id],
    queryFn: ({ signal }) => loadFormalArtifacts(principal, workspace!, signal),
    enabled: !!workspace,
    refetchOnWindowFocus: "always",
  });
  const inputsReady = !!workspace && inputs.isSuccess && !inputs.isFetching;
  return {
    workspaces,
    workspace,
    spacesReady,
    inputsReady,
    artifacts: inputsReady ? inputs.data : [],
    error: spaces.error ?? inputs.error,
  };
}

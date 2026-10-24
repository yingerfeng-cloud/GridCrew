import type { components } from "@gridcrew/contracts";

import { request } from "./api";
import type { EvaluationCandidate } from "./evaluationRunApi";

export type PublicationFunding = components["schemas"]["PublicationFundingView"];
const reasonKeys = new Set([
  "funding_not_enrolled",
  "funding_accounts_missing",
  "funding_unused",
  "funding_counter_mismatch",
  "funding_invalid_graph",
  "funding_limit_exceeds_authorization",
  "funding_ceiling_exceeded",
  "funding_reservations_unresolved",
]);

export async function readPublicationFunding(
  candidate: EvaluationCandidate,
  signal?: AbortSignal,
): Promise<PublicationFunding> {
  const value = await request<PublicationFunding>(
    `/api/v1/employee-releases/${encodeURIComponent(candidate.release_id)}/publication-funding-check`,
    { cache: "no-store", signal },
  );
  const basis = value.verification_basis ?? null;
  const retained = value.retained_reservations ?? null;
  if (
    value.release_id !== candidate.release_id ||
    value.employee_id !== candidate.snapshot.employee_id ||
    value.tenant_id !== candidate.snapshot.scope.tenant_id ||
    value.candidate_checksum !== candidate.checksum ||
    value.profile_key !== "m3-acceptance-v1" ||
    value.scope !== "shared_funding_observation_without_balances" ||
    value.publication_qualification !== "not_issued" ||
    (basis !== null && basis !== "bounded_test_ledger") ||
    (retained !== null && !["present", "absent"].includes(retained)) ||
    (basis === null && retained !== null) ||
    (basis !== null && (value.source_checksum === null) !== (retained === null)) ||
    !["passed", "failed", "unknown"].includes(value.status) ||
    new Set(value.reasons).size !== value.reasons.length ||
    value.reasons.length > 8 ||
    value.reasons.some((v) => !reasonKeys.has(v)) ||
    (value.source_checksum !== null &&
      (typeof value.source_checksum !== "string" ||
        !/^[0-9a-f]{64}$/.test(value.source_checksum))) ||
    (value.status === "passed") !== (value.reasons.length === 0) ||
    (value.source_checksum === null) !==
      (value.reasons.length === 1 && value.reasons[0] === "funding_not_enrolled")
  )
    throw new Error("预算核验与当前候选版本或来源状态不一致，请重新核对");
  return value;
}

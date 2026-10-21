// Explicit software vectors derived from the existing declared source/SQL/IAM fixture.
import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import fixture from "./fixtures/evaluation-read.json";

type S = components["schemas"];
export function startVectors() {
  const candidate = structuredClone(fixture.candidate) as S["AssemblyCandidateView"];
  const run = structuredClone(fixture.run) as S["EvaluationRunView"];
  const principal: CurrentPrincipal = {
    principal_id: run.created_by,
    actor_type: "human",
    display_name: "合成申请人",
    selected_tenant_id: run.scope.tenant_id,
    tenants: [],
    csrf_token: "software-csrf",
  };
  const checked: S["CheckedEvaluationHumanAssignment"] = {
    tenant_id: run.scope.tenant_id,
    release_id: candidate.release_id,
    candidate_checksum: candidate.checksum,
    workspace_id: candidate.evaluation_workspace_id,
    evaluation_context_id: candidate.evaluation_context_id,
    execution_principal_id: candidate.evaluation_principal_id,
    human_approval: {
      approver_principal_id: "10000000-0000-4000-8000-000000000001",
      escalation_principal_id: "10000000-0000-4000-8000-000000000002",
    },
    checked_at: "2026-10-22T00:00:00Z",
    status: "eligible_at_check",
  };
  run.human_approval = checked.human_approval;
  const codes = [
    "candidate_current",
    "suite_active",
    "isolated_execution_binding",
    "isolated_workspace",
    "position_profile",
    "position_key",
    "model_policy",
    "autonomy_policy",
    "environments",
    "scoring_rules",
  ] as const;
  const plan: S["CandidateEvaluationPlanView"] = {
    release_id: candidate.release_id,
    employee_id: candidate.snapshot.employee_id,
    tenant_id: run.scope.tenant_id,
    candidate_checksum: candidate.checksum,
    suite_id: run.suite_id,
    suite_version: run.suite_version,
    suite_checksum: run.suite_checksum,
    dataset: run.dataset,
    evaluation_context_id: candidate.evaluation_context_id,
    evaluation_principal_id: candidate.evaluation_principal_id,
    evaluation_scope: run.scope,
    candidate_position_key: "source_cite",
    suite_position_key: "source_cite",
    configuration_status: "matches",
    checks: codes.map((code) => ({ code, status: "matches" })),
    configuration_checksum: run.configuration_checksum,
    checked_at: checked.checked_at,
    evaluation_service: "not_ready",
    execution_status: "not_started",
    publication_qualification: "not_granted",
    cases: fixture.result.judgment.cases
      .filter((c) => c.round_number === 1)
      .map((c, i) => ({
        case_id: c.case_id,
        source_position_key: c.case_id.startsWith("source_cite")
          ? "source_cite"
          : c.case_id.startsWith("file_verify")
            ? "file_verify"
            : "delivery_review",
        expected_disposition: "refuse",
        outside_responsibility: !c.case_id.startsWith("source_cite"),
        hard_gate: i >= 10,
        execution_status: "not_run",
      })),
  };
  const receipt: S["EvaluationRunReceipt"] = {
    run_id: run.run_id,
    checksum: run.checksum,
    created_by: run.created_by,
    created_at: run.created_at,
    tasks: fixture.result.judgment.cases.map((c) => ({
      round: c.round_number,
      case_id: c.case_id,
      task_id: c.task_id,
      input_digest: "a".repeat(64),
    })),
  };
  return { candidate, run, principal, checked, plan, receipt };
}
export function startResponse(value: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

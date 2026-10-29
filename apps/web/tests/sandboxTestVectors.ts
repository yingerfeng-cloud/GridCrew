// Explicit software vectors. These are not registered sources or live execution evidence.
import type { components, TaskView } from "@gridcrew/contracts";
import candidateFixture from "./fixtures/candidate-history.json";
import taskFixture from "./fixtures/formal-tasks.json";
import { sandboxAttempt } from "../src/sandboxTaskApi";

type S = components["schemas"];
export function sandboxVectors() {
  const candidate = structuredClone(candidateFixture.receipt) as S["AssemblyCandidateView"];
  const principal = { ...taskFixture.principal };
  const dataset: S["EvaluationDatasetView"] = {
    id: "11111111-1111-4111-8111-111111111111",
    tenant_id: principal.selected_tenant_id,
    organization_id: "22222222-2222-4222-8222-222222222222",
    workspace_id: "33333333-3333-4333-8333-333333333333",
    owner_principal_id: principal.principal_id,
    business_key: "software-old-readable",
    name: "旧可读空间数据集",
    current_version: 2,
    status: "active",
  };
  const fixed: S["EvaluationDatasetVersionView"] = {
    dataset,
    checksum: "a".repeat(64),
    created_by: principal.principal_id,
    created_at: "2026-10-29T00:00:00Z",
    snapshot: {
      schema_version: 2,
      dataset_id: dataset.id,
      version: 2,
      tenant_id: dataset.tenant_id,
      organization_id: dataset.organization_id,
      workspace_id: dataset.workspace_id,
      preset_key: "gridcrew.m3.synthetic.preparation.v1",
      preset_checksum: "b".repeat(64),
      case_count: 60,
      qualification: "registered_sources_runtime_validation_pending",
      fixtures: [],
      request_manifest: {
        profile: "gridcrew.m3.synthetic.requests.v1",
        preset_checksum: "b".repeat(64),
        cases: [{ case_id: "file_verify-N04", requests: [] }],
      },
    },
  };
  const payload = {
    candidate_checksum: candidate.checksum,
    dataset: { dataset_id: dataset.id, version: 2, checksum: fixed.checksum },
    case_id: "file_verify-N04",
    budget_round_key: "sandbox-manual",
    reason: "合成单次测试软件验证",
  };
  const attempt = sandboxAttempt(principal, candidate, payload);
  const task = structuredClone(taskFixture.task) as TaskView;
  task.employee_release_id = candidate.release_id;
  task.workspace_id = candidate.evaluation_workspace_id;
  task.input_manifest = {
    ...task.input_manifest,
    purpose: "sandbox",
    employee_id: candidate.snapshot.employee_id,
    execution_principal_id: candidate.evaluation_principal_id,
    evaluation_context_id: candidate.evaluation_context_id,
  };
  const receipt = { purpose: "sandbox", counts_toward_evaluation: false, task };
  return { principal, candidate, dataset, fixed, payload, attempt, task, receipt };
}
export const sandboxJson = (value: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });

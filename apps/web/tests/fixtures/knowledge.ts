import type { components } from "@gridcrew/contracts";
import type { Knowledge, KnowledgeCreate, SourceChoice } from "../../src/knowledgeApi";
export { principal } from "./runtime-policies";

// Synthetic software fixtures only; not registered sources or object-store evidence.
export const scope = { tenant_id: "software-tenant", organization_id: null, workspace_id: null };
export const choice: SourceChoice = {
  key: "evidence:software-evidence:",
  label: "证据 · synthetic · accepted-source",
  scope,
  reference: {
    item_key: "source-1",
    kind: "evidence",
    artifact_id: null,
    artifact_version: null,
    evidence_id: "software-evidence",
    checksum: "b".repeat(64),
    read_purpose: "assembly_reference",
  },
};
export const payload: KnowledgeCreate = {
  metadata: {
    business_key: "software.knowledge",
    name: "合成资料快照",
    organization_id: null,
    workspace_id: null,
    owner_principal_id: "software-author",
    reason: "固定验收来源",
  },
  sources: [choice.reference],
};
export const snapshot: Knowledge = {
  id: "software-knowledge",
  ...scope,
  business_key: payload.metadata.business_key,
  name: payload.metadata.name,
  owner_principal_id: payload.metadata.owner_principal_id,
  status: "active",
  revision: 1,
  checksum: "a".repeat(64),
  snapshot: {
    kind: "knowledge_snapshot",
    object_id: "software-knowledge",
    version: 1,
    scope,
    definition: {
      kind: "knowledge_snapshot",
      schema_version: 1,
      name: payload.metadata.name,
      items: [{ ...choice.reference, data_time: "2026-10-14T01:00:00Z" }],
    },
  },
};
export const evidence: components["schemas"]["EvidenceView"] = {
  id: "software-evidence",
  ...scope,
  source_kind: "synthetic",
  source: "accepted-source",
  request_id: null,
  service_or_model_version: null,
  data_time: "2026-10-14T01:00:00Z",
  checksum: choice.reference.checksum,
  verification_status: "verified",
  verification_details: {},
  schema_version: 1,
  actor_id: "software-author",
  correlation_id: "software",
  trace_id: "a".repeat(32),
  created_at: "2026-10-14T01:00:00Z",
};

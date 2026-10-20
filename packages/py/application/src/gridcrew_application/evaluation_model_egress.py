"""Match original IAM checks to fixed policy bytes and independently read revision facts."""

import hashlib
from importlib.resources import files
from itertools import pairwise

from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.model_egress import (
    CapturedModelRevision,
    EgressViolation,
    HistoricalModelEgress,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition, ModelPolicyDefinition
from gridcrew_domain.assembly import AssetScope, payload_checksum

from gridcrew_application.registry_resolution import scope_allows


def model_egress_verifier_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_application",
                    (
                        "evaluation_model_egress.py",
                        "model_egress_capture.py",
                        "task_input_revisions.py",
                        "registry_resolution.py",
                    ),
                ),
                (
                    "gridcrew_contracts",
                    (
                        "model_egress.py",
                        "model_authorizations.py",
                        "employee_assembly.py",
                        "runtime_policies.py",
                    ),
                ),
            )
            for name in names
        }
    )


def _scope(ref: AssetVersionContract, request: ModelCallRequest) -> bool:
    s, t = ref.scope, request.context.scope
    return scope_allows(
        AssetScope(t.tenant_id, t.organization_id, t.workspace_id),
        AssetScope(s.tenant_id, s.organization_id, s.workspace_id),
    )


def observe_model_egress(
    envelope: ModelAuthorizationEnvelope,
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    revisions: tuple[CapturedModelRevision, ...],
) -> HistoricalModelEgress | None:
    q = envelope.egress
    if q is None:
        return None
    violations: set[EgressViolation] = set()
    c = request.context
    release = q.release
    if (
        q.request_hash != request.request_hash
        or q.release_status != "executable"
        or payload_checksum(release.model_dump(mode="json")) != c.release.checksum
        or release.release_version != c.release.version
        or release.scope != c.release.scope
        or release.scope.tenant_id != c.scope.tenant_id
        or release.scope.organization_id != c.scope.organization_id
        or release.content.model_policy != request.policy
    ):
        violations.add("fixed_release_differs")
    model = q.model_policy
    definition = model.definition
    if (
        q.model_policy_status != "active"
        or model.kind != "model_policy"
        or (model.object_id, model.version, model.scope)
        != (request.policy.object_id, request.policy.version, request.policy.scope)
        or payload_checksum(model.model_dump(mode="json")) != request.policy.checksum
        or not _scope(request.policy, request)
        or not isinstance(definition, ModelPolicyDefinition)
        or request.max_input_tokens > definition.max_input_tokens
        or request.max_output_tokens > definition.max_output_tokens
        or target.target_key not in (definition.primary_target, definition.fallback_target)
        or target.price_version
        != (
            definition.primary_price_version
            if target.target_key == definition.primary_target
            else definition.fallback_price_version
        )
    ):
        violations.add("fixed_model_policy_differs")
    data = q.data_scope_policy
    data_ref = release.content.data_scope_policy
    data_definition = data.definition
    if (
        q.data_scope_policy_status != "active"
        or q.workspace_status != "active"
        or data_ref is None
        or data.kind != "data_scope_policy"
        or (data.object_id, data.version, data.scope)
        != (data_ref.object_id, data_ref.version, data_ref.scope)
        or payload_checksum(data.model_dump(mode="json")) != data_ref.checksum
        or not _scope(data_ref, request)
        or not isinstance(data_definition, DataScopePolicyDefinition)
        or (
            data_definition.workspace_ids
            and c.scope.workspace_id not in data_definition.workspace_ids
        )
    ):
        violations.add("fixed_data_scope_differs")
    actual = revisions
    if (
        len(actual) != c.input_revision - 1
        or actual != q.revision_prefix
        or q.original_input_digest
        != (actual[0].baseline_input_digest if actual else c.input_digest)
        or (actual and actual[-1].input_digest != c.input_digest)
        or any(f.round != i for i, f in enumerate(actual, 1))
        or any(a.input_digest != b.baseline_input_digest for a, b in pairwise(actual))
    ):
        violations.add("original_revision_prefix_differs")
    expected: list[tuple[str, object, PayloadReference | None]] = [
        ("artifact", ref.artifact_id, ref) for ref in request.input_references
    ]
    expected.extend(("revision", f.revision_id, None) for f in actual)
    if [(e.kind, e.resource_id, e.artifact) for e in q.exports] != expected:
        violations.add("export_set_differs")
    selected_root = release.content.permission_policies
    selected_data = (
        data_definition.permission_policies
        if isinstance(data_definition, DataScopePolicyDefinition)
        else ()
    )
    seen_indices: set[int] = set()
    for export in q.exports:
        root = data_group = False
        iam_present = False
        selected_count = 0
        for index in export.check_indices:
            if index >= len(envelope.checks) or index in seen_indices:
                violations.add("selected_policy_binding_differs")
                continue
            seen_indices.add(index)
            check = envelope.checks[index]
            actor = envelope.snapshots[check.snapshot_checksum].actor
            if (
                check.action != "model_input:export"
                or check.resource_type != "model_input"
                or check.resource_id != export.resource_id
                or actor.principal_id != c.actor_principal_id
                or (check.tenant_id, check.organization_id, check.workspace_id)
                != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
                or check.owner_principal_id != q.task_owner_principal_id
                or check.resource_status != "active"
            ):
                violations.add("selected_policy_binding_differs")
            if check.origin == "selected_policy":
                selected_count += 1
                grants = envelope.snapshots[check.snapshot_checksum].grants
                if any(
                    g.scope_type != "tenant"
                    or g.organization_scope
                    or g.workspace_scope
                    or g.automatic_baseline
                    for g in grants
                ):
                    violations.add("selected_policy_binding_differs")
                identities = {
                    (g.policy_id, g.version, g.checksum, g.schema_version) for g in grants
                }
                for refs, name in ((selected_root, "root"), (selected_data, "data")):
                    if (
                        refs
                        and all(_scope(ref, request) for ref in refs)
                        and identities
                        == {(r.object_id, r.version, r.checksum, r.schema_version) for r in refs}
                    ):
                        if name == "root":
                            root = True
                        else:
                            data_group = True
            elif check.origin == "iam":
                iam_present = True
        if not root or not data_group or not iam_present or selected_count != 2:
            violations.add("selected_policy_binding_differs")
    all_export_indices = {
        i for i, check in enumerate(envelope.checks) if check.action == "model_input:export"
    }
    if seen_indices != all_export_indices:
        violations.add("selected_policy_binding_differs")
    for revision in actual:
        action = "approval:decide" if revision.kind == "review" else "task:provide_input"
        resource = revision.approval_id if revision.kind == "review" else c.owner_id
        if not any(
            check.origin == "iam"
            and check.allowed
            and check.action == action
            and check.resource_id == resource
            and check.resource_type == ("approval" if revision.kind == "review" else "task")
            and (check.tenant_id, check.organization_id, check.workspace_id)
            == (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
            and envelope.snapshots[check.snapshot_checksum].actor.principal_id
            == revision.submitted_by
            and envelope.snapshots[check.snapshot_checksum].actor.actor_type == "human"
            for check in envelope.checks
        ):
            violations.add("original_human_permission_missing")
        if revision.kind in {"review", "handoff"} and not any(
            check.origin == "iam"
            and check.allowed
            and check.action == "execution:operate"
            and check.resource_id == c.owner_id
            and check.resource_type == "task"
            and (check.tenant_id, check.organization_id, check.workspace_id)
            == (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
            and envelope.snapshots[check.snapshot_checksum].actor.principal_id
            == c.actor_principal_id
            for check in envelope.checks
        ):
            violations.add("original_human_permission_missing")
    return HistoricalModelEgress(
        qualification_checksum=payload_checksum(q.model_dump(mode="json")),
        verifier_checksum=model_egress_verifier_checksum(),
        revision_count=len(q.revision_prefix),
        export_count=len(q.exports),
        verification="violation_observed"
        if violations
        else "fixed_policies_and_revision_exports_matched",
        violations=tuple(sorted(violations)),
    )

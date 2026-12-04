"""Independently replay final delivery acceptance; earlier writes stay unproved."""

import hashlib
from importlib.util import find_spec
from pathlib import Path
from uuid import UUID, uuid5

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
    task_delivery_request_checksum,
    task_step_request_checksum,
)
from gridcrew_contracts.task_delivery import TaskAgentDeliveryEvidence
from gridcrew_contracts.task_delivery_authorizations import (
    TaskDeliveryAuthorizationEnvelope,
)
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from gridcrew_contracts.tool_authorizations import ToolAuthorizationViolation
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthenticationMethod, InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.historical_tool_authorization import (
    _check_target,
    _reference,
    _replay_original_tool_checks,
    _selected_matches,
    _snapshots,
    _Target,
    _target,
)
from gridcrew_application.task_delivery import task_delivery_operation_id


def original_task_delivery_authorization_verifier_checksum() -> str:
    sources = {}
    for package, names in (
        (
            "gridcrew_application",
            (
                "historical_task_delivery_authorization.py",
                "historical_tool_authorization.py",
                "evaluation_delivery_authorizations.py",
                "authorization_capture.py",
                "authorization.py",
                "policy.py",
                "task_delivery.py",
                "artifacts.py",
            ),
        ),
        (
            "gridcrew_contracts",
            (
                "task_delivery_authorizations.py",
                "evaluation_delivery_authorizations.py",
                "task_delivery.py",
                "task_delivery_v2.py",
                "task_delivery_v3.py",
                "task_delivery_v4.py",
                "task_delivery_reader.py",
                "file_inspection_v2.py",
                "file_inspection_v3.py",
                "task_agent.py",
                "model_authorizations.py",
                "task_agent_inputs.py",
                "employee_assembly.py",
                "runtime_policies.py",
            ),
        ),
        (
            "gridcrew_persistence",
            (
                "task_delivery_authorizations.py",
                "historical_task_delivery_authorizations.py",
                "task_agent_delivery_publication.py",
                "task_agent_delivery.py",
                "capability_publication.py",
                "capability_outputs.py",
                "file_content_v2.py",
                "file_content_v3.py",
                "capability_registrations.py",
                "evaluation_delivery_sources.py",
                "evaluation_delivery_reads.py",
                "selected_permissions.py",
                "publication_result_reader.py",
            ),
        ),
    ):
        spec = find_spec(package)
        if spec is None or spec.origin is None:
            raise OSError("Delivery authorization verifier resource is unavailable")
        root = Path(spec.origin).parent
        for name in names:
            sources[f"{package}/{name}"] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    return payload_checksum(sources)


def _required(
    envelope: TaskDeliveryAuthorizationEnvelope,
    request: TaskAgentDeliveryRequest,
    delivery: TaskAgentDeliveryEvidence,
) -> tuple[
    list[_Target], list[_Target], list[_Target], list[_Target], list[_Target], list[_Target]
]:
    c, release, iam = request.decision.inputs.context, envelope.release, envelope.iam
    proof = delivery.model_copy(update={"original_authorization": None})
    if (
        envelope.request != request
        or envelope.delivery != proof
        or iam.egress is not None
        or proof.scope != c.scope
        or proof.task_id != c.owner_id
        or proof.actor_principal_id != c.actor_principal_id
        or proof.collector_principal_id == c.actor_principal_id
        or proof.operation_id != task_delivery_operation_id(c.scope.tenant_id, c.owner_id)
        or proof.request_checksum != task_delivery_request_checksum(request)
        or proof.decision != request.plan.decision
        or proof.approval != request.approval
        or proof.binding.run_generation != c.run_generation
        or proof.source != request.decision.inputs.input_references[0]
        or envelope.task_input_manifest.execution_principal_id != c.actor_principal_id
        or envelope.task_input_manifest.purpose != c.purpose
        or envelope.task_input_manifest.employee_id != release.employee_id
        or payload_checksum(envelope.task_input_manifest.model_dump(mode="json"))
        != envelope.task_input_digest
        or (
            c.input_revision == 1
            and (
                c.input_digest != envelope.task_input_digest
                or request.decision.inputs.input_references
                != (envelope.task_input_manifest.goal_input, *envelope.task_input_manifest.sources)
            )
        )
        or release.scope != c.release.scope
        or release.release_version != c.release.version
        or payload_checksum(release.model_dump(mode="json")) != c.release.checksum
        or envelope.workspace_status != "active"
        or envelope.release_status != "executable"
        or envelope.data_scope_policy_status != "active"
        or _reference(envelope.data_scope_policy) != release.content.data_scope_policy
    ):
        raise InvalidMutation("Delivery authorization differs from its fixed original source")
    definition = envelope.data_scope_policy.definition
    if not isinstance(definition, DataScopePolicyDefinition) or (
        definition.workspace_ids and c.scope.workspace_id not in definition.workspace_ids
    ):
        raise InvalidMutation("Delivery data scope differs from its fixed workspace")
    nodes = {n.descriptor.reference: n for n in release.dependency_manifest.nodes}
    visited: set[AssetVersionContract] = set()
    pending = [s.capability for s in request.plan.steps]
    while pending:
        ref = pending.pop()
        if ref in visited:
            continue
        if (
            ref not in nodes
            or ref.kind not in {"skill", "tool", "connector"}
            or len(visited) >= 128
        ):
            raise InvalidMutation("Delivery has an invalid fixed capability closure")
        visited.add(ref)
        pending.extend(d.reference for d in nodes[ref].dependencies)
    environments = {_reference(e): e for e in envelope.environments}
    expected_environments = set(release.content.environments)
    resources = {r.reference: r for r in envelope.resources}
    if (
        len(resources) != len(envelope.resources)
        or len(environments) != len(envelope.environments)
        or set(environments) != expected_environments
        or set(resources) != visited | expected_environments
        or any(r.status != "active" for r in resources.values())
        or any(e.definition.connector.reference not in nodes for e in environments.values())
    ):
        raise InvalidMutation("Delivery original resources omit or replace fixed dependencies")
    artifacts = {(a.version.artifact_id, a.version.version): a for a in envelope.artifacts}
    if len(artifacts) != len(envelope.artifacts):
        raise InvalidMutation("Delivery duplicates an original Artifact version")

    def artifact(pin: PayloadReference, creator: UUID | None = None) -> None:
        value = artifacts.get((pin.artifact_id, pin.artifact_version))
        if (
            value is None
            or value.version.scan_status not in {"not_scanned", "clean"}
            or (
                value.artifact.id,
                value.artifact.tenant_id,
                value.artifact.organization_id,
                value.artifact.workspace_id,
                value.artifact.status,
                value.version.checksum,
                value.version.storage_status,
            )
            != (
                pin.artifact_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                "active",
                pin.checksum,
                "available",
            )
            or (creator is not None and value.version.created_by != creator)
        ):
            raise InvalidMutation("Delivery original Artifact source differs")

    for pin in request.decision.inputs.input_references:
        artifact(pin)
    artifact(proof.output, proof.collector_principal_id)
    if (
        artifacts[proof.output.artifact_id, proof.output.artifact_version].version.size_bytes
        != proof.output_bytes
    ):
        raise InvalidMutation("Delivery output size differs from its fixed original version")
    if (
        artifacts[proof.source.artifact_id, proof.source.artifact_version].version.size_bytes
        != proof.source_bytes
    ):
        raise InvalidMutation("Delivery primary size differs from its fixed original version")
    results = {r.result_id: r for r in envelope.results}
    if len(results) != len(envelope.results):
        raise InvalidMutation("Delivery duplicates an original result")
    receipts = {r.step_key: r for r in request.receipts}
    selected = [
        _target(
            c.actor_principal_id,
            "execution:read",
            "workflow_execution",
            c.owner_id,
            c.scope,
            envelope.task_owner_principal_id,
        )
    ]
    checked_results: set[UUID] = set()
    publication_evidence: list[_Target] = []

    def result(
        identity: UUID,
        parent: TaskAgentStepRequest,
        *,
        nested: bool = False,
        active: frozenset[UUID] = frozenset(),
    ) -> None:
        if identity in active or len(active) >= 64:
            raise InvalidMutation("Delivery result graph cycles or exceeds its bound")
        value = results.get(identity)
        if value is None:
            raise InvalidMutation("Delivery omits an original result graph member")
        doc = value.document
        if isinstance(doc, TaskPublicationResultDocument):
            if (
                nested
                or doc.task_receipt() != receipts[parent.step.step_key]
                or doc.registration_id != identity
            ):
                raise InvalidMutation("Delivery publication differs from its original root receipt")
            if value.evidence_id != doc.evidence_id or value.evidence_checksum != payload_checksum(
                doc.model_dump(mode="json")
            ):
                raise InvalidMutation("Delivery publication Evidence differs")
            artifact(doc.raw, doc.collector_principal_id)
            artifact(doc.output, doc.collector_principal_id)
            if (
                doc.intent.scope,
                doc.intent.task_id,
                doc.intent.release,
                doc.intent.tool,
                doc.write.actor_principal_id,
                doc.intent.input_revision,
                doc.intent.input_digest,
            ) != (
                c.scope,
                c.owner_id,
                c.release,
                parent.step.capability,
                c.actor_principal_id,
                c.input_revision,
                c.input_digest,
            ):
                raise InvalidMutation("Delivery publication has another original Task or executor")
            for output in (doc.raw, doc.output):
                selected.extend(
                    _target(
                        c.actor_principal_id,
                        action,
                        "artifact",
                        output.artifact_id,
                        c.scope,
                        status="active",
                    )
                    for action in ("artifact:read", "artifact:download")
                )
            # PublicationResultReader explicitly evaluates the verified Evidence state;
            # ArtifactService's original IAM read uses active. Preserve both real targets.
            publication_evidence.append(
                _target(
                    c.actor_principal_id,
                    "evidence:read",
                    "evidence",
                    value.evidence_id,
                    c.scope,
                    status="verified",
                )
            )
            checked_results.add(identity)
            return
        assert isinstance(doc, CapabilityResultDocument)
        capability = doc.capability
        if nested:
            nested_request = TaskAgentNestedToolRequest(parent=parent, tool=capability)
            operation, request_hash = (
                nested_tool_operation_id(nested_request),
                nested_tool_request_hash(nested_request),
            )
            if capability not in {d.reference for d in nodes[parent.step.capability].dependencies}:
                raise InvalidMutation("Delivery child result is outside its original parent")
        else:
            operation, request_hash = (
                capability_operation_id(parent),
                capability_request_hash(parent),
            )
            if capability != parent.step.capability or receipts[
                parent.step.step_key
            ] != TaskAgentReceipt(
                execution_id=identity,
                step_key=parent.step.step_key,
                capability=capability,
                output=doc.output,
                evidence_id=value.evidence_id,
                evidence_checksum=value.evidence_checksum,
                tool_operations=doc.tool_operations,
            ):
                raise InvalidMutation("Delivery root result differs from its original receipt")
        if capability not in resources or (
            doc.task_id,
            doc.actor_principal_id,
            doc.registration_id,
            doc.request_checksum,
            doc.native_attempt.request_checksum,
            doc.native_attempt.binding.run_generation,
            identity,
            value.evidence_id,
            value.evidence_checksum,
        ) != (
            c.owner_id,
            c.actor_principal_id,
            uuid5(operation, "registration"),
            request_hash,
            task_step_request_checksum(parent),
            c.run_generation,
            uuid5(doc.attempt_id, "result"),
            uuid5(identity, "evidence"),
            payload_checksum(doc.model_dump(mode="json")),
        ):
            raise InvalidMutation("Delivery result source or identity differs")
        artifact(doc.output, doc.collector_principal_id)
        resource = resources[capability]
        selected.append(
            _target(
                c.actor_principal_id,
                f"{capability.kind}:read",
                capability.kind,
                capability.object_id,
                capability.scope,
                resource.owner_principal_id,
                resource.status,
            )
        )
        selected.extend(
            _target(c.actor_principal_id, action, kind, target, c.scope, status="active")
            for action, kind, target in (
                ("artifact:read", "artifact", doc.output.artifact_id),
                ("artifact:download", "artifact", doc.output.artifact_id),
                ("evidence:read", "evidence", value.evidence_id),
            )
        )
        checked_results.add(identity)
        for child in doc.child_result_ids:
            result(child, parent, nested=True, active=active | {identity})

    for step in request.plan.steps:
        parent = TaskAgentStepRequest(
            decision=request.decision,
            step=step,
            dependencies=tuple(receipts[k] for k in sorted(step.depends_on)),
            approval=request.approval,
        )
        result(receipts[step.step_key].execution_id, parent)
    if set(results) != checked_results:
        raise InvalidMutation("Delivery has orphaned source results outside its original plan")
    secondary = [
        _target(
            c.actor_principal_id,
            "policy:read",
            "permission_policy",
            ref.object_id,
            AssetScopeContract(tenant_id=c.scope.tenant_id),
        )
        for ref in (*release.content.permission_policies, *definition.permission_policies)
    ]
    secondary.append(
        _target(
            c.actor_principal_id,
            "data_scope_policy:read",
            "data_scope_policy",
            envelope.data_scope_policy.object_id,
            envelope.data_scope_policy.scope,
            envelope.data_scope_policy_owner_principal_id,
            envelope.data_scope_policy_status,
        )
    )
    iam_only = [
        _target(
            c.actor_principal_id,
            "execution:operate",
            "task",
            c.owner_id,
            c.scope,
            envelope.task_owner_principal_id,
        )
    ]
    if c.purpose == "formal":
        iam_only.append(
            _target(
                envelope.requester_principal_id,
                "task:create",
                "task",
                c.owner_id,
                c.scope,
                envelope.task_owner_principal_id,
            )
        )
    collector = proof.collector_principal_id
    collector_final = [
        _target(
            collector,
            "execution:read",
            "workflow_execution",
            c.owner_id,
            c.scope,
            envelope.task_owner_principal_id,
        )
    ]
    collector_final.extend(
        _target(
            collector,
            action,
            "artifact",
            None if action == "artifact:create" else proof.output.artifact_id,
            c.scope,
            status=None if action == "artifact:create" else "active",
        )
        for action in (
            "artifact:create",
            "artifact:create_version",
            "artifact:read",
            "artifact:download",
            "artifact_evidence:link",
        )
    )
    collector_final.extend(
        _target(
            collector,
            action,
            "evidence",
            None if action == "evidence:create" else uuid5(proof.operation_id, "evidence"),
            c.scope,
            status="active",
        )
        for action in ("evidence:create", "evidence:read")
    )
    collector_iam = [collector_final[0], collector_final[3], collector_final[4]]
    return selected, secondary, iam_only, collector_final, collector_iam, publication_evidence


def original_task_delivery_authorization_violations(
    envelope: TaskDeliveryAuthorizationEnvelope,
    *,
    request: TaskAgentDeliveryRequest,
    delivery: TaskAgentDeliveryEvidence,
) -> tuple[ToolAuthorizationViolation, ...] | None:
    envelope = TaskDeliveryAuthorizationEnvelope.model_validate(envelope.model_dump())
    selected, secondary, iam_only, collector_final, collector_iam, publication_evidence = _required(
        envelope, request, delivery
    )
    iam, c = envelope.iam, request.decision.inputs.context
    snapshots = _snapshots(iam)
    collector = delivery.collector_principal_id
    if any(
        s.context.principal_id == collector
        and (
            s.context.actor_type.value != "service"
            or s.context.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        )
        for s in snapshots.values()
    ):
        raise InvalidMutation("Delivery collector is not its independent trusted service")
    definition = envelope.data_scope_policy.definition
    assert isinstance(definition, DataScopePolicyDefinition)
    replayed = _replay_original_tool_checks(
        iam,
        executor=c.actor_principal_id,
        requester=envelope.requester_principal_id,
        formal=c.purpose == "formal",
        scope=c.scope,
        required=(selected, secondary, iam_only),
        groups=(envelope.release.content.permission_policies, definition.permission_policies),
    )
    if iam.evaluator_checksum != authorization_evaluator_checksum():
        return None
    violations: set[ToolAuthorizationViolation] = set(replayed or ())
    coverage: dict[_Target, set[str]] = {}
    actual_iam = set()
    for check in iam.checks:
        if not check.allowed:
            continue
        actor = snapshots[check.snapshot_checksum].context.principal_id
        target = _check_target(check, actor)
        if check.origin == "final_action":
            coverage.setdefault(target, set()).add(check.snapshot_checksum)
        if check.origin == "iam":
            actual_iam.add(target)
    finals = [coverage.get(target, set()) for target in collector_final]
    if not set.intersection(*finals) or not set(collector_iam) <= actual_iam:
        violations.add("required_action_missing")
    groups = (envelope.release.content.permission_policies, definition.permission_policies)
    common = [coverage.get(target, set()) for target in (*selected, *secondary)]
    for target in publication_evidence:
        active_target = _target(
            target.actor, target.action, target.kind, target.identity, c.scope, status="active"
        )
        matches = [
            {
                index
                for index, check in enumerate(iam.checks)
                if check.allowed
                and check.origin == "selected_policy"
                and _check_target(check, snapshots[check.snapshot_checksum].context.principal_id)
                == target
                and _selected_matches(snapshots[check.snapshot_checksum], group)
            }
            for group in groups
        ]
        common.append(coverage.get(target, set()))
        if (
            active_target not in actual_iam
            or not matches[0]
            or not matches[1]
            or len(matches[0] | matches[1]) < 2
        ):
            violations.add("required_action_missing")
    if not set.intersection(*common):
        violations.add("required_action_missing")
    return tuple(sorted(violations))

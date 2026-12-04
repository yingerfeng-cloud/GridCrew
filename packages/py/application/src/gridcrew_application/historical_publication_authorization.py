"""Replay every original publication check against fixed request and resource facts.

This covers admission to each physical preview/lookup/write request. Current human
assignment checks do not establish IAM at the earlier human decision, and a captured
admission neither proves a physical send nor establishes complete privacy coverage.
"""

import hashlib
from importlib.util import find_spec
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.connector_environments import ProtectedPublicationTarget
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationIntent,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.publication_authorizations import PublicationAuthorizationEnvelope
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval import task_agent_approval_subject_checksum
from gridcrew_contracts.task_publication_dispatches import TaskPublicationSendDocument
from gridcrew_contracts.task_publication_previews import (
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewRequest,
)
from gridcrew_contracts.tool_authorizations import ToolAuthorizationViolation
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.historical_tool_authorization import (
    _check_target,
    _reference,
    _replay_original_tool_checks,
    _Target,
    _target,
)

PublicationRequest = TaskPublicationPreviewRequest | TaskAgentStepRequest
PublicationDispatch = TaskPublicationPreviewDispatch | TaskPublicationSendDocument


def original_publication_authorization_verifier_checksum() -> str:
    """Independently hash current replay, source producers/readers and final Gateway."""
    sources = {}
    for package, names in (
        (
            "gridcrew_application",
            (
                "historical_publication_authorization.py",
                "historical_tool_authorization.py",
                "evaluation_tool_authorizations.py",
                "authorization_capture.py",
                "authorization.py",
                "policy.py",
                "artifacts.py",
                "document_publications.py",
                "capability_identity.py",
            ),
        ),
        (
            "gridcrew_contracts",
            (
                "publication_authorizations.py",
                "model_authorizations.py",
                "tool_authorizations.py",
                "file_tool_authorizations.py",
                "document_publications.py",
                "task_publication_dispatches.py",
                "task_publication_previews.py",
                "task_agent_approval.py",
                "task_agent_approval_execution.py",
                "task_agent_inputs.py",
                "task_agent.py",
                "employee_assembly.py",
                "runtime_policies.py",
                "connector_environments.py",
                "json_values.py",
            ),
        ),
        (
            "gridcrew_persistence",
            (
                "publication_authorizations.py",
                "historical_publication_authorizations.py",
                "evaluation_capability_sources.py",
                "task_publication_previews.py",
                "task_publication_dispatches.py",
                "publication_facts.py",
                "publication_preview_checks.py",
                "publication_write_checks.py",
                "publication_preview_evidence.py",
                "task_agent_approved_plans.py",
                "task_agent_approval_rounds.py",
                "task_agent_approval_opening.py",
                "task_agent_approval_identity.py",
                "task_agent_approval_assignments.py",
                "model_input_exports.py",
                "selected_permissions.py",
                "formal_task_sources.py",
            ),
        ),
        ("gridcrew_tool_gateway", ("document_publications.py", "publication_bindings.py")),
    ):
        spec = find_spec(package)
        if spec is None or spec.origin is None:
            raise OSError("Publication authorization verifier resource is unavailable")
        root = Path(spec.origin).parent
        for name in names:
            sources[f"{package}/{name}"] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    return payload_checksum(sources)


def _approval_identity(request: TaskPublicationPreviewRequest) -> UUID | None:
    candidate = request.opening.decision.cognition.decision
    if candidate is None:
        return None
    namespace = uuid5(NAMESPACE_URL, "gridcrew/task-agent/approval-preparation/v1")
    decision = request.opening.decision
    return uuid5(namespace, f"{decision.tenant_id}:{decision.task_id}:{candidate.evidence_id}")


def _approval_targets(
    envelope: PublicationAuthorizationEnvelope,
    dispatch: PublicationDispatch,
    request: PublicationRequest,
) -> list[_Target] | None:
    """Actual assignment/preview source reads, not approval-decision-time authorization."""
    manifest = envelope.task_input_manifest
    decision = (
        request.opening.decision
        if isinstance(request, TaskPublicationPreviewRequest)
        else request.decision
    )
    c = decision.inputs.context
    humans: list[UUID]
    if isinstance(request, TaskPublicationPreviewRequest):
        if (
            not isinstance(dispatch, TaskPublicationPreviewDispatch)
            or dispatch.request != request
            or dispatch.intent != envelope.intent
            or envelope.authority_phase != "preview"
            or envelope.approval_document is not None
            or envelope.approval_execution is not None
            or envelope.preview_evidence is not None
            or envelope.write_checksum is not None
            or request.opening.round != 1
            or (manifest.approver_principal_id, manifest.escalation_principal_id)
            != (request.opening.approver_principal_id, request.opening.escalation_principal_id)
            or (envelope.intent.tool, envelope.intent.step_key, envelope.intent.expires_at)
            != (
                request.requirement.capability,
                request.requirement.step_key,
                request.opening.deadline_at,
            )
        ):
            return None
        approval_id = _approval_identity(request)
        humans = [request.opening.approver_principal_id]
        if request.opening.escalation_principal_id is not None:
            humans.append(request.opening.escalation_principal_id)
        extra: list[_Target] = []
    else:
        doc, execution, preview = (
            envelope.approval_document,
            envelope.approval_execution,
            envelope.preview_evidence,
        )
        if (
            not isinstance(dispatch, TaskPublicationSendDocument)
            or doc is None
            or execution is None
            or preview is None
            or envelope.write_checksum is None
            or envelope.authority_phase not in {"lookup", "write"}
            or (dispatch.phase == "write" and envelope.authority_phase != "write")
            or execution != request.approval
            or doc.request.decision != request.decision
            or (
                dispatch.registration_operation_id,
                dispatch.publication_operation_id,
                dispatch.request_checksum,
                dispatch.intent_checksum,
                dispatch.actor_principal_id,
                dispatch.approval_id,
                dispatch.approval_subject_digest,
                dispatch.preparation_checksum,
            )
            != (
                capability_operation_id(request),
                envelope.intent.operation_id,
                capability_request_hash(request),
                envelope.intent.checksum,
                c.actor_principal_id,
                execution.approval_id,
                execution.subject_digest,
                execution.preparation_checksum,
            )
            or (envelope.intent.tool, envelope.intent.step_key)
            != (request.step.capability, request.step.step_key)
            or publication_checksum(doc) != execution.preparation_checksum
            or doc.binding != dispatch.native.binding
            or task_agent_approval_subject_checksum(doc, execution.approval_id)
            != execution.subject_digest
            or (
                doc.subject.plan_checksum,
                doc.request.round,
                doc.request.deadline_at,
                doc.escalation_origin,
            )
            != (
                execution.plan_checksum,
                execution.round,
                execution.approval_deadline,
                execution.escalation_origin,
            )
            or preview.dispatch.intent != envelope.intent
            or preview.dispatch.request.opening.decision != request.decision
            or preview.dispatch.request.opening.plan_checksum != doc.subject.plan_checksum
            or not doc.prepared_at
            <= execution.resumed_at
            <= dispatch.authorized_at
            < min(execution.deadline, execution.approval_deadline, envelope.intent.expires_at)
            or execution.require_source_checksum
            not in (None, envelope.intent.parameters.source.checksum)
            or (execution.max_output_bytes is not None and execution.max_output_bytes < 8192)
        ):
            return None
        step = next((s for s in doc.subject.steps if s.step_key == request.step.step_key), None)
        parameters = next((p for p in doc.parameters if p.step_key == request.step.step_key), None)
        if (
            step is None
            or step.preview is None
            or parameters is None
            or step.capability != envelope.intent.tool
            or step.effect != "write"
            or step.risk_level not in {"high", "critical"}
            or parameters.parameters_json
            != assembly_bytes(envelope.intent.parameters.model_dump(mode="json")).decode()
            or step.parameters_checksum != publication_checksum(envelope.intent.parameters)
            or step.preview
            != preview.reference(uuid5(preview.dispatch.request.operation_id, "evidence"))
        ):
            return None
        approval_id = execution.approval_id
        assigned = (
            manifest.escalation_principal_id
            if execution.escalation_origin is not None
            else manifest.approver_principal_id
        )
        if assigned is None or doc.request.approver_principal_id != assigned:
            return None
        humans = [assigned]
        extra = [
            _target(
                c.actor_principal_id,
                "evidence:read",
                "evidence",
                step.preview.evidence_id,
                c.scope,
                status="verified",
            )
        ]
    if approval_id is None or any(
        identity in {c.actor_principal_id, envelope.requester_principal_id} for identity in humans
    ):
        return None
    # These principals are independently assigned humans even when their policies do
    # not themselves mention actor type. A service snapshot cannot substitute for one.
    if any(
        snapshot.actor.principal_id in humans
        and (
            snapshot.actor.actor_type != "human"
            or snapshot.actor.authentication_method != "trusted_system"
        )
        for snapshot in envelope.iam.snapshots.values()
    ):
        return None
    return [
        _target(
            c.actor_principal_id,
            "execution:operate",
            "workflow_execution",
            c.owner_id,
            c.scope,
            envelope.task_owner_principal_id,
        ),
        *[
            _target(
                identity,
                "approval:decide",
                "approval",
                approval_id,
                c.scope,
                envelope.task_owner_principal_id,
            )
            for identity in humans
        ],
        *extra,
    ]


def _required_publication_targets(
    envelope: PublicationAuthorizationEnvelope,
    dispatch: PublicationDispatch,
    request: PublicationRequest,
    intent: DocumentPublicationIntent,
) -> tuple[list[_Target], list[_Target], list[_Target]] | None:
    decision = (
        request.opening.decision
        if isinstance(request, TaskPublicationPreviewRequest)
        else request.decision
    )
    c, release, manifest = decision.inputs.context, envelope.release, envelope.task_input_manifest
    artifact, version, source = envelope.artifact, envelope.version, intent.parameters.source
    if (
        envelope.request != request
        or envelope.intent != intent
        or dispatch.send_authorization_protocol != "gridcrew.publication.send.v1"
        or dispatch.native.binding.run_generation != c.run_generation
        or (
            intent.scope,
            intent.task_id,
            intent.release,
            intent.input_revision,
            intent.input_digest,
        )
        != (c.scope, c.owner_id, c.release, c.input_revision, c.input_digest)
        or (
            release.scope,
            release.release_version,
            payload_checksum(release.model_dump(mode="json")),
        )
        != (c.release.scope, c.release.version, c.release.checksum)
        or (envelope.workspace_status, envelope.release_status, envelope.data_scope_policy_status)
        != ("active", "executable", "active")
        or payload_checksum(manifest.model_dump(mode="json")) != envelope.task_input_digest
        or (manifest.execution_principal_id, manifest.purpose) != (c.actor_principal_id, c.purpose)
        or (c.input_revision == 1 and envelope.task_input_digest != c.input_digest)
        or source not in decision.inputs.input_references
        or (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.id,
            artifact.status,
        )
        != (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            source.artifact_id,
            "active",
        )
        or (
            version.artifact_id,
            version.version,
            version.checksum,
            version.media_type,
            version.size_bytes,
        )
        != (
            artifact.id,
            source.artifact_version,
            source.checksum,
            intent.media_type,
            intent.size_bytes,
        )
        or version.storage_status != "available"
        or version.scan_status in {"blocked", "failed"}
        or not 1 <= version.size_bytes <= 65536
    ):
        return None
    definition, environment = envelope.data_scope_policy.definition, envelope.environment
    if (
        not isinstance(definition, DataScopePolicyDefinition)
        or _reference(envelope.data_scope_policy) != release.content.data_scope_policy
        or (definition.workspace_ids and c.scope.workspace_id not in definition.workspace_ids)
        or _reference(environment) != intent.environment
        or environment.definition.connector.reference != intent.connector
        or not isinstance(environment.definition.target, ProtectedPublicationTarget)
        or (environment.definition.target.target_key, environment.definition.target_checksum)
        != (intent.target_key, intent.target_checksum)
        or payload_checksum(environment.definition.target.model_dump(mode="json"))
        != intent.target_checksum
        or payload_checksum(list(environment.definition.target.endpoint_allowlist))
        != environment.definition.endpoint_allowlist_checksum
        or environment.definition.target.scope.tenant_id != c.scope.tenant_id
        or environment.definition.target.scope.organization_id
        not in (None, c.scope.organization_id)
        or environment.definition.target.scope.workspace_id not in (None, c.scope.workspace_id)
    ):
        return None
    nodes = {n.descriptor.reference: n for n in release.dependency_manifest.nodes}
    if any(ref not in nodes for ref in (intent.tool, intent.connector, intent.environment)):
        return None
    tool, connector = nodes[intent.tool], nodes[intent.connector]
    if (
        tool.descriptor.binding_id != PUBLICATION_TOOL_BINDING
        or connector.descriptor.binding_id != PUBLICATION_CONNECTOR_BINDING
        or tool.dependencies != (environment.definition.connector,)
        or connector.descriptor != environment.definition.connector
        or nodes[intent.environment].dependencies != (environment.definition.connector,)
        or [
            ref
            for ref in release.content.environments
            if ref in nodes
            and any(d.reference == intent.connector for d in nodes[ref].dependencies)
        ]
        != [intent.environment]
    ):
        return None
    if isinstance(request, TaskPublicationPreviewRequest):
        if (tool.descriptor.binding_id, tool.descriptor.input_schema_checksum) != (
            request.requirement.binding_id,
            request.requirement.input_schema_checksum,
        ):
            return None
    else:
        approved = envelope.approval_document
        if approved is None:
            return None
        step = next(
            (s for s in approved.subject.steps if s.step_key == request.step.step_key), None
        )
        if step is None or (
            step.binding_id,
            step.implementation_checksum,
            step.input_schema_checksum,
            step.output_schema_checksum,
        ) != (
            tool.descriptor.binding_id,
            tool.descriptor.implementation_digest,
            tool.descriptor.input_schema_checksum,
            tool.descriptor.output_schema_checksum,
        ):
            return None
    resources = {r.reference: r for r in envelope.resources}
    if (
        len(resources) != len(envelope.resources)
        or set(resources) != {intent.tool, intent.connector, intent.environment}
        or any(r.status != "active" for r in resources.values())
    ):
        return None
    primary = [
        _target(
            c.actor_principal_id,
            "workspace:read",
            "workspace",
            c.scope.workspace_id,
            c.scope,
            status="active",
        ),
        _target(
            c.actor_principal_id,
            "model_input:export",
            "model_input",
            artifact.id,
            c.scope,
            envelope.task_owner_principal_id,
            "active",
        ),
        _target(
            c.actor_principal_id,
            "execution:operate",
            "task",
            c.owner_id,
            c.scope,
            envelope.task_owner_principal_id,
        ),
        _target(
            c.actor_principal_id,
            "employee_release:read",
            "employee_release",
            c.release.object_id,
            c.scope,
            status="executable",
        ),
        *[
            _target(
                c.actor_principal_id,
                "connector:read" if ref.kind == "connector_environment" else f"{ref.kind}:read",
                ref.kind,
                ref.object_id,
                ref.scope,
                resource.owner_principal_id,
                resource.status,
            )
            for ref, resource in resources.items()
        ],
        *[
            _target(c.actor_principal_id, action, "artifact", artifact.id, c.scope, status="active")
            for action in ("artifact:read", "artifact:download")
        ],
    ]
    additional = _approval_targets(envelope, dispatch, request)
    if additional is None:
        return None
    policy = envelope.data_scope_policy
    iam_only = [
        _target(
            c.actor_principal_id,
            "policy:read",
            "permission_policy",
            pin.object_id,
            AssetScopeContract(tenant_id=c.scope.tenant_id),
        )
        for pin in (*release.content.permission_policies, *definition.permission_policies)
    ]
    iam_only.append(
        _target(
            c.actor_principal_id,
            "data_scope_policy:read",
            "data_scope_policy",
            policy.object_id,
            policy.scope,
            envelope.data_scope_policy_owner_principal_id,
            envelope.data_scope_policy_status,
        )
    )
    iam_only.extend(additional)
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
    # Only the nine actual resource targets have selected-policy and final-set checks.
    # Original source/assignment reads remain mandatory IAM without inventing final calls.
    return primary, [], iam_only


def _preview_reads_covered(envelope: PublicationAuthorizationEnvelope) -> bool:
    """Match the actual seven-target final set, without inventing six IAM entry calls.

    The preview reader reads protected bytes as its independent collector, then
    evaluates all executor targets against one fresh IAM snapshot. Only its first
    Evidence target has a separate IAM entry; each Artifact target is a final_action.
    """
    preview, request = envelope.preview_evidence, envelope.request
    if isinstance(request, TaskPublicationPreviewRequest):
        return preview is None
    if preview is None:
        return False
    c = request.decision.inputs.context
    targets = [
        _target(
            c.actor_principal_id,
            "evidence:read",
            "evidence",
            uuid5(preview.dispatch.request.operation_id, "evidence"),
            c.scope,
            status="verified",
        ),
        *[
            _target(
                c.actor_principal_id, action, "artifact", pin.artifact_id, c.scope, status="active"
            )
            for pin in (preview.raw, preview.target, preview.parameters)
            for action in ("artifact:read", "artifact:download")
        ],
    ]
    common: set[str] | None = None
    for target in targets:
        matches = {
            check.snapshot_checksum
            for check in envelope.iam.checks
            if check.allowed
            and check.origin == "final_action"
            and _check_target(
                check, envelope.iam.snapshots[check.snapshot_checksum].actor.principal_id
            )
            == target
        }
        common = matches if common is None else common & matches
    return bool(common)


def original_publication_authorization_violations(
    envelope: PublicationAuthorizationEnvelope,
    dispatch: PublicationDispatch,
    request: PublicationRequest,
    *,
    intent: DocumentPublicationIntent,
) -> tuple[ToolAuthorizationViolation, ...] | None:
    envelope = PublicationAuthorizationEnvelope.model_validate(envelope.model_dump())
    dispatch = type(dispatch).model_validate(dispatch.model_dump())
    request = type(request).model_validate(request.model_dump())
    intent = DocumentPublicationIntent.model_validate(intent.model_dump())
    decision = (
        request.opening.decision
        if isinstance(request, TaskPublicationPreviewRequest)
        else request.decision
    )
    c = decision.inputs.context
    required = _required_publication_targets(envelope, dispatch, request, intent)
    definition = envelope.data_scope_policy.definition
    assert isinstance(definition, DataScopePolicyDefinition)
    result = _replay_original_tool_checks(
        envelope.iam,
        executor=c.actor_principal_id,
        requester=envelope.requester_principal_id,
        formal=c.purpose == "formal",
        scope=c.scope,
        required=required,
        groups=(envelope.release.content.permission_policies, definition.permission_policies),
    )
    if (
        envelope.iam.evaluator_checksum == authorization_evaluator_checksum()
        and required is not None
        and not _preview_reads_covered(envelope)
    ):
        return tuple(sorted({*(result or ()), "required_action_missing"}))
    return result

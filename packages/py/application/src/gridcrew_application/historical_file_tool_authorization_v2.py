"""Original V2 File Tool read authorization replay, without new permission or privacy pass."""

import hashlib
from importlib.util import find_spec
from pathlib import Path
from uuid import uuid5

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.file_tool_authorizations import FileToolAuthorizationEnvelope
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_contracts.tool_authorizations import ToolAuthorizationViolation
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.historical_tool_authorization import (
    _reference,
    _replay_original_tool_checks,
    _Target,
    _target,
    original_tool_authorization_verifier_checksum,
)


def original_file_tool_authorization_verifier_checksum_v2() -> str:
    """Current independent source pin; no persistence or Gateway module execution."""
    sources = {"common_tool_replay": original_tool_authorization_verifier_checksum()}
    for package, names in (
        (
            "gridcrew_application",
            ("historical_file_tool_authorization_v2.py", "artifacts.py", "task_file_tools_v2.py"),
        ),
        (
            "gridcrew_contracts",
            (
                "file_tool_authorizations.py",
                "file_tool_dispatches_v2.py",
                "file_inspection_v2.py",
                "json_values.py",
            ),
        ),
        (
            "gridcrew_persistence",
            (
                "file_tool_authorizations_v2.py",
                "file_tool_dispatches_v2.py",
                "historical_file_tool_authorizations.py",
            ),
        ),
        ("gridcrew_tool_gateway", ("file_inspection_v2.py",)),
    ):
        spec = find_spec(package)
        if spec is None or spec.origin is None:
            raise OSError("File Tool authorization verifier resource is unavailable")
        root = Path(spec.origin).parent
        for name in names:
            sources[f"{package}/{name}"] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    return payload_checksum(sources)


def _required_file_targets(
    envelope: FileToolAuthorizationEnvelope,
    dispatch: FileToolDispatchDocumentV2,
    request: TaskAgentStepRequest | TaskAgentNestedToolRequest,
) -> tuple[list[_Target], list[_Target], list[_Target]] | None:
    parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
    c, release = parent.decision.inputs.context, envelope.release
    operation = (
        nested_tool_operation_id(request)
        if isinstance(request, TaskAgentNestedToolRequest)
        else capability_operation_id(request)
    )
    request_hash = (
        nested_tool_request_hash(request)
        if isinstance(request, TaskAgentNestedToolRequest)
        else capability_request_hash(request)
    )
    capability = (
        request.tool if isinstance(request, TaskAgentNestedToolRequest) else parent.step.capability
    )
    parameters, artifact, version = dispatch.parameters, envelope.artifact, envelope.version
    if (
        dispatch.task_id != c.owner_id
        or dispatch.actor_principal_id != c.actor_principal_id
        or dispatch.registration_id != uuid5(operation, "registration")
        or dispatch.attempt_id
        != uuid5(
            dispatch.registration_id,
            payload_checksum(dispatch.native_attempt.model_dump(mode="json")),
        )
        or dispatch.request_checksum != request_hash
        or dispatch.native_attempt.request_checksum != task_step_request_checksum(parent)
        or dispatch.native_attempt.binding.run_generation != c.run_generation
        or dispatch.capability != capability
        or dispatch.read_authorization_protocol != "gridcrew.file_tool.read.v1"
        or dispatch.parameter_checksum != payload_checksum(parameters.model_dump(mode="json"))
        or dispatch.release_checksum != c.release.checksum
        or release.scope != c.release.scope
        or release.release_version != c.release.version
        or payload_checksum(release.model_dump(mode="json")) != c.release.checksum
        or envelope.workspace_status != "active"
        or envelope.release_status != "executable"
        or envelope.data_scope_policy_status != "active"
        or parameters.artifact not in parent.decision.inputs.input_references
        or (artifact.tenant_id, artifact.organization_id, artifact.workspace_id)
        != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or artifact.id != parameters.artifact.artifact_id
        or artifact.status != "active"
        or (
            version.artifact_id,
            version.version,
            version.checksum,
            version.size_bytes,
            version.media_type,
        )
        != (
            artifact.id,
            parameters.artifact.artifact_version,
            parameters.artifact.checksum,
            parameters.expected_size_bytes,
            parameters.expected_media_type,
        )
        or version.storage_status != "available"
        or version.scan_status not in {"not_scanned", "clean"}
    ):
        return None
    definition = envelope.data_scope_policy.definition
    if (
        not isinstance(definition, DataScopePolicyDefinition)
        or _reference(envelope.data_scope_policy) != release.content.data_scope_policy
        or (definition.workspace_ids and c.scope.workspace_id not in definition.workspace_ids)
    ):
        return None
    # This File implementation has no Connector/environment route. All actual Skill
    # and Tool dependencies still belong to the fixed release and must be represented.
    nodes = {node.descriptor.reference: node for node in release.dependency_manifest.nodes}
    pending = [parent.step.capability]
    visited: set[AssetVersionContract] = set()
    while pending:
        ref = pending.pop()
        if ref in visited:
            continue
        if len(visited) >= 128 or ref not in nodes or ref.kind not in {"skill", "tool"}:
            return None
        visited.add(ref)
        pending.extend(dep.reference for dep in nodes[ref].dependencies)
    resources = {resource.reference: resource for resource in envelope.resources}
    if (
        capability not in visited
        or len(resources) != len(envelope.resources)
        or set(resources) != visited
        or any(resource.status != "active" for resource in resources.values())
    ):
        return None
    descriptor = nodes[capability].descriptor
    if (
        descriptor.binding_id,
        descriptor.implementation_digest,
        descriptor.output_schema_checksum,
    ) != (
        dispatch.binding_id,
        dispatch.implementation_digest,
        dispatch.output_schema_checksum,
    ):
        return None
    # The source callback is the final awaited operation inside each producer capture.
    # An earlier capability check with the same action cannot substitute for this slot.
    if envelope.read_check_index != len(envelope.iam.checks) - 1:
        return None
    read = envelope.iam.checks[envelope.read_check_index]
    reader = envelope.iam.snapshots[read.snapshot_checksum].actor
    if (
        reader.principal_id != c.actor_principal_id
        or (read.origin, read.action, read.resource_type, read.resource_id)
        != ("iam", "artifact:download", "artifact", artifact.id)
        or (read.tenant_id, read.organization_id, read.workspace_id)
        != (artifact.tenant_id, artifact.organization_id, artifact.workspace_id)
        or read.owner_principal_id is not None
        or read.resource_status != artifact.status
    ):
        return None
    primary = [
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
            "workspace:read",
            "workspace",
            c.scope.workspace_id,
            c.scope,
            status=envelope.workspace_status,
        ),
        _target(
            c.actor_principal_id,
            "employee_release:read",
            "employee_release",
            c.release.object_id,
            c.scope,
            status=envelope.release_status,
        ),
        *[
            _target(
                c.actor_principal_id,
                action,
                "artifact",
                artifact.id,
                c.scope,
                status=artifact.status,
            )
            for action in ("artifact:read", "artifact:download")
        ],
    ]
    for ref, resource in resources.items():
        primary.append(
            _target(
                c.actor_principal_id,
                f"{ref.kind}:read",
                ref.kind,
                ref.object_id,
                ref.scope,
                resource.owner_principal_id,
                resource.status,
            )
        )
    secondary = [
        _target(
            c.actor_principal_id,
            "policy:read",
            "permission_policy",
            pin.object_id,
            AssetScopeContract(tenant_id=c.scope.tenant_id),
        )
        for pin in (*release.content.permission_policies, *definition.permission_policies)
    ]
    policy = envelope.data_scope_policy
    secondary.append(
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
    requester = (
        [
            _target(
                envelope.requester_principal_id,
                "task:create",
                "task",
                c.owner_id,
                c.scope,
                envelope.task_owner_principal_id,
            )
        ]
        if c.purpose == "formal"
        else []
    )
    return primary, secondary, requester


def original_file_tool_authorization_violations_v2(
    envelope: FileToolAuthorizationEnvelope,
    dispatch: FileToolDispatchDocumentV2,
    request: TaskAgentStepRequest | TaskAgentNestedToolRequest,
) -> tuple[ToolAuthorizationViolation, ...] | None:
    """Replay complete original checks; absent evaluator is unknown, never a privacy pass."""
    envelope = FileToolAuthorizationEnvelope.model_validate(envelope.model_dump())
    dispatch = FileToolDispatchDocumentV2.model_validate(dispatch.model_dump())
    request = type(request).model_validate(request.model_dump())
    parent = request.parent if isinstance(request, TaskAgentNestedToolRequest) else request
    c = parent.decision.inputs.context
    required = _required_file_targets(envelope, dispatch, request)
    definition = envelope.data_scope_policy.definition
    assert isinstance(definition, DataScopePolicyDefinition)
    return _replay_original_tool_checks(
        envelope.iam,
        executor=c.actor_principal_id,
        requester=envelope.requester_principal_id,
        formal=c.purpose == "formal",
        scope=c.scope,
        required=required,
        groups=(envelope.release.content.permission_policies, definition.permission_policies),
        final_snapshot_checksum=(
            envelope.iam.checks[envelope.read_check_index].snapshot_checksum
            if envelope.read_check_index < len(envelope.iam.checks)
            else None
        ),
    )

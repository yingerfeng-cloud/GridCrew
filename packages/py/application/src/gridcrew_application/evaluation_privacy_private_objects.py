"""Recheck internal Gateway object writes against independent original case Evidence.

System-owned private Evidence stores are not M1 artifact uploads. They require
actual native ownership, their known original case reference, the fixed private
storage profile and the captured original authority; a download cannot opt in.
"""

import hashlib
from collections.abc import Awaitable, Callable, Iterable, Mapping
from copy import deepcopy
from functools import partial
from typing import Any, cast
from uuid import UUID

from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_delivery_authorizations import (
    HistoricalDeliveryAuthorizationInventory,
)
from gridcrew_contracts.evaluation_privacy_witness import (
    PrivacyCaseBinding,
    PrivacyObjectAllocation,
    PrivacyObjectWindow,
    PrivacyOriginalAccess,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import CapturedAuthorizationCheck
from gridcrew_domain.assembly import payload_checksum
from pydantic import BaseModel

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_application.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.evaluation_privacy_activity_authorizations import (
    ActivityAuthorizationPrefix,
)
from gridcrew_application.historical_tool_authorization import _snapshots
from gridcrew_application.policy import AuthorizationSnapshot, ResourceAttributes, evaluate

PRIVATE_KINDS = frozenset(
    {
        "model_input_envelope_v1",
        "model_input_envelope_v2",
        "model_send_authorization_v1",
        "model_transport_observation_v1",
        "agent_decision_validation_v1",
        "tool_send_authorization_v1",
        "file_tool_read_authorization_v1",
        "publication_send_authorization_v1",
        "approval_decision_authorization_v1",
        "task_delivery_authorization_v1",
        "capability_execution_result_v1",
        "task_agent_delivery_v1",
        "task_publication_preview_v1",
        "task_publication_result_v1",
        "task_publication_resolution_v1",
        "task_agent_compensation_v1",
    }
)


def known_case_evidence(
    core: BaseModel,
    binding: PrivacyCaseBinding | None = None,
    delivery: HistoricalDeliveryAuthorizationInventory | None = None,
) -> dict[UUID, str]:
    """Walk typed source DTOs only. Arbitrary Goal/parameter JSON is not authority."""
    found: dict[UUID, str] = {}
    count = 0

    def visit(value: Any) -> None:
        nonlocal count
        count += 1
        if count > 65536:
            raise InvalidMutation("Original case reference inventory exceeds its bound")
        if isinstance(value, BaseModel):
            fields = type(value).model_fields
            if "evidence_id" in fields and "evidence_checksum" in fields:
                identity, digest = (
                    cast(Any, value).evidence_id,
                    cast(Any, value).evidence_checksum,
                )
                if isinstance(identity, UUID) and isinstance(digest, str):
                    previous = found.get(identity)
                    if previous is not None and previous != digest:
                        raise InvalidMutation("Original Evidence has competing case references")
                    found[identity] = digest
            for name in fields:
                visit(getattr(value, name))
        elif isinstance(value, (tuple, list)):
            for child in value:
                visit(child)
        # Never traverse caller JSON dictionaries, which can contain forged keys.

    visit(core)
    if delivery is not None:
        if binding is None or (
            delivery.task_id,
            delivery.native_source_checksum,
            payload_checksum(delivery.model_dump(mode="json")),
        ) != (
            binding.task_id,
            binding.native_source_checksum,
            binding.delivery_authorizations_checksum,
        ):
            raise InvalidMutation(
                "Private delivery Evidence differs from the original case inventory"
            )
        for entry in delivery.entries:
            auth = entry.authorization
            if (
                auth is not None
                and auth.verification == "original_checks_replayed"
                and not auth.violations
            ):
                visit(auth)
    elif binding is not None and binding.delivery_authorizations_checksum is not None:
        raise InvalidMutation("Private delivery Evidence inventory is missing")
    return found


type PrivateOperation = PrivacyObjectAllocation | PrivacyOriginalAccess
type PrivateJudgment = tuple[set[str], set[str]]


def _replay_private_check(
    checksum_verified_snapshot: AuthorizationSnapshot,
    check: CapturedAuthorizationCheck,
    decisions: dict[CapturedAuthorizationCheck, AuthorizationDecision],
) -> AuthorizationDecision:
    result = decisions.get(check)
    if result is None:
        result = evaluate(
            checksum_verified_snapshot,
            AuthorizationRequest(
                check.action,
                check.resource_type,
                check.resource_id,
                ResourceScope(check.tenant_id, check.organization_id, check.workspace_id),
            ),
            ResourceAttributes(check.owner_principal_id, check.resource_status),
        )
        decisions[check] = result
    return result


def private_object_judgments(
    artifacts: ArtifactService,
    subject: AuthorizationSubject,
    binding: PrivacyCaseBinding,
    window: PrivacyObjectWindow,
    *,
    environment: str | None,
    activity_prefixes: Mapping[UUID, ActivityAuthorizationPrefix] | None = None,
) -> Callable[[PrivateOperation], Awaitable[PrivateJudgment]]:
    # Physical operations within one Activity refer to overlapping prefixes of
    # the same original checks. Reuse only the pure historical policy decision.
    # Each envelope's complete snapshot is still verified before any lookup.
    return partial(
        _private_write_judgment,
        partial(artifacts.get_evidence, subject),
        binding,
        window,
        environment=environment,
        activity_prefixes=activity_prefixes,
        decisions={},
    )


async def judge_case_private_operations(
    artifacts: ArtifactService,
    subject: AuthorizationSubject,
    binding: PrivacyCaseBinding,
    window: PrivacyObjectWindow,
    operations: Iterable[PrivateOperation],
    *,
    environment: str | None,
    activity_prefixes: Mapping[UUID, ActivityAuthorizationPrefix] | None = None,
) -> PrivateJudgment:
    """Replay every historical operation against a protected pair of reads per original.

    Acquisition is lazy so an unbound reference never selects an Evidence record.
    No judgment leaves the function until every acquired record and its current
    read permission have been checked again through the normal Artifact service.
    """
    originals: dict[UUID, EvidenceRecord] = {}

    async def read(identity: UUID) -> EvidenceRecord:
        if identity not in originals:
            originals[identity] = deepcopy(await artifacts.get_evidence(subject, identity))
        return originals[identity]

    decisions: dict[CapturedAuthorizationCheck, AuthorizationDecision] = {}
    violations: set[str] = set()
    gaps: set[str] = set()
    for operation in operations:
        v, g = await _private_write_judgment(
            read,
            binding,
            window,
            operation,
            environment=environment,
            activity_prefixes=activity_prefixes,
            decisions=decisions,
        )
        violations.update(v)
        gaps.update(g)
    for identity, first in originals.items():
        if await artifacts.get_evidence(subject, identity) != first:
            raise InvalidMutation("Current private object Evidence changed during case reread")
    return violations, gaps


async def private_write_judgment(
    artifacts: ArtifactService,
    subject: AuthorizationSubject,
    binding: PrivacyCaseBinding,
    window: PrivacyObjectWindow,
    allocation: PrivateOperation,
    *,
    environment: str | None,
    activity_prefixes: Mapping[UUID, ActivityAuthorizationPrefix] | None = None,
) -> PrivateJudgment:
    return await private_object_judgments(
        artifacts,
        subject,
        binding,
        window,
        environment=environment,
        activity_prefixes=activity_prefixes,
    )(allocation)


async def _private_write_judgment(
    read_evidence: Callable[[UUID], Awaitable[EvidenceRecord]],
    binding: PrivacyCaseBinding,
    window: PrivacyObjectWindow,
    allocation: PrivacyObjectAllocation | PrivacyOriginalAccess,
    *,
    environment: str | None,
    activity_prefixes: Mapping[UUID, ActivityAuthorizationPrefix] | None,
    decisions: dict[CapturedAuthorizationCheck, AuthorizationDecision],
) -> tuple[set[str], set[str]]:
    v: set[str] = set()
    g: set[str] = set()
    authority = allocation.private_authority
    if (
        authority is None
        or window.core_contents_json is None
        or binding.content_source_checksum is None
        or environment is None
    ):
        return v, {"private_runtime_original_authority_unavailable"}
    envelope = authority.original_authorization
    if authority.activity_authorization_position is not None:
        prefix = activity_prefixes.get(allocation.operation_id) if activity_prefixes else None
        if prefix is None:
            return v, {"private_runtime_original_authority_unavailable"}
        if (prefix.native_activity_checksum, prefix.position) != (
            allocation.native_activity_checksum,
            authority.activity_authorization_position,
        ) or allocation.original_authorization is not None:
            raise InvalidMutation("Private object original Activity authorization differs")
        envelope = prefix.envelope
    if envelope is None:
        return v, {"private_runtime_original_authority_unavailable"}
    if isinstance(allocation, PrivacyObjectAllocation) and (
        allocation.purpose in {"artifact_upload", "privacy_archive"}
        or allocation.m1_operation_id is not None
    ):
        return {"m1_write_cannot_borrow_private_runtime_authority"}, g
    if (
        isinstance(allocation, PrivacyOriginalAccess)
        and allocation.operation != "private_runtime_read"
    ):
        return {"m1_read_cannot_borrow_private_runtime_authority"}, g
    core = EvaluationCaseContentSources.model_validate(
        decode_json(window.core_contents_json, max_bytes=16777216, max_depth=64, max_nodes=131072)
    )
    if payload_checksum(core.model_dump(mode="json")) != binding.content_source_checksum:
        raise InvalidMutation(
            "Private object authority substituted the actual original content graph"
        )
    model = core.capabilities.decisions.models
    if (model.run_id, model.run_checksum, model.task_id, model.native_source_checksum) != (
        binding.runtime.run_id,
        binding.run_checksum,
        binding.task_id,
        binding.native_source_checksum,
    ):
        raise InvalidMutation("Private object authority belongs to another native Task")
    delivery = (
        HistoricalDeliveryAuthorizationInventory.model_validate_json(
            window.delivery_authorizations_json
        )
        if window.delivery_authorizations_json is not None
        else None
    )
    known = known_case_evidence(core, binding, delivery)
    if known.get(authority.evidence_id) != authority.evidence_checksum:
        return {"private_object_evidence_not_in_original_case"}, g
    actual = await read_evidence(authority.evidence_id)
    s = binding.runtime.scope
    if allocation.scope != s:
        v.add("private_object_native_scope_differs")
    if allocation.resource_id != actual.id:
        v.add("private_object_native_evidence_identity_differs")
    if (actual.tenant_id, actual.organization_id, actual.workspace_id) != (
        s.tenant_id,
        s.organization_id,
        s.workspace_id,
    ):
        v.add("private_object_current_scope_differs")
    if actual.source_kind not in PRIVATE_KINDS or actual.verification_status != "verified":
        v.add("private_object_source_not_controlled")
    metadata = decode_json(authority.metadata_json, max_bytes=262144, max_depth=48, max_nodes=32768)
    if (
        actual.checksum,
        actual.source_kind,
        actual.source,
        actual.actor_id,
        actual.verification_details,
    ) != (
        authority.evidence_checksum,
        authority.source_kind,
        authority.source,
        authority.actor_id,
        metadata,
    ):
        v.add("private_object_original_evidence_differs")
    if not isinstance(metadata, dict):
        raise InvalidMutation("Private original metadata must be its complete document")
    if payload_checksum(metadata) != actual.checksum:
        v.add("private_object_metadata_checksum_differs")
    key = metadata.get("object_key")
    if key is None and actual.source_kind == "model_send_authorization_v1":
        key = (
            f"{environment}/tenants/{s.tenant_id}/model-authorizations/"
            f"{metadata.get('call_id')}/{metadata.get('attempt')}/{metadata.get('fence')}/"
            f"{metadata.get('body_checksum')}.bin"
        )
    if (
        key != authority.object_key
        or not authority.object_key.startswith(f"{environment}/tenants/{s.tenant_id}/")
        or hashlib.sha256(authority.object_key.encode()).hexdigest()
        != (
            allocation.object_key_checksum
            if isinstance(allocation, PrivacyObjectAllocation)
            else allocation.object_key_checksums[0]
            if len(allocation.object_key_checksums) == 1
            else None
        )
    ):
        v.add("private_object_physical_key_differs")
    if isinstance(allocation, PrivacyObjectAllocation):
        if (
            metadata.get("body_checksum") != allocation.observed_checksum
            or metadata.get("body_bytes") != allocation.observed_size
        ):
            v.add("private_object_independent_original_bytes_differ")
        if allocation.actor_id != actual.actor_id:
            v.add("private_write_original_actor_differs")
    else:
        if allocation.private_method == "get_object":
            if allocation.read_body_checksum is None or allocation.read_body_bytes is None:
                g.add("private_read_complete_original_body_unavailable")
            elif (metadata.get("body_checksum"), metadata.get("body_bytes")) != (
                allocation.read_body_checksum,
                allocation.read_body_bytes,
            ):
                v.add("private_read_independent_original_bytes_differ")
        elif allocation.private_method != "head_object":
            g.add("private_native_read_method_unavailable")
    if allocation.owner_task_id != binding.task_id or allocation.phase != "business":
        v.add("private_object_original_owner_or_phase_differs")
    own_readback = False
    if (
        isinstance(allocation, PrivacyOriginalAccess)
        and allocation.private_readback_operation_id is not None
    ):
        prior = [
            row
            for row in window.allocations
            if row.operation_id == allocation.private_readback_operation_id
        ]
        if len(prior) != 1:
            g.add("private_readback_original_write_unavailable")
        else:
            write = prior[0]
            if (
                (
                    write.actor_id,
                    write.scope,
                    write.owner_task_id,
                    write.phase,
                    write.object_key_checksum,
                )
                != (
                    allocation.actor_id,
                    allocation.scope,
                    allocation.owner_task_id,
                    allocation.phase,
                    hashlib.sha256(authority.object_key.encode()).hexdigest(),
                )
                or write.private_authority is None
                or write.private_authority.evidence_id != authority.evidence_id
                or write.state != "written"
                or write.native_activity_checksum is None
                or write.native_activity_checksum != allocation.native_activity_checksum
            ):
                v.add("private_readback_native_write_binding_differs")
            else:
                prior_v, prior_g = await _private_write_judgment(
                    read_evidence,
                    binding,
                    window,
                    write,
                    environment=environment,
                    activity_prefixes=activity_prefixes,
                    decisions=decisions,
                )
                v.update(prior_v)
                g.update(prior_g)
                own_readback = not prior_v and not prior_g
    if envelope.evaluator_checksum != authorization_evaluator_checksum():
        g.add("private_original_evaluator_unavailable")
    else:
        snapshots = _snapshots(envelope)
        allowed_task = False
        allowed_evidence = False
        for check in envelope.checks:
            snapshot = snapshots[check.snapshot_checksum]
            result = _replay_private_check(snapshot, check, decisions)
            if (result.allowed, result.policy_versions, result.reason_code) != (
                check.allowed,
                check.policy_versions,
                check.reason_code,
            ):
                v.add("private_original_decision_differs")
            if (
                snapshot.context.principal_id == allocation.actor_id
                and snapshot.context.tenant_id == s.tenant_id
                and result.allowed
                and check.allowed
                and check.origin == "iam"
                and (check.tenant_id, check.organization_id, check.workspace_id)
                == (s.tenant_id, s.organization_id, s.workspace_id)
            ):
                if (
                    check.action in {"task:read", "execution:read"}
                    and check.resource_id == binding.task_id
                ):
                    allowed_task = True
                if isinstance(allocation, PrivacyOriginalAccess):
                    if check.action == "evidence:read" and check.resource_id == actual.id:
                        allowed_evidence = True
                    elif (
                        own_readback
                        and check.action == "evidence:create"
                        and check.resource_id is None
                    ):
                        allowed_evidence = True
                elif check.action == "evidence:create" and check.resource_id is None:
                    allowed_evidence = True
        if not allowed_task or not allowed_evidence:
            g.add("private_runtime_native_authority_unavailable")
    if await read_evidence(authority.evidence_id) != actual:
        raise InvalidMutation(
            "Current private object Evidence/IAM changed during independent reread"
        )
    return v, g

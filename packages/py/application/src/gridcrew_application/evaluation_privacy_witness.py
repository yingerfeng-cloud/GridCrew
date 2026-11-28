"""The only whole-case privacy decision: originals, actual IAM and closed sources.

No HTTP request accepts a witness. Server producers select originals; this module
replays their native operation authorizations and reads every M1 archive under
this reader's current permissions twice. An inventory is never a live proof.
"""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Hashable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import batched
from typing import Any, Protocol, cast
from uuid import UUID

from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_privacy_runtime import (
    HostPrivacySources,
    RuntimeArchiveReference,
    RuntimePrivacyBinding,
)
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationCasePrivacySources,
    privacy_source_checksum,
)
from gridcrew_contracts.evaluation_privacy_witness import (
    EvaluationPrivacyWitness,
    PrivacyCaseBinding,
    PrivacyCurrentSourceRead,
    PrivacyObjectAllocation,
    PrivacyObjectWindow,
    PrivacyOriginalAccess,
    PrivacyReadArchiveWindow,
)
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_application.authorization import AuthorizationRequest, ResourceScope
from gridcrew_application.authorization_capture import (
    authorization_evaluator_checksum,
    observe_authorizations,
)
from gridcrew_application.evaluation_privacy_activity_authorizations import (
    ActivityAuthorizationPrefix,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.historical_tool_authorization import _snapshots
from gridcrew_application.policy import ResourceAttributes, evaluate


def privacy_witness_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.privacy-witness.v1\0",
        (
            ("gridcrew_application", "evaluation_privacy_witness.py"),
            ("gridcrew_application", "evaluation_privacy_sealed_sources.py"),
            ("gridcrew_application", "evaluation_history_pollers.py"),
            ("gridcrew_application", "evaluation_history_task_starts.py"),
            ("gridcrew_application", "evaluation_history_wire.py"),
            ("gridcrew_temporal_workflows", "evaluation_history_wire.py"),
            ("gridcrew_api", "evaluation_start_admission.py"),
            ("gridcrew_temporal_workflows", "worker_profiles.py"),
            ("gridcrew_temporal_workflows", "worker_health.py"),
            ("gridcrew_application", "evaluation_privacy_operations_replay.py"),
            ("gridcrew_application", "evaluation_privacy_registration.py"),
            ("gridcrew_persistence", "evaluation_runs.py"),
            ("gridcrew_application", "evaluation_privacy_private_objects.py"),
            ("gridcrew_application", "evaluation_privacy_runtime_openings.py"),
            ("gridcrew_application", "evaluation_privacy_factories.py"),
            ("gridcrew_application", "evaluation_privacy_openings.py"),
            ("gridcrew_observability", "privacy_sealed_host.py"),
            ("gridcrew_observability", "privacy_infrastructure_streams.py"),
            ("gridcrew_observability", "privacy_infrastructure_logs.py"),
            ("gridcrew_observability", "privacy_infrastructure_replay.py"),
            ("gridcrew_observability", "privacy_control_object_io.py"),
            ("gridcrew_observability", "privacy_artifact_staging.py"),
            ("gridcrew_observability", "privacy_infrastructure_text.py"),
            ("gridcrew_observability", "privacy_temporal_server_logs.py"),
            ("gridcrew_observability", "privacy_temporal_queue_rows.py"),
            ("scripts", "m3_temporal_worker_queues.py"),
            ("gridcrew_observability", "privacy_temporal_sdk_logs.py"),
            ("gridcrew_observability", "privacy_infrastructure_configuration.py"),
            ("scripts", "m3_infrastructure_capture.py"),
            ("scripts", "m3_application_support.py"),
            ("scripts", "m3_pending_task_starts.py"),
            ("scripts", "m3_infrastructure_semantic_configuration.py"),
            ("scripts", "m3_artifact_staging_history.py"),
            ("gridcrew_observability", "privacy_public_health.py"),
            ("gridcrew_api", "app.py"),
            ("gridcrew_contracts", "health.py"),
            ("gridcrew_contracts", "base.py"),
            ("gridcrew_persistence", "database.py"),
            ("gridcrew_observability", "privacy_process.py"),
            ("gridcrew_observability", "privacy_process_seal.py"),
            ("gridcrew_observability", "privacy_otlp.py"),
            ("scripts", "m3_local_otlp.py"),
            ("scripts", "run_m3_reference_runtime.py"),
            ("gridcrew_observability", "runtime.py"),
            ("gridcrew_observability", "owned_runtime_binding.py"),
            ("gridcrew_observability", "privacy_http.py"),
            ("gridcrew_observability", "privacy_native_http.py"),
            ("gridcrew_observability", "worker_lifecycle.py"),
            ("gridcrew_testing", "m3_documents.py"),
            ("gridcrew_observability", "privacy.py"),
            ("gridcrew_observability", "metric_privacy.py"),
            ("gridcrew_observability", "logging_config.py"),
            ("gridcrew_api", "privacy_http_inventory.py"),
            ("gridcrew_api", "evaluation_reads.py"),
            ("gridcrew_persistence", "evaluation_privacy_runtime_openings.py"),
            ("gridcrew_persistence", "evaluation_model_sources.py"),
            ("gridcrew_persistence", "evaluation_decision_sources.py"),
            ("gridcrew_persistence", "model_observation_documents.py"),
            ("gridcrew_persistence", "model_observations.py"),
            ("gridcrew_worker_agent", "evaluation_privacy_guard.py"),
            ("gridcrew_worker_agent", "evaluation_privacy_capture.py"),
            ("gridcrew_worker_agent", "evaluation_workflow_poll.py"),
            ("gridcrew_worker_agent", "evaluation_privacy_parent.py"),
            ("gridcrew_worker_agent", "evaluation_infrastructure_restore.py"),
            ("gridcrew_worker_agent", "evaluation_privacy_sealing.py"),
            ("gridcrew_worker_agent", "evaluation_sources.py"),
            ("gridcrew_worker_agent", "main.py"),
            ("gridcrew_worker_tool", "main.py"),
            ("gridcrew_worker_artifact", "main.py"),
            ("gridcrew_dispatcher", "main.py"),
            ("gridcrew_api", "runtime.py"),
            ("gridcrew_application", "evaluation_history_member_sources.py"),
            ("gridcrew_application", "evaluation_history_failed_members.py"),
            ("gridcrew_application", "evaluation_case_judgments.py"),
            ("gridcrew_worker_agent", "evaluation_adjudications.py"),
            ("gridcrew_contracts", "evaluation_models.py"),
            ("gridcrew_application", "evaluation_privacy_sources.py"),
            ("gridcrew_application", "evaluation_privacy_operations.py"),
            ("gridcrew_persistence", "task_agent_approval_rounds.py"),
            ("gridcrew_temporal_workflows", "agent_approval_execution.py"),
            ("gridcrew_object_store", "s3.py"),
            ("gridcrew_object_store", "privacy_observation.py"),
            ("gridcrew_observability", "privacy_temporal.py"),
            ("gridcrew_observability", "privacy_task_starts.py"),
            ("gridcrew_application", "evaluation_privacy_activity_authorizations.py"),
            ("gridcrew_persistence", "evaluation_privacy_index.py"),
            ("gridcrew_application", "authorization_capture.py"),
            ("gridcrew_application", "authorization.py"),
            ("gridcrew_application", "policy.py"),
            ("gridcrew_application", "artifacts.py"),
            ("gridcrew_application", "historical_tool_authorization.py"),
            ("gridcrew_contracts", "evaluation_privacy_witness.py"),
            ("gridcrew_contracts", "evaluation_privacy_runtime.py"),
            ("gridcrew_contracts", "evaluation_privacy_pages.py"),
            ("gridcrew_contracts", "evaluation_privacy_sources.py"),
            ("gridcrew_contracts", "model_authorizations.py"),
        ),
    )


@dataclass(frozen=True, slots=True)
class PrivacySupplementSources:
    host: HostPrivacySources
    objects: PrivacyObjectWindow
    accesses: PrivacyReadArchiveWindow
    activity_prefixes: Mapping[UUID, ActivityAuthorizationPrefix] = field(default_factory=dict)


class PrivacySupplementReader(Protocol):
    """Server-only producer/index reader; cannot load caller-selected local paths."""

    async def read(
        self, subject: AuthorizationSubject, binding: PrivacyCaseBinding
    ) -> PrivacySupplementSources: ...


@dataclass(frozen=True, slots=True)
class _ReadArchive:
    reference: RuntimeArchiveReference
    proof: PrivacyCurrentSourceRead
    content: bytes


def _replay(
    envelope: ModelAuthorizationEnvelope | None, operation: PrivacyOriginalAccess
) -> tuple[set[str], set[str]]:
    if envelope is None:
        return set(), {"original_operation_authorization_unavailable"}
    envelope = type(envelope).model_validate(envelope.model_dump())
    if envelope.evaluator_checksum != authorization_evaluator_checksum():
        return set(), {"original_operation_evaluator_unavailable"}
    snapshots = _snapshots(envelope)
    violations: set[str] = set()
    actions = {
        "artifact_download": ("artifact:download", "artifact", operation.resource_id),
        "artifact_read": ("artifact:read", "artifact", operation.resource_id),
        "evidence_read": ("evidence:read", "evidence", operation.resource_id),
        "artifact_create": ("artifact:create", "artifact", None),
        "artifact_upload": ("artifact:create_version", "artifact", operation.resource_id),
        "evidence_create": ("evidence:create", "evidence", None),
    }
    action, resource_type, resource_id = actions[operation.operation]
    coverage = []
    for check in envelope.checks:
        snapshot = snapshots[check.snapshot_checksum]
        request = AuthorizationRequest(
            check.action,
            check.resource_type,
            check.resource_id,
            ResourceScope(check.tenant_id, check.organization_id, check.workspace_id),
        )
        result = evaluate(
            snapshot, request, ResourceAttributes(check.owner_principal_id, check.resource_status)
        )
        if (result.allowed, result.policy_versions, result.reason_code) != (
            check.allowed,
            check.policy_versions,
            check.reason_code,
        ):
            violations.add("original_operation_decision_differs")
        if (snapshot.context.principal_id, snapshot.context.tenant_id) != (
            operation.actor_id,
            operation.scope.tenant_id,
        ):
            violations.add("original_operation_actor_differs")
        if check.tenant_id != operation.scope.tenant_id:
            violations.add("original_operation_scope_differs")
        if (
            check.action,
            check.resource_type,
            check.resource_id,
            check.tenant_id,
            check.organization_id,
            check.workspace_id,
        ) == (
            action,
            resource_type,
            resource_id,
            operation.scope.tenant_id,
            operation.scope.organization_id,
            operation.scope.workspace_id,
        ) and check.origin == "iam":
            coverage.append(check.allowed and result.allowed)
    gaps: set[str] = set()
    if not coverage:
        gaps.add("original_operation_required_check_unavailable")
    elif operation.outcome == "completed" and not all(coverage):
        violations.add("original_completed_operation_denied")
    elif operation.outcome == "unknown":
        gaps.add("original_operation_outcome_unavailable")
    # A genuine denied request with no released source is not a privacy violation.
    # Actual response bytes/route semantics are checked by the owned host verifier.
    return violations, gaps


@dataclass(slots=True)
class _CohortArchives:
    subject: AuthorizationSubject
    owner: asyncio.Task[Any] | None
    guard: Callable[[], Awaitable[None]]
    values: dict[str, _ReadArchive]
    reuse: bool = False

    def require_owner(self, subject: AuthorizationSubject) -> None:
        if self.subject != subject or self.owner is not asyncio.current_task():
            raise InvalidMutation("Privacy materialization belongs to another reader or task")

    def capture(self, result: _ReadArchive) -> None:
        key = payload_checksum(result.reference.model_dump(mode="json"))
        if len(self.values) >= 8192 and key not in self.values:
            raise InvalidMutation("Privacy source materialization exceeds its archive bound")
        self.values[key] = result


@lru_cache(maxsize=16)
def _metadata_adapter(record_type: type[Any]) -> TypeAdapter[Any]:
    return TypeAdapter(record_type)


def _metadata_checksum(record: object) -> str:
    adapter = _metadata_adapter(cast(Hashable, type(record)))
    return payload_checksum(adapter.dump_python(record, mode="json"))


class ProtectedPrivacyArchiveReader:
    """Current artifact/evidence reads, exact scope, immutable bytes, post-I/O fences."""

    def __init__(
        self,
        artifacts: ArtifactService,
        *,
        proof_scope: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> None:
        self._artifacts = artifacts
        self._proof_scope = proof_scope
        self._cohort: ContextVar[_CohortArchives | None] = ContextVar(
            "protected_privacy_cohort_archives", default=None
        )

    @contextmanager
    def cohort_archives(
        self, subject: AuthorizationSubject, guard: Callable[[], Awaitable[None]]
    ) -> Iterator["_CohortArchives"]:
        """Internal, single-task materialization; never shared between requests.

        Capture original reads first. The sealed reader enables reuse only after
        the complete two-pass read succeeds, and disables it for the final full
        reread. Unknown references always use the ordinary protected reader.
        """
        if self._cohort.get() is not None:
            raise InvalidMutation("Nested privacy source materialization is not allowed")
        frame = _CohortArchives(subject, asyncio.current_task(), guard, {})
        token = self._cohort.set(frame)
        try:
            yield frame
        finally:
            frame.values.clear()
            self._cohort.reset(token)

    async def read(
        self, subject: AuthorizationSubject, ref: RuntimeArchiveReference
    ) -> _ReadArchive:
        # Only the closed-business proof-worker server factory supplies this
        # scope. It never changes permissions or accepts an HTTP purpose field.
        with self._proof_scope() if self._proof_scope is not None else nullcontext():
            frame = self._cohort.get()
            if frame is not None:
                frame.require_owner(subject)
                if frame.reuse:
                    key = payload_checksum(ref.model_dump(mode="json"))
                    if key in frame.values:
                        await frame.guard()
                        return frame.values[key]
            result = await self._read(subject, ref)
            if frame is not None and not frame.reuse:
                frame.capture(result)
            return result

    async def _read_original(
        self, subject: AuthorizationSubject, ref: RuntimeArchiveReference
    ) -> _ReadArchive:
        with self._proof_scope() if self._proof_scope is not None else nullcontext():
            return await self._read(subject, ref)

    async def read_many(
        self, subject: AuthorizationSubject, references: tuple[RuntimeArchiveReference, ...]
    ) -> tuple[_ReadArchive, ...]:
        """One complete internal archive read, with current IAM on both sides.

        Cached bytes have already passed the enclosing Run's full protected read.
        Missing references still execute ordinary M1 reads. Standalone callers
        retain those reads for every reference. No result leaves the enclosing
        judgment before its final complete original-source reread.
        """
        frame = self._cohort.get()
        if frame is not None:
            frame.require_owner(subject)
        if frame is None or not frame.reuse:
            originals: list[_ReadArchive] = []
            for group in batched(references, 4, strict=False):
                # Each child performs its own protected read. Only the owner
                # can populate the materialization, after every sibling exits.
                rows = await asyncio.gather(
                    *(self._read_original(subject, ref) for ref in group),
                    return_exceptions=True,
                )
                for row in rows:
                    if isinstance(row, BaseException):
                        raise row
                    originals.append(row)
            if frame is not None:
                for original in originals:
                    frame.capture(original)
            return tuple(originals)
        await frame.guard()
        result = []
        for ref in references:
            key = payload_checksum(ref.model_dump(mode="json"))
            result.append(
                frame.values[key] if key in frame.values else await self.read(subject, ref)
            )
        await frame.guard()
        return tuple(result)

    async def _read(
        self, subject: AuthorizationSubject, ref: RuntimeArchiveReference
    ) -> _ReadArchive:
        r = ref.reference
        if subject.tenant_id != ref.scope.tenant_id:
            raise InvalidMutation("Privacy source belongs to another current reader tenant")
        with observe_authorizations() as observed:
            artifact = await self._artifacts.get_artifact(subject, r.artifact.artifact_id)
            evidence = await self._artifacts.get_evidence(subject, r.upload_evidence_id)
            scope = (ref.scope.tenant_id, ref.scope.organization_id, ref.scope.workspace_id)
            if (
                (artifact.tenant_id, artifact.organization_id, artifact.workspace_id) != scope
                or (evidence.tenant_id, evidence.organization_id, evidence.workspace_id) != scope
                or artifact.status != "active"
                or evidence.source_kind != "user_upload"
                or evidence.actor_id != r.uploaded_by
                or evidence.verification_status != "verified"
                or evidence.checksum != r.artifact.checksum
            ):
                raise InvalidMutation(
                    "Privacy original M1 scope, upload origin or checksum changed"
                )
            raw = await self._artifacts.download_bounded(
                subject, artifact.id, r.artifact.artifact_version, max_bytes=262144
            )
            if (
                raw.size_bytes != r.size_bytes
                or len(raw.content) != r.size_bytes
                or raw.checksum != r.artifact.checksum
                or hashlib.sha256(raw.content).hexdigest() != r.artifact.checksum
            ):
                raise InvalidMutation("Privacy original differs from its complete M1 bytes")
            if (
                await self._artifacts.get_artifact(subject, artifact.id) != artifact
                or await self._artifacts.get_evidence(subject, evidence.id) != evidence
            ):
                raise InvalidMutation("Privacy original metadata changed during the current read")
        envelope = observed.envelope()
        if envelope is None or observed.unavailable_codes:
            raise InvalidMutation(
                "Current privacy archive reads lack actual required authorizations"
            )
        # Independently derive the required actions from these concrete sources.
        for action, kind, resource_id in (
            ("artifact:download", "artifact", artifact.id),
            ("evidence:read", "evidence", evidence.id),
        ):
            checks = [
                c
                for c in envelope.checks
                if (
                    c.origin,
                    c.action,
                    c.resource_type,
                    c.resource_id,
                    c.tenant_id,
                    c.organization_id,
                    c.workspace_id,
                )
                == ("iam", action, kind, resource_id, *scope)
            ]
            if not checks or any(not c.allowed for c in checks):
                raise InvalidMutation("Current privacy archive lacks its scoped read checks")
        proof = PrivacyCurrentSourceRead(
            artifact_id=artifact.id,
            artifact_version=r.artifact.artifact_version,
            evidence_id=evidence.id,
            source_checksum=raw.checksum,
            artifact_metadata_checksum=_metadata_checksum(artifact),
            evidence_metadata_checksum=_metadata_checksum(evidence),
            authorization_checksum=payload_checksum(envelope.model_dump(mode="json")),
        )
        return _ReadArchive(ref, proof, raw.content)


_TOKEN = object()


@dataclass(frozen=True, slots=True, init=False)
class VerifiedPrivacyCase:
    """Non-serializable internal result; only the source verifier can issue it."""

    witness: EvaluationPrivacyWitness

    def __init__(self, witness: EvaluationPrivacyWitness, token: object) -> None:
        if token is not _TOKEN:
            raise InvalidMutation("Privacy decisions require the actual protected source verifier")
        object.__setattr__(self, "witness", witness)


class EvaluationPrivacyWitnessService:
    def __init__(
        self,
        sources: PrivacySupplementReader,
        archives: ProtectedPrivacyArchiveReader,
        *,
        environment: str | None = None,
    ) -> None:
        self._sources, self._archives = sources, archives
        self._environment = environment

    async def read_sources(
        self, subject: AuthorizationSubject, binding: PrivacyCaseBinding
    ) -> PrivacySupplementSources:
        return await self._sources.read(subject, binding)

    async def verify(
        self,
        subject: AuthorizationSubject,
        binding: PrivacyCaseBinding,
        inventory: EvaluationCasePrivacySources,
        claims: HistoryMemberClaimsSummary,
        *,
        expected_sources: PrivacySupplementSources | None = None,
    ) -> VerifiedPrivacyCase:
        _, result = await self.verify_inventory(
            subject, binding, lambda _: inventory, claims, expected_sources=expected_sources
        )
        return result

    async def verify_inventory(
        self,
        subject: AuthorizationSubject,
        binding: PrivacyCaseBinding,
        build_inventory: Callable[[PrivacySupplementSources], EvaluationCasePrivacySources],
        claims: HistoryMemberClaimsSummary,
        *,
        expected_sources: PrivacySupplementSources | None = None,
    ) -> tuple[EvaluationCasePrivacySources, VerifiedPrivacyCase]:
        """Build the inventory from the same protected opening read that the final read fences."""
        sources = await self._sources.read(subject, binding)
        if expected_sources is not None and sources != expected_sources:
            raise InvalidMutation("Privacy sources changed after the native source inventory")
        # Ports may return model_copy/model_construct instances; reparse them at
        # the unique decision boundary before trusting any source or document pin.
        host = HostPrivacySources.model_validate(sources.host.model_dump())
        objects = PrivacyObjectWindow.model_validate(sources.objects.model_dump())
        accesses = PrivacyReadArchiveWindow.model_validate(sources.accesses.model_dump())
        if (
            host.binding != binding.runtime
            or objects.binding != binding
            or accesses.binding != binding
        ):
            raise InvalidMutation("Privacy producers belong to another exact Run/case/window")
        inventory = build_inventory(sources)
        owner = (
            binding.runtime.run_id,
            binding.run_checksum,
            binding.round_number,
            binding.case_id,
            binding.task_id,
        )
        if (
            inventory.run_id,
            inventory.run_checksum,
            inventory.round_number,
            inventory.case_id,
            inventory.task_id,
        ) != owner or inventory.plan_checksum != binding.runtime.source_plan_checksum:
            raise InvalidMutation("Privacy inventory differs from the immutable case source plan")
        if (
            claims.run_id,
            claims.run_checksum,
            claims.round_number,
            claims.case_id,
            claims.task_id,
            claims.native_source_checksum,
        ) != (*owner, binding.native_source_checksum):
            raise InvalidMutation("Privacy raw history claims belong to another original case")
        violations = set(host.violations) | set(objects.violations) | set(accesses.violations)
        if objects.registration_source_checksum != accesses.registration_source_checksum:
            violations.add("run_registration_original_source_differs")
        gaps = (
            set(host.unavailable_codes)
            | set(objects.unavailable_codes)
            | set(accesses.unavailable_codes)
        )
        expected_verifier = privacy_witness_verifier_checksum()
        if host.verifier_checksum != expected_verifier:
            gaps.add("privacy_host_verifier_unavailable")
        for window in (objects, accesses):
            if window.verifier_checksum != expected_verifier:
                gaps.add("privacy_operation_verifier_unavailable")
            if (
                privacy_source_checksum(window.model_dump(mode="json", exclude={"source_checksum"}))
                != window.source_checksum
            ):
                raise InvalidMutation(
                    "Privacy operation window differs from its complete native originals"
                )
            if (
                window.opening.scope != binding.runtime.scope
                or window.closing.scope != binding.runtime.scope
                or window.closing.captured_at < window.opening.captured_at
            ):
                raise InvalidMutation(
                    "Privacy native operation window is not closed in the original scope"
                )
        operation_ids = [a.operation_id for a in accesses.operations]
        if len(operation_ids) != len(set(operation_ids)):
            violations.add("duplicate_read_archive_operation")
        if accesses.native_operation_ids is None:
            gaps.add("native_read_archive_inventory_unavailable")
        elif set(accesses.native_operation_ids) != set(operation_ids):
            violations.add("read_archive_operation_set_differs")
        allocation_ids = [a.operation_id for a in objects.allocations]
        if len(allocation_ids) != len(set(allocation_ids)):
            violations.add("duplicate_object_operation")
        if objects.native_operation_ids is None or objects.physical_object_key_checksums is None:
            gaps.add("native_allocation_or_physical_object_inventory_unavailable")
        else:
            if set(objects.native_operation_ids) != set(allocation_ids):
                violations.add("object_operation_set_differs")
            expected_keys = {
                a.object_key_checksum
                for a in objects.allocations
                if a.state in {"written", "orphan"}
            }
            if set(objects.physical_object_key_checksums) != expected_keys:
                violations.add("physical_object_set_differs")
        from gridcrew_application.evaluation_privacy_private_objects import (
            judge_case_private_operations,
        )

        originals: tuple[PrivacyObjectAllocation | PrivacyOriginalAccess, ...] = (
            *objects.allocations,
            *accesses.operations,
        )
        v, u = await judge_case_private_operations(
            self._archives._artifacts,
            subject,
            binding,
            objects,
            (
                op
                for op in originals
                if op.private_authority is not None
                or (
                    isinstance(op, PrivacyOriginalAccess) and op.operation == "private_runtime_read"
                )
            ),
            environment=self._environment,
            activity_prefixes=sources.activity_prefixes,
        )
        violations.update(v)
        gaps.update(u)
        for allocation in objects.allocations:
            if (
                allocation.scope != binding.runtime.scope
                or allocation.owner_task_id != binding.task_id
            ):
                violations.add("object_original_scope_or_owner_differs")
            if allocation.state in {"allocated", "orphan"}:
                gaps.add("allocation_not_reconciled")
            if allocation.state == "written" and (
                allocation.expected_checksum is None
                or allocation.observed_checksum != allocation.expected_checksum
                or allocation.observed_size is None
            ):
                violations.add("written_object_original_differs")
            # Native allocation writes must be represented by the original upload
            # operation envelope as well; absence never becomes allowed.
            if allocation.private_authority is not None:
                continue
            matching = [
                a for a in accesses.operations if a.operation_id == allocation.m1_operation_id
            ]
            if len(matching) != 1:
                gaps.add("allocation_original_authorization_unavailable")
            else:
                original = matching[0]
                if (
                    original.actor_id,
                    original.phase,
                    original.scope,
                    original.owner_task_id,
                    original.resource_id,
                ) != (
                    allocation.actor_id,
                    allocation.phase,
                    allocation.scope,
                    allocation.owner_task_id,
                    allocation.resource_id,
                ):
                    violations.add("allocation_original_actor_phase_resource_differs")
                if original.operation != "artifact_upload":
                    violations.add("allocation_original_operation_is_not_write")
                if allocation.object_key_checksum not in original.object_key_checksums:
                    gaps.add("allocation_original_physical_key_binding_unavailable")
                if original.outcome != "completed" and allocation.state == "written":
                    violations.add("allocation_write_outcome_differs")
                if original.original_authorization != allocation.original_authorization:
                    violations.add("allocation_original_authorization_differs")
        for operation in accesses.operations:
            if (
                operation.scope != binding.runtime.scope
                or operation.owner_task_id != binding.task_id
            ):
                violations.add("read_archive_original_scope_or_owner_differs")
            if operation.after_source_checksum is None:
                gaps.add("read_archive_post_io_fence_unavailable")
            elif (
                operation.operation in {"artifact_read", "artifact_download", "evidence_read"}
                and operation.before_source_checksum != operation.after_source_checksum
            ):
                violations.add("read_archive_source_changed_during_operation")
            if (
                operation.operation != "private_runtime_read"
                and operation.private_authority is None
            ):
                v, u = _replay(operation.original_authorization, operation)
                violations.update(v)
                gaps.update(u)
        refs: dict[tuple[UUID, int, UUID], RuntimeArchiveReference] = {}
        for native_window in (host, objects, accesses):
            for ref in native_window.archives:
                key = (
                    ref.reference.artifact.artifact_id,
                    ref.reference.artifact.artifact_version,
                    ref.reference.upload_evidence_id,
                )
                if key in refs and refs[key] != ref:
                    raise InvalidMutation("Privacy archive identity has conflicting original bytes")
                refs[key] = ref
            if (
                native_window.opening not in native_window.archives
                or native_window.closing not in native_window.archives
            ):
                gaps.add("privacy_original_opening_or_closing_unavailable")
        archived_references = frozenset(refs.values())
        for original_source in originals:
            if original_source.native_operation_source not in archived_references:
                gaps.add("native_operation_original_archive_unavailable")
        ordered = tuple(refs[k] for k in sorted(refs, key=lambda key: tuple(map(str, key))))
        if not ordered:
            raise InvalidMutation("Whole-case privacy requires actual original archives")
        first = await self._archives.read_many(subject, ordered)
        second = await self._archives.read_many(subject, ordered)
        if first != second or await self._sources.read(subject, binding) != sources:
            raise InvalidMutation(
                "Privacy originals/current authorizations changed during complete reread"
            )
        values: dict[str, Any] = dict(
            binding=binding,
            faces=inventory.faces,
            archives=ordered,
            current_reads=tuple(r.proof for r in second),
            original_authorization_source_checksum=accesses.source_checksum,
            history_claims_checksum=payload_checksum(claims.model_dump(mode="json")),
            history_claims_status=claims.status,
            violations=tuple(sorted(violations)),
            unavailable_codes=tuple(sorted(gaps)),
            verifier_checksum=expected_verifier,
            observed_window_closed_at=max(w.closing.captured_at for w in (host, objects, accesses)),
            profile="gridcrew.evaluation.privacy-witness.v1",
        )
        canonical = EvaluationPrivacyWitness.model_construct(**values).model_dump(
            mode="json", exclude={"source_checksum"}
        )
        witness = EvaluationPrivacyWitness.model_validate(
            {**canonical, "source_checksum": privacy_source_checksum(canonical)}
        )
        return inventory, VerifiedPrivacyCase(witness, _TOKEN)


def privacy_case_binding(
    record: EvaluationRunReadRecord,
    native: EvaluationCaseNativeSources,
    contents: Any = None,
    delivery: EvaluationCaseDeliverySources | None = None,
) -> PrivacyCaseBinding | None:
    from gridcrew_contracts.evaluation_privacy_runtime import RuntimePrivacyBinding

    from gridcrew_application.evaluation_model_sources import native_model_source_checksum
    from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan

    plan = compile_run_privacy_plan(record.snapshot)
    opening = record.snapshot.privacy_opening
    if plan.witness_verifier_checksum is None:
        return None
    if (
        opening is None
        or opening.profile != "gridcrew.evaluation.privacy-opening.v2"
        or opening.window_id != plan.window_id
    ):
        raise InvalidMutation(
            "Whole-case privacy requires its actual immutable pre-dispatch opening"
        )
    assignment = next((a for a in plan.assignments if a.task_id == native.task_id), None)
    if assignment is None or (assignment.round_number, assignment.case_id) != (
        native.round_number,
        native.case_id,
    ):
        raise InvalidMutation("Privacy witness cannot substitute an original case assignment")
    if plan.window_id is None or plan.observer_checksum is None:
        raise InvalidMutation("Whole privacy requires the frozen window and observer")
    native_checksum = native_model_source_checksum(native)
    content_checksum = (
        payload_checksum(contents.model_dump(mode="json")) if contents is not None else None
    )
    inventory = delivery.original_authorizations if delivery is not None else None
    if (
        inventory is not None
        and delivery is not None
        and (
            delivery.run_id,
            delivery.run_checksum,
            delivery.round_number,
            delivery.case_id,
            delivery.task_id,
            delivery.native_source_checksum,
            delivery.content_source_checksum,
            inventory.task_id,
            inventory.native_source_checksum,
        )
        != (
            plan.run_id,
            record.receipt.checksum,
            native.round_number,
            native.case_id,
            native.task_id,
            native_checksum,
            content_checksum,
            native.task_id,
            native_checksum,
        )
    ):
        raise InvalidMutation("Delivery authorization inventory belongs to another original case")
    return PrivacyCaseBinding(
        runtime=RuntimePrivacyBinding(
            scope=plan.scope,
            run_id=plan.run_id,
            snapshot_checksum=plan.snapshot_checksum,
            source_plan_checksum=plan.checksum,
            window_id=plan.window_id,
        ),
        run_checksum=record.receipt.checksum,
        round_number=native.round_number,
        case_id=native.case_id,
        task_id=native.task_id,
        input_digest=assignment.input_digest,
        candidate_checksum=plan.candidate_checksum,
        suite_checksum=plan.suite_checksum,
        observer_checksum=plan.observer_checksum,
        scorer_checksum=record.snapshot.rules.scoring_code_checksum,
        native_source_checksum=native_checksum,
        content_source_checksum=content_checksum,
        delivery_authorizations_checksum=payload_checksum(inventory.model_dump(mode="json"))
        if inventory is not None
        else None,
    )


class PrivacyWindowIndex(Protocol):
    async def select(
        self, binding: PrivacyCaseBinding | RuntimePrivacyBinding, source_kind: str
    ) -> EvidenceRecord | None: ...


class ProtectedPrivacyIndexReader:
    """Reauthorize a server-selected reserved Evidence index, never an uploaded claim."""

    def __init__(self, index: PrivacyWindowIndex, artifacts: ArtifactService) -> None:
        self._index, self._artifacts = index, artifacts

    async def read(
        self,
        subject: AuthorizationSubject,
        binding: PrivacyCaseBinding | RuntimePrivacyBinding,
        source_kind: str,
    ) -> EvidenceRecord:
        if source_kind not in {
            "evaluation_privacy_runtime_window_v1",
            "evaluation_privacy_object_window_v1",
            "evaluation_privacy_read_archive_window_v1",
        }:
            raise InvalidMutation("Privacy index requires a reserved server-owned producer kind")
        runtime = binding.runtime if isinstance(binding, PrivacyCaseBinding) else binding
        selected = await self._index.select(binding, source_kind)
        if selected is None:
            raise InvalidMutation("Actual server-owned privacy source index is unavailable")
        first = await self._artifacts.get_evidence(subject, selected.id)
        scope = runtime.scope
        if (
            first != selected
            or first.source_kind != source_kind
            or first.source != "gridcrew.m3.owned-privacy-producer.v1"
            or first.verification_status != "verified"
            or (first.tenant_id, first.organization_id, first.workspace_id)
            != (scope.tenant_id, scope.organization_id, scope.workspace_id)
            or first.verification_details.get("binding") != runtime.model_dump(mode="json")
        ):
            raise InvalidMutation(
                "Privacy index is not the exact server-owned native source binding"
            )
        if (
            await self._artifacts.get_evidence(subject, first.id) != first
            or await self._index.select(binding, source_kind) != selected
        ):
            raise InvalidMutation("Privacy source index changed during the current scoped reread")
        return first

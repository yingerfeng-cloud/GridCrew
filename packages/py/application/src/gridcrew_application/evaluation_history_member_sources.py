"""Read each exact original History again inside current Task/approval read fences.

Only finite inventories and a claim digest leave this service. The complete
private protobuf/member graphs are scoped to this read and are never embedded
in the 180-case archive or used to authorize runtime identity/trace metadata.
"""

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_member_claims import (
    HistoryMemberClaimsObservation,
    HistoryMemberClaimsSummary,
    HistoryRuntimeMemberSources,
)
from gridcrew_contracts.evaluation_history_member_sources import EvaluationCaseHistoryMemberSources
from gridcrew_contracts.evaluation_history_members import (
    NativeHistoryMemberInventory,
    history_members_verifier_checksum,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_history_approval_members import approval_family_members
from gridcrew_application.evaluation_history_boundaries import history_boundary_violation
from gridcrew_application.evaluation_history_member_claims import (
    history_member_claims_verifier_checksum,
    observe_history_member_claims,
    reconcile_history_member_claims,
)
from gridcrew_application.evaluation_history_wire import EvaluationHistoryWire
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService

_RESOURCES = (
    ("gridcrew_application", "evaluation_history_member_sources.py"),
    ("gridcrew_application", "evaluation_history_approval_members.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_persistence", "task_agent_approval_documents.py"),
    ("gridcrew_contracts", "task_agent_approval_round.py"),
    ("gridcrew_application", "evaluation_history_member_claims.py"),
    ("gridcrew_application", "evaluation_native_sources.py"),
    ("gridcrew_application", "evaluation_history_boundaries.py"),
    ("gridcrew_contracts", "evaluation_history_member_sources.py"),
    ("gridcrew_contracts", "evaluation_history_members.py"),
    ("gridcrew_contracts", "evaluation_history_member_claims.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "evaluation_history_descendants.py"),
)


def history_member_sources_verifier_checksum() -> str:
    return _resource_checksum(b"gridcrew.evaluation.history-member-sources.v1\0", _RESOURCES)


def uses_failed_member_profile(record: Any) -> bool:
    from gridcrew_application.evaluation_observers import packaged_observer_code
    from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
    from gridcrew_application.evaluation_result_correction import RUN, correction_for
    from gridcrew_application.evaluation_rules import evaluation_rules

    rules = record.snapshot.rules
    if getattr(record.snapshot, "run_id", None) == RUN:
        current = evaluation_rules(packaged_observer_code(), usage_based=True)
        if correction_for(record, current) is not None:
            return True
    return (
        rules.privacy_witness_verifier_checksum is not None
        and rules.privacy_witness_verifier_checksum == privacy_witness_verifier_checksum()
        and rules.observer_code is not None
        and rules.observer_code == packaged_observer_code()
    )


def expected_member_claims_verifier(record: Any) -> str:
    from gridcrew_application.evaluation_history_failed_members import (
        failed_members_verifier_checksum,
    )

    return (
        failed_members_verifier_checksum()
        if uses_failed_member_profile(record)
        else history_member_claims_verifier_checksum()
    )


def _archived_member_profile(
    claims: HistoryMemberClaimsSummary, native: EvaluationCaseNativeSources
) -> bool:
    from gridcrew_application.evaluation_history_failed_members import (
        failed_members_verifier_checksum,
    )

    if (
        claims.run_id,
        claims.run_checksum,
        claims.round_number,
        claims.case_id,
        claims.task_id,
        claims.native_source_checksum,
        claims.status,
    ) != (
        native.run_id,
        native.run_checksum,
        native.round_number,
        native.case_id,
        native.task_id,
        native_model_source_checksum(native),
        "covered",
    ):
        raise InvalidMutation("Archived history claims require their exact covered original case")
    if claims.verifier_checksum == failed_members_verifier_checksum():
        return True
    if claims.verifier_checksum != history_member_claims_verifier_checksum():
        raise InvalidMutation("Archived history claims need their exact installed verifier")
    return False


class EvaluationRawHistoryMemberReader(Protocol):
    async def read_members(
        self,
        target: EvaluationNativeTarget,
        *,
        expected_history_checksum: str,
        workflow_type: str = "DigitalEmployeeTaskWorkflow",
    ) -> NativeHistoryMemberInventory: ...


class EvaluationHistoryRuntimeSources(Protocol):
    async def history_runtime_sources(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> tuple[HistoryRuntimeMemberSources, ...]: ...


@dataclass(frozen=True)
class _Owner:
    target: EvaluationNativeTarget
    checksum: str
    workflow_type: str
    history_bytes: int
    event_count: int


def _owners(native: EvaluationCaseNativeSources) -> tuple[tuple[_Owner, ...], bool]:
    owners: list[_Owner] = []
    incomplete = False
    known: set[tuple[str, str, str]] = set()
    for root in native.runs:
        owners.append(
            _Owner(
                root.target,
                root.history_checksum,
                "DigitalEmployeeTaskWorkflow",
                root.history_bytes,
                root.event_count,
            )
        )
    for root in native.runs:
        if root.descendant_histories is None:
            continue
        descendants = root.descendant_histories
        if (
            sum(child.previous_run_id is None for child in descendants.runs)
            != descendants.expected_child_count
        ):
            incomplete = True
        if descendants.unverified_codes:
            incomplete = True
        for child in descendants.runs:
            observation = child.observation
            if observation.history_checksum is None or observation.history_bytes is None:
                incomplete = True
                continue
            target = root.target.model_copy(
                update={
                    "namespace": child.namespace,
                    "workflow_id": child.workflow_id,
                    "run_id": child.run_id,
                }
            )
            owners.append(
                _Owner(
                    target,
                    observation.history_checksum,
                    "HumanApprovalWorkflow",
                    observation.history_bytes,
                    observation.event_count,
                )
            )
    for owner in owners:
        key = owner.target.namespace, owner.target.workflow_id, owner.target.run_id
        if key in known:
            raise EvaluationNativeUnavailable("evaluation.native.member_owner_ambiguous")
        known.add(key)
    if (
        sum(owner.history_bytes for owner in owners) > 8388608
        or sum(owner.event_count for owner in owners) > 8192
    ):
        raise EvaluationNativeUnavailable("evaluation.native.case_history_bound")
    return tuple(owners), incomplete


class EvaluationHistoryMemberSourceService:
    def __init__(
        self,
        native_service: EvaluationCaseNativeSourceService,
        raw_reader: EvaluationRawHistoryMemberReader,
        *,
        wire: EvaluationHistoryWire,
        runtime_sources: EvaluationHistoryRuntimeSources | None = None,
        run_queries: EvaluationRunQueryService | None = None,
    ) -> None:
        self._native, self._raw = native_service, raw_reader
        self._wire = wire
        self._runtime_sources = runtime_sources
        self._run_queries = run_queries

    async def read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        preparations: EvaluationCasePreparationSources,
        *,
        delivery: EvaluationCaseDeliverySources | None = None,
        capabilities: EvaluationCaseCapabilitySources | None = None,
        archived_claims: HistoryMemberClaimsSummary | None = None,
    ) -> EvaluationCaseHistoryMemberSources:
        overall = asyncio.timeout(120)
        try:
            async with overall:
                return await self._read(
                    subject,
                    native,
                    preparations,
                    delivery=delivery,
                    capabilities=capabilities,
                    archived_claims=archived_claims,
                )
        except TimeoutError:
            if not overall.expired():
                raise
            raise EvaluationNativeUnavailable(
                "evaluation.native.member_collection_timeout"
            ) from None

    async def _read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        preparations: EvaluationCasePreparationSources,
        *,
        delivery: EvaluationCaseDeliverySources | None,
        capabilities: EvaluationCaseCapabilitySources | None,
        archived_claims: HistoryMemberClaimsSummary | None,
    ) -> EvaluationCaseHistoryMemberSources:
        native = EvaluationCaseNativeSources.model_validate(native.model_dump())
        original_sha = native_model_source_checksum(native)
        implementation = history_member_sources_verifier_checksum()

        async def fence() -> None:
            current = await self._native.read_case(
                subject, native.run_id, native.round_number, native.case_id
            )
            if native_model_source_checksum(current) != original_sha:
                raise EvaluationNativeUnavailable("evaluation.native.member_original_changed")

        await fence()
        history_boundary_violation(native)
        owners, incomplete_children = _owners(native)
        inventories: list[NativeHistoryMemberInventory] = []
        for owner in owners:
            observed = await self._raw.read_members(
                owner.target,
                expected_history_checksum=owner.checksum,
                workflow_type=owner.workflow_type,
            )
            try:
                inventory = NativeHistoryMemberInventory.model_validate(observed.model_dump())
            except (ValueError, TypeError):
                raise EvaluationNativeUnavailable(
                    "evaluation.native.member_source_invalid"
                ) from None
            actual = inventory.owner
            if (
                actual.tenant_id,
                actual.task_id,
                actual.namespace,
                actual.workflow_id,
                actual.run_id,
                actual.target_checksum,
                inventory.expected_history_checksum,
                inventory.history_checksum,
                inventory.event_count,
                inventory.history_bytes,
            ) != (
                owner.target.tenant_id,
                owner.target.task_id,
                owner.target.namespace,
                owner.target.workflow_id,
                owner.target.run_id,
                payload_checksum(owner.target.model_dump(mode="json")),
                owner.checksum,
                owner.checksum,
                owner.event_count,
                owner.history_bytes,
            ) or inventory.verifier_checksum != history_members_verifier_checksum():
                raise EvaluationNativeUnavailable("evaluation.native.member_source_changed")
            inventories.append(inventory)
        root_ids = {run.target.run_id for run in native.runs}
        root_inventories = tuple(item for item in inventories if item.owner.run_id in root_ids)
        original_run = (
            await self._run_queries._read(subject, native.run_id)
            if self._run_queries is not None
            else None
        )
        if original_run is not None and original_run.receipt.checksum != native.run_checksum:
            raise InvalidMutation("History member source replaced its original Run rules")
        if archived_claims is not None and original_run is None:
            raise InvalidMutation("Archived history claims require their authorized original Run")
        runtime_sources = (
            await self._runtime_sources.history_runtime_sources(subject, native)
            if self._runtime_sources is not None
            else ()
        )
        failed_profile = (
            _archived_member_profile(archived_claims, native)
            if archived_claims is not None
            else original_run is not None and uses_failed_member_profile(original_run)
        )
        if failed_profile:
            from gridcrew_application.evaluation_history_failed_members import (
                PROFILE,
                failed_members_verifier_checksum,
                observe_history_failed_member_claims,
            )

            report = observe_history_failed_member_claims(
                native,
                preparations,
                root_inventories,
                wire=self._wire,
                source_profile=PROFILE,
                expected_verifier_checksum=failed_members_verifier_checksum(),
                delivery=delivery,
                capabilities=capabilities,
                runtime_sources=runtime_sources,
            )
        else:
            report = observe_history_member_claims(
                native,
                preparations,
                root_inventories,
                wire=self._wire,
                delivery=delivery,
                capabilities=capabilities,
                runtime_sources=runtime_sources,
            )
        if (
            self._run_queries is not None
            and await self._run_queries._read(subject, native.run_id) != original_run
        ):
            raise InvalidMutation("Original frozen history member rules changed during collection")
        by_owner = {
            (i.owner.namespace, i.owner.workflow_id, i.owner.run_id): i for i in inventories
        }
        frames = {frame.child_workflow_id: frame for frame in preparations.approval_frames}
        runtime_by_owner = {(r.namespace, r.workflow_id, r.run_id): r for r in runtime_sources}
        children = []
        parents = {r.run_id: r for r in report.runs}
        for root in native.runs:
            if root.descendant_histories is None:
                continue
            parent_owner = root.target.namespace, root.target.workflow_id, root.target.run_id
            for child in root.descendant_histories.runs:
                child_owner = child.namespace, child.workflow_id, child.run_id
                item = by_owner.get(child_owner)
                if item is None:
                    continue
                if child.previous_run_id is not None or child.parent_run_id != root.target.run_id:
                    children.append(reconcile_history_member_claims(item, ()))
                    continue
                parents[root.target.run_id], child_report = approval_family_members(
                    root,
                    child,
                    by_owner[parent_owner],
                    item,
                    frames.get(child.workflow_id),
                    runtime_by_owner.get(child_owner),
                    runtime_by_owner.get(parent_owner),
                    parents[root.target.run_id],
                    wire=self._wire,
                )
                children.append(child_report)
        if children or incomplete_children:
            family = (*parents.values(), *children)
            report = HistoryMemberClaimsObservation.model_validate(
                report.model_dump()
                | {
                    "runs": family,
                    "status": "failed"
                    if any(item.status == "failed" for item in family)
                    else "not_recheckable"
                    if incomplete_children
                    or report.unverified_codes
                    or not family
                    or any(item.status != "covered" for item in family)
                    else "covered",
                    "unverified_codes": tuple(
                        sorted({*report.unverified_codes, "native_run_member_inventory_differs"})
                    )
                    if incomplete_children
                    else report.unverified_codes,
                }
            )
        await fence()
        if implementation != history_member_sources_verifier_checksum():
            raise InvalidMutation("History member source implementation changed during collection")
        return EvaluationCaseHistoryMemberSources(
            run_id=native.run_id,
            run_checksum=native.run_checksum,
            round_number=native.round_number,
            case_id=native.case_id,
            task_id=native.task_id,
            native_source_checksum=original_sha,
            verifier_checksum=implementation,
            inventories=tuple(item.summary() for item in inventories),
            claims=report.summary(),
        )

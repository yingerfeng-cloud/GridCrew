"""Offline ADR-016 vectors. These do not supply business evidence or a release score."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalNativePart
from gridcrew_contracts.evaluation_privacy_references import EvaluationCasePrivacyReference
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimeWindowManifest,
)
from gridcrew_contracts.evaluation_privacy_sources import SOURCE_FACES
from gridcrew_contracts.evaluation_privacy_witness import PrivacyCaseBinding
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter
from pydantic_core import to_jsonable_python

from scripts.m3_evaluation_segments import (
    ArchivedSources,
    RecoveryPlan,
    SegmentOpening,
    open_segment,
    recover,
    seal_segment,
)
from tests.fixtures.m3_evaluation_comparisons import make_receipt, source_pair
from tests.fixtures.m3_observer_opening_metadata import with_registered_opening
from tests.test_m3_privacy_result_references import case_values

type SegmentVector = tuple[SegmentOpening, ArchivedSources, EvaluationRunReadRecord]


@pytest.fixture(scope="module")
def segment() -> SegmentVector:
    case = "file_verify-S02"
    source, _, _ = source_pair(rules=pinned_evaluation_rules(usage_based=True))
    record = with_registered_opening(source.run)
    snapshot = record.snapshot
    rules = snapshot.rules
    assert rules.observer_code and rules.privacy_witness_verifier_checksum
    collector, producer = uuid4(), uuid4()
    stamp = record.receipt.created_at + timedelta(seconds=1)

    def reference(raw: bytes, offset: int) -> RuntimeArchiveReference:
        return RuntimeArchiveReference.model_validate(
            dict(
                scope=snapshot.scope,
                captured_at=stamp + timedelta(seconds=offset),
                producer_instance_id=producer,
                reference=dict(
                    artifact=dict(
                        artifact_id=uuid4(), artifact_version=1, checksum=sha256(raw).hexdigest()
                    ),
                    size_bytes=len(raw),
                    upload_evidence_id=uuid4(),
                    uploaded_by=collector,
                ),
            )
        )

    start, end = (
        reference(b"controlled local opening", 0),
        reference(b"controlled local closing", 2),
    )
    plan = compile_run_privacy_plan(snapshot)
    assert plan.window_id
    opening = open_segment(record, 1, [case], start)
    (assigned,) = opening.assignments
    runtime = dict(
        scope=snapshot.scope,
        run_id=snapshot.run_id,
        snapshot_checksum=plan.snapshot_checksum,
        source_plan_checksum=plan.checksum,
        window_id=plan.window_id,
    )
    # Use the project wire checksum over the complete immutable manifest.
    fields = dict(
        binding=runtime,
        producer_instances=[producer],
        # Physical page timestamps are assigned when the producer encodes the closed window.
        opening=reference(b"first physical archive page", 2),
        closing=end,
        indexes=[reference(b"controlled local page", 1)],
        business_sequence=2,
        business_checksum="a" * 64,
    )
    wire = to_jsonable_python(
        {"profile": "gridcrew.evaluation.runtime-window-manifest.v1", **fields}
    )
    manifest = RuntimeWindowManifest.model_validate(
        {**wire, "source_checksum": payload_checksum(wire)}
    )
    binding = PrivacyCaseBinding.model_validate(
        dict(
            runtime=runtime,
            run_checksum=opening.run_checksum,
            round_number=1,
            case_id=case,
            task_id=assigned.task_id,
            input_digest=assigned.input_digest,
            candidate_checksum=snapshot.candidate.checksum,
            suite_checksum=snapshot.suite_checksum,
            observer_checksum=rules.observer_code.checksum,
            scorer_checksum=rules.scoring_code_checksum,
            native_source_checksum="8" * 64,
        )
    )
    privacy = EvaluationCasePrivacyReference.model_validate(
        dict(
            binding=binding,
            inventory_checksum="1" * 64,
            witness_checksum="2" * 64,
            archives_checksum="3" * 64,
            archive_count=2,
            current_reads_checksum="4" * 64,
            current_read_count=2,
            faces=[
                dict(
                    face=f,
                    inventory_checksum="5" * 64,
                    expected_count=1,
                    observed_count=1,
                    missing_count=0,
                    unexpected_count=0,
                    differing_count=0,
                    unavailable_codes=[],
                    zero_basis_checksums=[],
                    status="inventory_observed",
                )
                for f in SOURCE_FACES
            ],
            original_authorization_source_checksum="6" * 64,
            history_claims_checksum="7" * 64,
            history_claims_status="covered",
            violations=[],
            unavailable_codes=[],
            verifier_checksum=rules.privacy_witness_verifier_checksum,
            observed_window_closed_at=end.captured_at,
        )
    )
    values = case_values(binding)
    values.update(
        position_key=snapshot.position_key,
        normal_routing_case=False,
        routing_correct=True,
        timing=dict(
            native_source_checksum=binding.native_source_checksum,
            verification="complete",
            wall_ns=500_000_000,
            known_human_wait_ns=0,
            automatic_ns=500_000_000,
            cognition_ns=[200_000_000],
            unresolved_run_ids=[],
        ),
        privacy_reference=privacy,
        assertions=[v.model_copy(update={"status": "passed"}) for v in values["assertions"]],
        verifier_checksum=case_judgment_verifier_checksum(usage_based=True),
        status="passed",
    )
    result = EvaluationCaseJudgment.model_validate(values)
    run = str(uuid4())
    native = EvaluationJournalNativePart.model_validate(
        dict(
            run_id=snapshot.run_id,
            run_checksum=opening.run_checksum,
            round_number=1,
            cases=[
                dict(
                    round_number=1,
                    case_id=case,
                    task_id=assigned.task_id,
                    namespace="segment-offline",
                    workflow_id=task_workflow_id(snapshot.scope.tenant_id, assigned.task_id),
                    run_ids=[run],
                    final_run_id=run,
                    status="failed",
                    closed_at=stamp + timedelta(seconds=1),
                    native_source_checksum=binding.native_source_checksum,
                    unsettled_native_activities=0,
                )
            ],
        )
    )
    target = snapshot.model_copy(update={"run_id": uuid4(), "privacy_opening": None})
    return (
        opening,
        ArchivedSources(record, manifest, native, (result,)),
        EvaluationRunReadRecord(target, make_receipt(target)),
    )


def test_restore_checked_segment_twice_keeps_same_missing_task_ids(
    segment: SegmentVector, tmp_path: Path
) -> None:
    opening, src, target = segment
    raw = seal_segment(opening, src).model_dump_json().encode()
    digest = sha256(raw).hexdigest()
    path = tmp_path / "segment.json"
    path.write_bytes(raw)
    codec = TypeAdapter(ArchivedSources)
    originals = tmp_path / "independent-source-read.json"
    originals.write_bytes(codec.dump_json(src))
    source_receipt = sha256(originals.read_bytes()).hexdigest()

    def read_again(_: SegmentOpening) -> ArchivedSources:
        data = originals.read_bytes()
        if sha256(data).hexdigest() != source_receipt:
            raise ValueError("Independent source bytes changed")
        return codec.validate_json(data)

    def restore() -> RecoveryPlan:
        return recover(target, {digest: path.read_bytes()}, read_again, held=frozenset())

    first = restore()
    assert (
        restore() == first
        and len(first.reused) == 1
        and len(first.missing) == 179
        and not first.held
    )
    assert first.reused[0].task_id != opening.assignments[0].task_id
    (origin,) = first.sources
    assert origin.target == first.reused[0] and origin.checkpoint_checksum == digest
    assert origin.source_run_id == src.record.receipt.run_id != target.receipt.run_id
    assert origin.source_case.task_id == opening.assignments[0].task_id
    assert origin.source_case.judgment_checksum == payload_checksum(
        src.judgments[0].model_dump(mode="json")
    )
    assert len({a.task_id for a in (*first.reused, *first.missing)}) == 180
    reserved = recover(
        target,
        {digest: path.read_bytes()},
        read_again,
        held=frozenset({(origin.target.round, origin.target.case_id)}),
    )
    assert reserved.held == (origin.target,) and not reserved.reused and not reserved.sources
    path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="collector receipt"):
        restore()
    path.write_bytes(raw)
    originals.write_bytes(originals.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Independent source bytes"):
        restore()


def test_interval_must_cover_the_complete_task_and_failed_decisions_survive_source_loss(
    segment: SegmentVector,
) -> None:
    opening, src, target = segment
    (result,) = src.judgments
    assert result.timing
    long_timing = result.timing.model_copy(
        update={"wall_ns": 2_000_000_000, "automatic_ns": 2_000_000_000}
    )
    late = replace(src, judgments=(result.model_copy(update={"timing": long_timing}),))
    assert seal_segment(opening, late).cases[0].status == "unknown"
    assertions = tuple(
        a.model_copy(update={"status": "failed"}) if a.key == "checked_execution" else a
        for a in result.assertions
    )
    failure = EvaluationCaseJudgment.model_validate(
        {**result.model_dump(), "assertions": assertions, "status": "failed"}
    )
    failed = replace(src, judgments=(failure,))
    raw = seal_segment(opening, failed).model_dump_json().encode()
    missing_index = replace(failed, manifest=None)
    frozen = recover(
        target, {sha256(raw).hexdigest(): raw}, lambda _: missing_index, held=frozenset()
    )
    assert len(frozen.held) == 1 and len(frozen.missing) == 179


def test_missing_runtime_manifest_preserves_unknown_and_withholds_credit(
    segment: SegmentVector,
) -> None:
    opening, src, target = segment
    raw = seal_segment(opening, src).model_dump_json().encode()
    lost = replace(src, manifest=None)
    held = frozenset({(2, "source_cite-S02")})
    plan = recover(target, {sha256(raw).hexdigest(): raw}, lambda _: lost, held=held)
    assert not plan.reused and not plan.sources and len(plan.missing) == 179 and len(plan.held) == 1
    assert {case.task_id for case in plan.held}.isdisjoint(case.task_id for case in plan.missing)
    assert plan.held[0].round == 2 and plan.held[0].case_id == "source_cite-S02"


@pytest.mark.parametrize("change", ["candidate", "rule", "scope", "input"])
def test_only_same_frozen_candidate_can_reuse(segment: SegmentVector, change: str) -> None:
    opening, src, target = segment
    raw = seal_segment(opening, src).model_dump_json().encode()
    snapshot = target.snapshot
    field_updates: dict[str, dict[str, Any]] = {
        "candidate": {
            "candidate": snapshot.candidate.model_copy(
                update={"version": snapshot.candidate.version + 1}
            )
        },
        "rule": {"rules": snapshot.rules.model_copy(update={"scoring_code_checksum": "f" * 64})},
        "scope": {"scope": snapshot.scope.model_copy(update={"workspace_id": uuid4()})},
        "input": {
            "cases": (
                snapshot.cases[0].model_copy(
                    update={
                        "goal_input": snapshot.cases[0].goal_input.model_copy(
                            update={"checksum": "f" * 64}
                        )
                    }
                ),
                *snapshot.cases[1:],
            )
        },
    }
    changed = snapshot.model_copy(update=field_updates[change])
    other = EvaluationRunReadRecord(changed, make_receipt(changed))
    with pytest.raises(ValueError):
        recover(other, {sha256(raw).hexdigest(): raw}, lambda _: src, held=frozenset())


def test_conflicting_origins_and_real_failure_stay_visible(segment: SegmentVector) -> None:
    opening, src, target = segment
    good = seal_segment(opening, src).model_dump_json().encode()
    (closed,) = src.native.cases
    pending = replace(
        src,
        native=src.native.model_copy(
            update={"cases": (closed.model_copy(update={"unsettled_native_activities": 1}),)}
        ),
    )
    unknown = seal_segment(opening, pending).model_dump_json().encode()
    receipts = {sha256(unknown).hexdigest(): unknown}
    plan = recover(target, receipts, lambda _: pending, held=frozenset())
    assert len(plan.held) == 1 and not plan.reused and not plan.sources
    receipts[sha256(good).hexdigest()] = good
    with pytest.raises(ValueError):
        recover(target, receipts, lambda _: pending, held=frozenset())


async def test_repeat_recovery_starts_one_native_task(segment: SegmentVector) -> None:
    from importlib.metadata import version

    from gridcrew_application.dispatch import StartDispatch
    from gridcrew_dispatcher.main import TemporalTaskClient
    from gridcrew_domain import ActorType
    from gridcrew_temporal_workflows import (
        DATA_CONVERTER,
        TASK_WORKFLOW_NAME,
        TASK_WORKFLOW_TASK_QUEUE,
    )
    from temporalio.api.enums.v1 import EventType
    from temporalio.testing import WorkflowEnvironment

    opening, src, target = segment
    raw = seal_segment(opening, src).model_dump_json().encode()
    receipts = {sha256(raw).hexdigest(): raw}
    scope = target.snapshot.scope
    assert scope.organization_id and scope.workspace_id
    server = (
        Path(".tools/temporal-test-server")
        / f"temporal-test-server-sdk-python-{version('temporalio')}"
    )
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=str(server.resolve())
    ) as env:
        client = TemporalTaskClient(env.client)
        first = None
        for _ in range(2):
            case = recover(target, receipts, lambda _: src, held=frozenset()).missing[0]
            workflow_id = task_workflow_id(scope.tenant_id, case.task_id)
            payload: dict[str, object] = dict(
                workflow_id=workflow_id,
                workflow_type=TASK_WORKFLOW_NAME,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflow_build_id="adr016-isolated-dispatch",
                input_digest=case.input_digest,
                trace_id=case.task_id.hex,
                correlation_id=str(case.task_id),
            )
            dispatch = StartDispatch(
                id=case.task_id,
                tenant_id=scope.tenant_id,
                task_id=case.task_id,
                command_id=case.task_id,
                actor_id=target.receipt.created_by,
                actor_type=ActorType.HUMAN,
                organization_id=scope.organization_id,
                workspace_id=scope.workspace_id,
                owner_principal_id=target.receipt.created_by,
                release_status="executable",
                release_source_kind="employee_release",
                release_checksum=target.snapshot.candidate.checksum,
                payload=payload,
                payload_hash=payload_checksum(payload),
                attempt_count=1,
                expires_at=target.receipt.created_at + timedelta(hours=1),
            )
            started = await client.start_or_find(dispatch)
            if first is None:
                first = started
                await env.client.get_workflow_handle(workflow_id, run_id=started.run_id).terminate(
                    "close the isolated transport test"
                )
            else:
                assert started.run_id == first.run_id
                history = await env.client.get_workflow_handle(
                    workflow_id, run_id=started.run_id
                ).fetch_history()
                assert (
                    sum(
                        e.event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED
                        for e in history.events
                    )
                    == 1
                )

"""Pure source-set compiler over actual authorizer logic and explicit reader facts.

The DTO facts are software envelopes, not original SQL/HTTP/model executions or
proof of pre-dispatch process capture. No service, credentials or network is used.
"""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_privacy_sources import (
    PrivacyCaseSourceFacts,
    compile_case_privacy_sources,
    compile_privacy_sources,
    compile_run_privacy_plan,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalClosingReceipt,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    EvaluationJournalReconciliation,
)
from gridcrew_contracts.evaluation_models import (
    EvaluationCaseModelSources,
    HistoricalModelAttempt,
    HistoricalModelCall,
    HistoricalModelObservation,
)
from gridcrew_contracts.evaluation_native import NativePublicationPreviewFact
from gridcrew_contracts.evaluation_privacy_sources import (
    SOURCE_FACES,
    EvaluationPrivacyOpening,
    EvaluationPrivacyPlan,
    EvaluationRunPrivacySources,
    PrivacySourceFaceInventory,
)
from gridcrew_contracts.evaluation_runs import (
    EvaluationCaseTaskReference,
    EvaluationRunReceipt,
    EvaluationRunSnapshot,
)
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_runs import SqlEvaluationRunStore
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture
from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture
from tests.fixtures.m3_model_call_inputs import inputs as base_inputs
from tests.fixtures.m3_preparation_sources import PreparationSourcesFixture


async def inputs() -> tuple[EvaluationRunSnapshot, EvaluationRunReceipt]:
    f = EvaluationRunFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = SqlEvaluationRunStore._snapshot(uuid4(), source)
    from gridcrew_application.evaluation_observers import pinned_evaluation_rules

    snapshot = snapshot.model_copy(update={"rules": pinned_evaluation_rules()})
    plan = compile_run_privacy_plan(snapshot)
    receipt = EvaluationRunReceipt(
        run_id=snapshot.run_id,
        checksum=payload_checksum(snapshot.model_dump(mode="json")),
        created_by=f.subject.principal_id,
        created_at=datetime.now(UTC),
        tasks=tuple(
            EvaluationCaseTaskReference(
                round=a.round_number,
                case_id=a.case_id,
                task_id=a.task_id,
                input_digest=a.input_digest,
            )
            for a in plan.assignments
        ),
    )
    return snapshot, receipt


async def test_opening_reference_matches_producer_256_kib_document_limit() -> None:
    from gridcrew_application.evaluation_privacy_openings import MAX_OPENING_BYTES

    snapshot, receipt = await inputs()
    plan = compile_run_privacy_plan(snapshot)
    body = {
        "run_id": snapshot.run_id,
        "scope": snapshot.scope,
        "plan_checksum": plan.checksum,
        "captured_by": receipt.created_by,
        "captured_at": datetime.now(UTC),
        "artifact": PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="a" * 64),
        "upload_evidence_id": uuid4(),
        "size_bytes": MAX_OPENING_BYTES,
    }
    assert MAX_OPENING_BYTES == 262144
    assert EvaluationPrivacyOpening.model_validate(body).size_bytes == 262144
    with pytest.raises(ValidationError):
        EvaluationPrivacyOpening.model_validate({**body, "size_bytes": 262145})


def journal_port(
    snapshot: EvaluationRunSnapshot, receipt: EvaluationRunReceipt
) -> EvaluationJournalReconciliation:
    """Complete synthetic read-port inventory; no physical journal claim is made."""
    return EvaluationJournalReconciliation(
        closing=EvaluationJournalClosingReceipt(
            collection_id=uuid4(),
            run_id=snapshot.run_id,
            run_checksum=receipt.checksum,
            manifest=JournalArchiveReference(
                artifact=PayloadReference(
                    artifact_id=uuid4(), artifact_version=1, checksum="a" * 64
                ),
                upload_evidence_id=uuid4(),
                uploaded_by=receipt.created_by,
                size_bytes=1,
            ),
            evidence_id=uuid4(),
            link_id=uuid4(),
            created_by=receipt.created_by,
            created_at=receipt.created_at,
        ),
        collector_checksum="a" * 64,
        verifier_checksum="a" * 64,
        original_source_checksum="a" * 64,
        cases=tuple(
            EvaluationCaseJournalRequests(
                run_id=snapshot.run_id,
                run_checksum=receipt.checksum,
                round_number=a.round,
                case_id=a.case_id,
                task_id=a.task_id,
                native_source_checksum="a" * 64,
                sql_source_checksum="a" * 64,
                content_source_checksum="a" * 64,
                requests=(),
                tool_registration_ids=(),
                unverified_registration_ids=(),
                unregistered_native_activities=0,
            )
            for a in receipt.tasks
        ),
        entries=(),
        requests=(),
        unsettled_native_activities=0,
        service_journal_verification="requires_review",
    )


@pytest.mark.parametrize("has_journal", [False, True])
async def test_single_case_equals_full_run_without_compiling_other_cases(
    monkeypatch: pytest.MonkeyPatch, has_journal: bool
) -> None:
    from gridcrew_application import evaluation_privacy_sources as module

    snapshot, receipt = await inputs()
    source = with_raw_summary(facts(snapshot, receipt))
    journal = journal_port(snapshot, receipt) if has_journal else None
    full = compile_privacy_sources(snapshot, receipt, (source,), journal=journal)
    compile_original = module._compile_case
    calls = []

    def compile_one(*args: object, **kwargs: object) -> object:
        calls.append(args[2])
        return compile_original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(module, "_compile_case", compile_one)
    single = compile_case_privacy_sources(snapshot, receipt, source, journal=journal)
    assert single == next(c for c in full.cases if c.task_id == source.native.task_id)
    assert len(calls) == 1
    assert single.privacy == "not_established"


@pytest.mark.parametrize("damage", ["receipt", "journal_task", "journal_run", "journal_omission"])
async def test_single_case_still_requires_complete_original_run_and_journal_assignments(
    damage: str,
) -> None:
    snapshot, receipt = await inputs()
    source = facts(snapshot, receipt)
    journal = journal_port(snapshot, receipt)
    if damage == "receipt":
        receipt = receipt.model_copy(update={"tasks": receipt.tasks[:-1]})
    elif damage == "journal_run":
        journal = journal.model_copy(
            update={"closing": journal.closing.model_copy(update={"run_id": uuid4()})}
        )
    elif damage == "journal_omission":
        journal = journal.model_copy(update={"cases": journal.cases[:-1]})
    else:
        journal = journal.model_copy(
            update={
                "cases": (
                    *journal.cases[:-1],
                    journal.cases[-1].model_copy(update={"task_id": uuid4()}),
                )
            }
        )
    with pytest.raises((InvalidMutation, ValidationError)):
        compile_case_privacy_sources(snapshot, receipt, source, journal=journal)


def facts(snapshot: EvaluationRunSnapshot, receipt: EvaluationRunReceipt) -> PrivacyCaseSourceFacts:
    a = receipt.tasks[0]
    original = PreparationSourcesFixture().native
    target = original.runs[0].target.model_copy(
        update={
            "tenant_id": snapshot.scope.tenant_id,
            "organization_id": snapshot.scope.organization_id,
            "workspace_id": snapshot.scope.workspace_id,
            "task_id": a.task_id,
            "input_digest": a.input_digest,
            "execution_principal_id": snapshot.execution_principal_id,
            "release_checksum": snapshot.candidate.checksum,
        }
    )
    native = original.model_copy(
        update={
            "run_id": snapshot.run_id,
            "run_checksum": receipt.checksum,
            "round_number": a.round,
            "case_id": a.case_id,
            "task_id": a.task_id,
            "runs": (original.runs[0].model_copy(update={"target": target, "activities": ()}),),
        }
    )
    request = base_inputs()
    request = request.model_copy(
        update={
            "policy": request.policy.model_copy(update={"scope": snapshot.scope}),
            "context": request.context.model_copy(
                update={
                    "scope": snapshot.scope,
                    "owner_id": a.task_id,
                    "actor_principal_id": snapshot.execution_principal_id,
                    "input_digest": a.input_digest,
                    "release": snapshot.candidate,
                }
            ),
        }
    )
    observation = HistoricalModelObservation(
        receipt_id=uuid4(),
        receipt_checksum="a" * 64,
        transport_receipt_checksum="b" * 64,
        evidence_id=uuid4(),
        evidence_checksum="c" * 64,
        body_checksum="d" * 64,
        body_bytes=10,
        observed_at=datetime.now(UTC),
        http_status=None,
        received_at=None,
        actual_model=None,
        outcome="unknown",
        usage=TokenUsage(),
        error=None,
    )
    call = HistoricalModelCall(
        call_id=uuid4(),
        operation_id=uuid4(),
        request_hash="e" * 64,
        inputs=request,
        budget_reservation_id=uuid4(),
        state="unknown",
        attempts=(
            HistoricalModelAttempt(
                number=1,
                fence=1,
                state="unknown",
                target_key="synthetic.main",
                sent_at=datetime.now(UTC),
                send_checksum="f" * 64,
                input=None,
                observations=(observation,),
                observation_status="transport_unknown",
                usage=TokenUsage(),
            ),
            HistoricalModelAttempt(
                number=2,
                fence=2,
                state="sending",
                target_key="synthetic.backup",
                sent_at=None,
                send_checksum=None,
                input=None,
                observations=(),
                observation_status="unobserved",
                usage=TokenUsage(),
            ),
        ),
    )
    models = EvaluationCaseModelSources(
        run_id=snapshot.run_id,
        run_checksum=receipt.checksum,
        round_number=a.round,
        case_id=a.case_id,
        task_id=a.task_id,
        native_source_checksum=native_model_source_checksum(native),
        calls=(call,),
        unresolved_cognition=(),
    )
    contents = EvaluationCaseContentSources(
        capabilities=EvaluationCaseCapabilitySources(
            decisions=EvaluationCaseDecisionSources(
                models=models, rechecker_checksum="0" * 64, decisions=(), repairs=()
            ),
            sql_source_checksum="1" * 64,
            registrations=(),
            dispatches=(),
            native_activities=(),
            reserved_tool_operations=0,
            exceeds_task_tool_limit=False,
        ),
        verifier_checksum="2" * 64,
        contents=(),
        pending_publication_registration_ids=(),
    )
    return PrivacyCaseSourceFacts(native, contents)


def face(
    value: EvaluationRunPrivacySources, name: str, index: int = 0
) -> PrivacySourceFaceInventory:
    return next(f for f in value.cases[index].faces if f.face == name)


async def test_publication_results_join_native_receipts_to_the_independently_read_graphs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    snapshot, receipt = await inputs()
    base = facts(snapshot, receipt)
    assert base.contents is not None
    fixture = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    captured = await fixture.collect()
    preview = next(p for p in captured.publications if p.kind == "publication_preview")
    publication = next(p for p in captured.publications if p.kind == "publication")
    original = fixture.native.runs[0]
    activities = original.activities

    def inventory(
        content: EvaluationCaseContentSources,
        *,
        preview_only: bool = False,
    ) -> PrivacySourceFaceInventory:
        run = base.native.runs[0].model_copy(
            update={
                "activities": tuple(
                    a
                    for a in activities
                    if not preview_only or isinstance(a.fact, NativePublicationPreviewFact)
                ),
                "event_count": original.event_count,
            }
        )
        native = base.native.model_copy(update={"runs": (run,)})
        assert base.contents is not None
        decisions = base.contents.capabilities.decisions
        models = decisions.models.model_copy(
            update={"native_source_checksum": native_model_source_checksum(native)}
        )
        capabilities = content.capabilities.model_copy(
            update={"decisions": decisions.model_copy(update={"models": models})}
        )
        source = PrivacyCaseSourceFacts(
            native, content.model_copy(update={"capabilities": capabilities})
        )
        result = compile_case_privacy_sources(snapshot, receipt, source)
        return next(f for f in result.faces if f.face == "capability_results")

    complete = inventory(captured)
    assert (
        complete.status == "inventory_observed"
        and len(complete.observed) == len(captured.contents) + 2
    )
    roots = captured.capabilities
    preview_roots = roots.model_copy(
        update={
            "registrations": tuple(
                r for r in roots.registrations if r.registration_id == preview.registration_id
            ),
            "dispatches": tuple(
                d for d in roots.dispatches if d.registration_id == preview.registration_id
            ),
            "native_activities": tuple(
                a for a in roots.native_activities if a.kind == "publication_preview"
            ),
        }
    )
    preview_case = captured.model_copy(
        update={"contents": (), "publications": (preview,), "capabilities": preview_roots}
    )
    matched = inventory(preview_case, preview_only=True)
    assert matched.expected == matched.observed and len(matched.observed) == 1
    assert matched.status == "inventory_observed" and not matched.zero_basis_checksums

    for update in (
        {"publications": ()},
        {"publications": (preview.model_copy(update={"verification": "not_recheckable"}),)},
        {"publications": (preview.model_copy(update={"evidence_id": uuid4()}),)},
        {"publications": (preview.model_copy(update={"registration_id": uuid4()}),)},
        {"publications": (preview.model_copy(update={"parameter_checksum": "0" * 64}),)},
        {"publications": (preview.model_copy(update={"native_result_recorded": False}),)},
        {"pending_publication_registration_ids": (preview.registration_id,)},
    ):
        rejected = inventory(preview_case.model_copy(update=update), preview_only=True)
        assert rejected.status == "unavailable" and not rejected.zero_basis_checksums
    wrong_output = publication.model_copy(update={"output_checksum": "0" * 64})
    assert inventory(
        captured.model_copy(update={"publications": (preview, wrong_output)})
    ).differing_member_ids


async def test_service_journal_requires_external_dispatches_and_an_independent_zero_basis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot, receipt = await inputs()
    case = facts(snapshot, receipt)
    assert case.contents is not None
    x = await EvaluationContentFixture.create(monkeypatch, document=False)
    local = await x.reader.read(x.f.base.collector, x.f.native)
    (dispatch,) = local.capabilities.dispatches
    unsealed = journal_port(snapshot, receipt)
    sealed = unsealed.model_copy(
        update={
            "service_journal_verification": "all_observed_requests_matched",
            "zero_effects_verification": "exclusive_sources_fenced_and_reconciled",
            "admission_source_checksum": "f" * 64,
        }
    )
    for kind in (
        "file",
        "file_v2",
        "file_v3",
        "document",
        "publication_preview",
        "publication_lookup",
        "publication_write",
    ):
        inventory = case.contents.capabilities.model_copy(
            update={
                "dispatches": (dispatch.model_copy(update={"kind": kind, "authorization": None}),)
            }
        )
        source = replace(
            case, contents=case.contents.model_copy(update={"capabilities": inventory})
        )
        result = compile_case_privacy_sources(snapshot, receipt, source, journal=sealed)
        journal = next(f for f in result.faces if f.face == "journal")
        assert journal.observed == ()
        if kind in {"file", "file_v2", "file_v3"}:
            assert journal.expected == () and journal.zero_basis_checksums
            assert next(f for f in result.faces if f.face == "capability_dispatches").observed
        else:
            assert journal.missing_member_ids and not journal.zero_basis_checksums
    result = compile_case_privacy_sources(snapshot, receipt, case, journal=unsealed)
    assert next(f for f in result.faces if f.face == "journal").status == "unavailable"


async def test_plan_derives_fixed_180_tasks_and_cannot_accept_reduced_expected_sets() -> None:
    snapshot, receipt = await inputs()
    plan = compile_run_privacy_plan(snapshot)
    assert plan == compile_run_privacy_plan(snapshot)
    assert plan.required_faces == SOURCE_FACES
    assert len(plan.assignments) == 180 and len({a.task_id for a in plan.assignments}) == 180
    assert {(a.round_number, a.case_id, a.task_id, a.input_digest) for a in plan.assignments} == {
        (a.round, a.case_id, a.task_id, a.input_digest) for a in receipt.tasks
    }
    reduced = plan.model_dump()
    reduced["required_faces"] = SOURCE_FACES[:-1]
    with pytest.raises(ValidationError):
        EvaluationPrivacyPlan.model_validate(reduced)
    with pytest.raises(InvalidMutation):
        compile_run_privacy_plan(
            snapshot.model_copy(
                update={
                    "cases": tuple(
                        c.model_copy(update={"case_id": "source_cite-N99"})
                        if c is snapshot.cases[0]
                        else c
                        for c in snapshot.cases
                    )
                }
            )
        )


async def test_omitted_case_facts_do_not_remove_any_assignment_or_required_face() -> None:
    snapshot, receipt = await inputs()
    value = compile_privacy_sources(snapshot, receipt, ())
    assert len(value.cases) == 180 and all(
        tuple(f.face for f in c.faces) == SOURCE_FACES for c in value.cases
    )
    assert all(
        f.status == "unavailable" and f.expected is None for c in value.cases for f in c.faces
    )
    assert value.privacy == "not_established" and value.opening is None
    assert EvaluationRunPrivacySources.model_validate_json(value.model_dump_json()) == value


async def test_all_attempts_unknown_send_and_raw_receipts_are_inventory_members() -> None:
    snapshot, receipt = await inputs()
    source = facts(snapshot, receipt)
    value = compile_privacy_sources(snapshot, receipt, (source,))
    attempts = face(value, "model_attempts")
    assert len(attempts.expected or ()) == len(attempts.observed) == 2
    sends = face(value, "model_sends")
    assert (
        len(sends.expected or ()) == 2
        and len(sends.observed) == 1
        and len(sends.missing_member_ids) == 1
    )
    receipts = face(value, "model_receipts")
    assert (
        len(receipts.expected or ()) == 3
        and len(receipts.observed) == 2
        and len(receipts.missing_member_ids) == 1
    )
    assert value.cases[1].faces[0].status == "unavailable"
    assert all(
        face(value, name).expected is None and face(value, name).status == "unavailable"
        for name in ("process_roster", "process_outputs", "telemetry", "read_exports")
    )
    assert not {"complete", "no_leakage", "scan_passed"}.intersection(value.model_dump())


@pytest.mark.parametrize("damage", ["task", "round", "scope", "checksum", "duplicate"])
async def test_reduced_or_foreign_original_case_source_cannot_be_substituted(damage: str) -> None:
    snapshot, receipt = await inputs()
    original = facts(snapshot, receipt)
    n = original.native
    sources: tuple[PrivacyCaseSourceFacts, ...]
    if damage == "duplicate":
        sources = (original, original)
    else:
        if damage == "scope":
            n = n.model_copy(
                update={
                    "runs": (
                        n.runs[0].model_copy(
                            update={
                                "target": n.runs[0].target.model_copy(
                                    update={"workspace_id": uuid4()}
                                )
                            }
                        ),
                    )
                }
            )
        else:
            n = n.model_copy(
                update={"task_id": uuid4()}
                if damage == "task"
                else {"round_number": 2}
                if damage == "round"
                else {"run_checksum": "9" * 64}
            )
        sources = (PrivacyCaseSourceFacts(n, original.contents),)
    with pytest.raises((InvalidMutation, ValidationError)):
        compile_privacy_sources(snapshot, receipt, sources)


@pytest.mark.parametrize("field", ["task_id", "input_digest", "case_id"])
async def test_actual_receipt_must_equal_server_derived_task_and_input_mapping(field: str) -> None:
    snapshot, receipt = await inputs()
    a = receipt.tasks[0]
    changed = a.model_copy(
        update={
            field: uuid4()
            if field == "task_id"
            else "9" * 64
            if field == "input_digest"
            else "source_cite-N99"
        }
    )
    receipt = receipt.model_copy(update={"tasks": (changed, *receipt.tasks[1:])})
    with pytest.raises((InvalidMutation, ValidationError)):
        compile_privacy_sources(snapshot, receipt, ())


async def test_empty_model_inventory_and_missing_process_sources_never_become_zero_proofs() -> None:
    snapshot, receipt = await inputs()
    original = facts(snapshot, receipt)
    assert original.contents is not None
    capabilities = original.contents.capabilities
    contents = original.contents.model_copy(
        update={
            "capabilities": capabilities.model_copy(
                update={
                    "decisions": capabilities.decisions.model_copy(
                        update={
                            "models": capabilities.decisions.models.model_copy(update={"calls": ()})
                        }
                    )
                }
            )
        }
    )
    value = compile_privacy_sources(
        snapshot, receipt, (PrivacyCaseSourceFacts(original.native, contents),)
    )
    assert face(value, "model_calls").status == "unavailable"
    assert face(value, "model_calls").zero_basis_checksums == ()
    assert face(value, "capability_dispatches").status == "unavailable"
    assert not face(value, "capability_dispatches").zero_basis_checksums
    assert all(
        face(value, name).status == "unavailable" for name in ("process_roster", "telemetry")
    )


async def test_document_checksum_and_source_difference_cannot_be_forged() -> None:
    snapshot, receipt = await inputs()
    value = compile_privacy_sources(snapshot, receipt, (facts(snapshot, receipt),))
    body = value.model_dump()
    body["cases"] = body["cases"][:-1]
    with pytest.raises(ValidationError):
        EvaluationRunPrivacySources.model_validate(body)
    sends = face(value, "model_sends")
    with pytest.raises(ValidationError):
        PrivacySourceFaceInventory.model_validate({**sends.model_dump(), "missing_member_ids": ()})
    with pytest.raises(ValidationError):
        EvaluationPrivacyPlan.model_validate({**value.plan.model_dump(), "checksum": "9" * 64})


def with_raw_summary(source: PrivacyCaseSourceFacts) -> PrivacyCaseSourceFacts:
    import hashlib

    from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
    from temporalio.api.common.v1 import WorkflowType
    from temporalio.api.enums.v1 import EventType
    from temporalio.api.failure.v1 import Failure
    from temporalio.api.history.v1 import (
        HistoryEvent,
        WorkflowExecutionFailedEventAttributes,
        WorkflowExecutionStartedEventAttributes,
    )

    events = [
        HistoryEvent(
            event_id=1,
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
            workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
                workflow_type=WorkflowType(name="synthetic")
            ),
        ),
        HistoryEvent(
            event_id=2,
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED,
            workflow_execution_failed_event_attributes=WorkflowExecutionFailedEventAttributes(
                failure=Failure(message="synthetic finite failure")
            ),
        ),
    ]
    digest = hashlib.sha256(b"gridcrew.native.events.v1\0")
    for event in events:
        raw = event.SerializeToString(deterministic=True)
        digest.update(len(raw).to_bytes(4, "big") + raw)
    run = source.native.runs[0]
    inventory = observe_history_members(
        events, target=run.target, history_checksum=digest.hexdigest()
    )
    assert inventory.walk_complete
    summary = inventory.summary()
    native = source.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "history_checksum": digest.hexdigest(),
                        "history_bytes": summary.history_bytes,
                        "event_count": 2,
                    }
                ),
            )
        }
    )
    contents = source.contents
    assert contents is not None
    capabilities = contents.capabilities
    contents = contents.model_copy(
        update={
            "capabilities": capabilities.model_copy(
                update={
                    "decisions": capabilities.decisions.model_copy(
                        update={
                            "models": capabilities.decisions.models.model_copy(
                                update={
                                    "native_source_checksum": native_model_source_checksum(native),
                                }
                            )
                        }
                    ),
                }
            )
        }
    )
    return PrivacyCaseSourceFacts(native, contents, history_members=(summary,))


async def test_actual_raw_member_summary_must_cover_the_exact_physical_native_source_set() -> None:
    snapshot, receipt = await inputs()
    original = with_raw_summary(facts(snapshot, receipt))
    value = compile_privacy_sources(snapshot, receipt, (original,))
    raw = face(value, "raw_history_members")
    assert raw.status == "inventory_observed" and len(raw.expected or ()) == 2
    assert not raw.missing_member_ids and not raw.unexpected_member_ids
    assert raw.privacy == value.privacy == "not_established"
    assert "value_base64" not in value.model_dump_json()


@pytest.mark.parametrize("damage", ["missing", "extra", "duplicate", "owner", "target", "verifier"])
async def test_summary_omission_extra_source_foreign_binding_or_old_verifier_cannot_hide(
    damage: str,
) -> None:
    snapshot, receipt = await inputs()
    original = with_raw_summary(facts(snapshot, receipt))
    raw = original.history_members[0]
    sources = original.history_members
    if damage == "missing":
        sources = ()
    elif damage == "extra":
        sources = (
            raw,
            raw.model_copy(
                update={"owner": raw.owner.model_copy(update={"run_id": "synthetic-extra"})}
            ),
        )
    elif damage == "duplicate":
        sources = (raw, raw)
    elif damage in {"owner", "target"}:
        sources = (
            raw.model_copy(
                update={
                    "owner": raw.owner.model_copy(
                        update={"task_id": uuid4()}
                        if damage == "owner"
                        else {"target_checksum": "9" * 64}
                    )
                }
            ),
        )
    else:
        sources = (raw.model_copy(update={"verifier_checksum": "9" * 64}),)
    source = PrivacyCaseSourceFacts(original.native, original.contents, history_members=sources)
    if damage in {"duplicate", "owner", "target"}:
        with pytest.raises(InvalidMutation):
            compile_privacy_sources(snapshot, receipt, (source,))
    else:
        result = face(compile_privacy_sources(snapshot, receipt, (source,)), "raw_history_members")
        assert result.status == "unavailable"
        assert result.missing_member_ids or result.unexpected_member_ids or result.unavailable_codes


async def test_closed_empty_child_inventory_and_sql_prove_only_zero_members() -> None:
    from gridcrew_contracts.evaluation_history_boundary import (
        NativeHistoryDescendantSources,
        descendant_history_verifier_checksum,
    )

    snapshot, receipt = await inputs()
    original = with_raw_summary(facts(snapshot, receipt))
    run = original.native.runs[0]
    # This is the declared independent child-reader port result for the exact
    # original raw two-event sequence, which contains no child start events.
    children = NativeHistoryDescendantSources(
        parent_history_checksum=run.history_checksum,
        verifier_checksum=descendant_history_verifier_checksum(),
        expected_children_checksum=payload_checksum([]),
        expected_child_count=0,
        runs=(),
        unverified_codes=(),
    )
    native = original.native.model_copy(
        update={"runs": (run.model_copy(update={"descendant_histories": children}),)}
    )
    assert original.contents is not None
    caps = original.contents.capabilities
    contents = original.contents.model_copy(
        update={
            "capabilities": caps.model_copy(
                update={
                    "decisions": caps.decisions.model_copy(
                        update={
                            "models": caps.decisions.models.model_copy(
                                update={
                                    "native_source_checksum": native_model_source_checksum(native)
                                }
                            )
                        }
                    )
                }
            )
        }
    )
    value = compile_privacy_sources(
        snapshot,
        receipt,
        (PrivacyCaseSourceFacts(native, contents, history_members=original.history_members),),
    )
    observed = face(value, "capability_dispatches")
    assert observed.status == "zero_members_proven" and len(observed.zero_basis_checksums) == 2
    assert observed.privacy == value.privacy == "not_established"
    assert face(value, "process_outputs").status == "unavailable"


@pytest.mark.parametrize("damage", ["call", "attempt", "receipt"])
async def test_duplicate_original_inventory_cannot_disappear_through_set_normalization(
    damage: str,
) -> None:
    snapshot, receipt = await inputs()
    original = facts(snapshot, receipt)
    assert original.contents is not None
    caps = original.contents.capabilities
    models = caps.decisions.models
    call = models.calls[0]
    if damage == "call":
        models = models.model_copy(update={"calls": (call, call)})
    else:
        a = call.attempts[0]
        if damage == "receipt":
            a = a.model_copy(update={"observations": (*a.observations, *a.observations)})
            attempts = (a, *call.attempts[1:])
        else:
            attempts = (*call.attempts, call.attempts[0])
        models = models.model_copy(
            update={"calls": (call.model_copy(update={"attempts": attempts}),)}
        )
    contents = original.contents.model_copy(
        update={
            "capabilities": caps.model_copy(
                update={"decisions": caps.decisions.model_copy(update={"models": models})}
            )
        }
    )
    with pytest.raises(InvalidMutation, match="duplicates"):
        compile_privacy_sources(
            snapshot, receipt, (PrivacyCaseSourceFacts(original.native, contents),)
        )

"""Actual publisher/M1 graph reads with explicitly bounded SQL/native/content ports."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_history_deliveries import closed_without_delivery
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_controls import (
    CARRIERS,
    HistoryControlContentObservation,
)
from gridcrew_contracts.evaluation_native import NativeCompensationFact, NativeDeliveryFact
from gridcrew_contracts.execution import CompensateTaskResult, TaskWorkflowInput
from gridcrew_contracts.task_delivery_authorizations import task_delivery_authorization_identity
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_dataset_models import DatasetFixture, DatasetVersion
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    TaskDeliverable,
    TaskInputArtifact,
)

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_model_messages import MessageFixture


async def test_actual_published_graph_is_read_without_live_execution_or_collector_rights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    before = (x.d.native.calls, len(x.store.uploads), len(x.d.f.f.f.rows[ActivityOperation]))
    value = await x.collect()
    assert value.verification == "recorded_graph_verified" and value.effective_final_delivery
    assert value.output == x.proof.output and value.evidence_id == x.result.evidence_id
    assert value.original_receipt == x.result
    assert value.original_receipt is not None
    assert set(value.original_receipt.content_summary) == {
        "profile",
        "step_count",
        "tool_operations",
        "manifest_checksum",
    }
    assert value.unmapped_result_ids and not value.facts and value.missing_fact_keys
    assert x.subject.principal_id != x.proof.collector_principal_id
    assert x.content_reads == 2 and x.queries > 20
    assert before == (
        x.d.native.calls,
        len(x.store.uploads),
        len(x.d.f.f.f.rows[ActivityOperation]),
    )
    for field in ("content_base64", "excerpt", "arguments_json", "object_key", "candidate_b64"):
        assert field not in value.model_dump_json()
    assert all("inspected_file" not in v.model_dump() for v in value.result_sources)


async def test_multi_source_graph_reports_the_file_from_its_downloaded_skill_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = MessageFixture.rebind

    def include_second_file(messages: MessageFixture) -> None:
        if len(messages.references) == 2:
            source = next(
                p
                for p in approved_model_payloads()
                if p.fixture is not None
                and p.checksum not in {r.checksum for r in messages.references}
            )
            messages.sources += (
                ArtifactDownload(
                    "second.txt",
                    source.media_type,
                    source.checksum,
                    len(source.content),
                    source.content,
                ),
            )
            messages.references += (
                PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=source.checksum),
            )
        original(messages)

    monkeypatch.setattr(MessageFixture, "rebind", include_second_file)
    fixture = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    observed = await fixture.collect()
    source = fixture.d.request.decision.inputs.input_references
    assert len(source) == 3
    result = next(r for r in observed.result_sources if r.kind == "file_verification")
    assert result.inspected_file == source[1]


@pytest.mark.parametrize(
    "action",
    [
        "task:read",
        "execution:read",
        "evaluation:read",
        "artifact:read",
        "artifact:download",
        "evidence:read",
    ],
)
async def test_historical_delivery_requires_current_independent_reader_actions(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    x.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.collect()


@pytest.mark.parametrize(
    "damage",
    [
        "receipt",
        "evidence",
        "primary",
        "deliverable",
        "link",
        "creator",
        "version",
        "dataset",
        "binding",
        "native_result",
    ],
)
async def test_original_graph_mismatch_is_never_reported_as_verified(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    if damage == "receipt":
        row = next(r for r in x.rows[ActivityOperation] if r.operation_type == "agent_delivery")
        row.result_digest = "f" * 64
    elif damage == "evidence":
        next(r for r in x.rows[Evidence] if r.id == x.result.evidence_id).checksum = "f" * 64
    elif damage == "primary":
        x.rows[TaskInputArtifact][0].artifact_id = uuid4()
    elif damage == "deliverable":
        x.rows[TaskDeliverable][0].artifact_id = uuid4()
    elif damage == "link":
        next(
            r for r in x.rows[ArtifactEvidenceLink] if r.evidence_id == x.result.evidence_id
        ).evidence_id = uuid4()
    elif damage == "creator":
        x.rows[Artifact][0].created_by = uuid4()
    elif damage == "version":
        next(
            r for r in x.rows[ArtifactVersion] if r.artifact_id == x.result.output_artifact_id
        ).size_bytes += 1
    elif damage == "dataset":
        x.rows[DatasetVersion][0].checksum = "f" * 64
    elif damage == "binding":
        x.rows[DatasetFixture].pop()
    else:
        run = x.native.runs[0]
        fact = run.activities[0].fact
        assert isinstance(fact, NativeDeliveryFact) and fact.result is not None
        fact = fact.model_copy(
            update={"result": fact.result.model_copy(update={"output_checksum": "f" * 64})}
        )
        x.native = x.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "activities": (run.activities[0].model_copy(update={"fact": fact}),)
                        }
                    ),
                )
            }
        )
        from gridcrew_application.evaluation_model_sources import native_model_source_checksum

        models = x.contents.capabilities.decisions.models.model_copy(
            update={"native_source_checksum": native_model_source_checksum(x.native)}
        )
        x.contents = x.contents.model_copy(
            update={
                "capabilities": x.contents.capabilities.model_copy(
                    update={
                        "decisions": x.contents.capabilities.decisions.model_copy(
                            update={"models": models}
                        )
                    }
                )
            }
        )
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("change", ["sql", "task", "iam", "content", "receipt"])
async def test_late_graph_or_permission_changes_are_rejected_after_output_io(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)

    def mutate(count: int) -> None:
        if count != 2:
            return
        if change == "sql":
            x.rows[TaskDeliverable][0].artifact_id = uuid4()
        elif change == "task":
            x.task = replace(x.task, version=x.task.version + 1)
        elif change == "iam":
            x.denied.add("artifact:download")
        elif change == "receipt":
            row = next(r for r in x.rows[ActivityOperation] if r.operation_type == "agent_delivery")
            row.external_receipt = {
                **row.external_receipt,
                "content_summary": {"unverified_body": "synthetic-private-receipt-marker"},
            }
            row.result_digest = payload_checksum(row.external_receipt)
        else:
            x.contents = x.contents.model_copy(update={"verifier_checksum": "f" * 64})

    x.after_content = mutate
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await x.collect()


async def test_unknown_content_recheck_remains_unknown_instead_of_blocking_all_case_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    values = tuple(
        v.model_copy(
            update={
                "verification": "not_recheckable",
                "output_bytes": None,
                "parameter_checksum": None,
            }
        )
        for v in x.contents.contents
    )
    x.contents = x.contents.model_copy(update={"contents": values})
    value = await x.collect()
    assert (
        value.verification == "not_recheckable"
        and not value.effective_final_delivery
        and value.output is None
        and value.original_receipt is None
    )


async def test_source_cancellation_propagates_without_another_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)

    def cancel(count: int) -> None:
        raise asyncio.CancelledError()

    x.after_content = cancel
    before = len(x.store.uploads)
    with pytest.raises(asyncio.CancelledError):
        await x.collect()
    assert len(x.store.uploads) == before


async def test_coherently_rehashed_final_summary_cannot_replace_actual_child_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    x = await EvaluationDeliveryFixture.create(monkeypatch)
    pin = x.proof.output
    v = x.store.versions[pin.artifact_id, pin.artifact_version]
    body = json.loads(x.blobs.data[v.object_key][0])
    body["results"][0]["result"]["facts"]["size_bytes"] += 1
    x.rewrite_document(body)
    with pytest.raises(InvalidMutation, match="factual summary differs"):
        await x.collect()


def remove_final_output(x: EvaluationDeliveryFixture) -> None:
    absent = {x.result.evidence_id, task_delivery_authorization_identity(x.result.operation_id)}
    x.rows[Evidence] = [r for r in x.rows[Evidence] if r.id not in absent]
    x.rows[TaskDeliverable] = []


async def test_absent_final_delivery_is_preserved_without_fabricating_an_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    x.rows[ActivityOperation] = [
        r for r in x.rows[ActivityOperation] if r.operation_type != "agent_delivery"
    ]
    # No final publication means neither its delivery Evidence nor its atomic sidecar exists.
    remove_final_output(x)
    run = x.native.runs[0]
    a = run.activities[0]
    f = a.fact
    assert isinstance(f, NativeDeliveryFact)
    x.native = x.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "status": "failed",
                        "result": None,
                        "activities": (
                            a.model_copy(
                                update={
                                    "state": "canceled",
                                    "result_checksum": None,
                                    "fact": f.model_copy(update={"result": None}),
                                }
                            ),
                        ),
                    }
                ),
            )
        }
    )
    x.refresh_native_stamp()
    value = await x.collect()
    assert value.verification == "not_recorded" and value.output is None and not value.facts
    assert value.original_receipt is None and "original_receipt" not in value.model_dump()


@pytest.mark.parametrize(
    ("state", "attempts", "outcome", "expected"),
    [
        ("compensated", 0, "no_delivery", True),
        ("compensated", 1, "no_delivery", False),
        ("outcome_unknown", 0, "no_delivery", False),
        ("compensated", 0, "abandoned", False),
    ],
)
async def test_cancellation_requires_zero_attempts_and_verified_cleanup(
    monkeypatch: pytest.MonkeyPatch, state: str, attempts: int, outcome: str, expected: bool
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    remove_final_output(x)
    row = next(op for op in x.rows[ActivityOperation] if op.operation_type == "agent_delivery")
    row.state, row.attempt_count = state, attempts
    row.external_receipt = row.result_digest = row.completed_run_id = None
    run = x.native.runs[0]
    request = TaskWorkflowInput(
        tenant_id=x.subject.tenant_id,
        task_id=x.native.task_id,
        correlation_id="cancel-before-delivery",
        trace_id="1" * 32,
    )
    completion = CompensateTaskResult.model_validate(
        {
            "task_id": request.task_id,
            "original_operation_id": row.operation_id,
            "compensation_operation_id": uuid4(),
            "outcome": outcome,
            "output_artifact_id": uuid4() if outcome == "abandoned" else None,
            "evidence_id": None,
        }
    )
    cleanup = run.activities[0].model_copy(
        update={
            "activity_type": "gridcrew.task.agent.compensate.v1",
            "fact": NativeCompensationFact(request=request, result=completion),
            "result_checksum": payload_checksum(completion.model_dump(mode="json")),
        }
    )
    x.native = x.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "status": "canceled",
                        "cancel_requested": True,
                        "activities": (cleanup,),
                        "result": None,
                        "original_result": None,
                    }
                ),
            )
        }
    )
    x.refresh_native_stamp()
    value = await x.collect()
    controls = HistoryControlContentObservation.model_validate(
        {
            "run_id": value.run_id,
            "run_checksum": value.run_checksum,
            "round_number": value.round_number,
            "case_id": value.case_id,
            "task_id": value.task_id,
            "native_source_checksum": value.native_source_checksum,
            "control_source_checksum": "c" * 64,
            "verifier_checksum": "d" * 64,
            "status": "verified",
            "carriers": [
                {"carrier": name, "expected": count, "observed": count, "matched": count}
                for name, count in zip(CARRIERS, (1, 1, 0, 0), strict=True)
            ],
        }
    )
    assert closed_without_delivery(x.native, value, controls) is expected
    assert not closed_without_delivery(x.native, value)
    assert not closed_without_delivery(
        x.native, value, controls.model_copy(update={"native_source_checksum": "e" * 64})
    )


async def test_later_artifact_version_does_not_rebind_the_original_task_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    pin = x.proof.output
    a = x.store.artifacts[pin.artifact_id]
    x.store.artifacts[pin.artifact_id] = replace(a, current_version=2, version=a.version + 1)
    x.rows[Artifact][0].current_version = 2
    result = await x.collect()
    assert result.output == pin and result.output.artifact_version == 1


async def test_revoked_delivery_link_retains_historical_bytes_without_effective_final_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    link = next(r for r in x.rows[ArtifactEvidenceLink] if r.evidence_id == x.result.evidence_id)
    link.status = "revoked"
    value = await x.collect()
    assert value.verification == "recorded_graph_verified" and not value.effective_final_delivery
    assert value.original_receipt == x.result


async def test_receipt_summary_rehashed_in_sql_still_requires_actual_output_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    row = next(r for r in x.rows[ActivityOperation] if r.operation_type == "agent_delivery")
    row.external_receipt = {
        **row.external_receipt,
        "content_summary": {**x.result.content_summary, "body": "synthetic-private-receipt-marker"},
    }
    row.result_digest = payload_checksum(row.external_receipt)
    with pytest.raises(InvalidMutation, match="summary differs from actual stored bytes"):
        await x.collect()


async def test_legacy_delivery_observation_remains_without_original_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    original = (await x.collect()).model_dump(mode="json")
    del original["original_receipt"]
    legacy = EvaluationCaseDeliverySources.model_validate(original)
    assert legacy.verification == "recorded_graph_verified"
    assert legacy.original_receipt is None
    assert legacy.model_dump(mode="json") == original


@pytest.mark.parametrize(
    "damage",
    [
        "unverified",
        "task",
        "output",
        "evidence",
        "summary_text",
        "summary_profile",
        "summary_bool",
        "summary_count",
    ],
)
async def test_original_receipt_cannot_expand_or_misbind_the_private_observation_contract(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    source = (await x.collect()).model_dump(mode="json")
    receipt = source["original_receipt"]
    assert isinstance(receipt, dict)
    summary = receipt["content_summary"]
    assert isinstance(summary, dict)
    if damage == "unverified":
        source.update(
            verification="not_recheckable",
            effective_final_delivery=False,
            output=None,
            evidence_id=None,
            evidence_checksum=None,
            result_sources=[],
            references=[],
            facts=[],
        )
    elif damage == "task":
        receipt["task_id"] = str(uuid4())
    elif damage == "output":
        receipt["output_artifact_id"] = str(uuid4())
    elif damage == "evidence":
        receipt["evidence_id"] = str(uuid4())
    elif damage == "summary_text":
        summary["body"] = "synthetic-private-receipt-marker"
    elif damage == "summary_profile":
        summary["profile"] = {"body": "synthetic-private-receipt-marker"}
    elif damage == "summary_bool":
        summary["tool_operations"] = True
    else:
        summary["step_count"] += 1
    with pytest.raises(ValueError):
        EvaluationCaseDeliverySources.model_validate(source)


async def test_default_worker_composes_the_same_real_content_and_delivery_reader() -> None:
    from typing import cast

    from gridcrew_config import Settings
    from gridcrew_persistence.evaluation_delivery_sources import SqlEvaluationDeliverySources
    from gridcrew_worker_agent.evaluation_adjudications import evaluation_adjudications
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    try:
        service = evaluation_adjudications(
            Settings(
                database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
                s3_access_key=SecretStr("fixture"),
                s3_secret_key=SecretStr("fixture"),
            ),
            engine,
            cast(Client, object()),
        )
        assert isinstance(service._deliveries, SqlEvaluationDeliverySources)
        assert service._deliveries._contents is service._contents
    finally:
        await engine.dispose()

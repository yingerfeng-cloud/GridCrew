"""Historical bytes and independent semantic checks, with explicit infrastructure doubles."""

import asyncio
import base64
import hashlib
import json
from copy import copy
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.agent_decisions import AgentDecisionError, HistoricalAgentDecisionCheck
from gridcrew_application.evaluation_decision_sources import EvaluationCaseDecisionSourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.evaluation_native import NativeCognitionFact
from gridcrew_contracts.model_repairs import REPAIR_KIND
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_persistence.agent_decision_evidence import KIND, NAMESPACE, _reference

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_evaluation_decisions import EvaluationDecisionFixture
from tests.test_m3_evaluation_model_service import NativeDouble


async def test_history_has_both_original_failure_and_repaired_decision_without_new_posts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    before = (
        f.posts,
        len(f.audit),
        len(f.evidence),
        f.producer_fixture.native_checks,
        f.producer_fixture.d.native_calls,
    )
    result = await f.read_decisions()
    assert result.assessment == result.models.assessment == "not_scored"
    assert sorted(d.reference.result for d in result.decisions) == ["checked_candidate", "invalid"]
    assert all(d.agrees_with_recorded for d in result.decisions)
    assert len(result.repairs) == 1 and result.repairs[0].feedback_status == "verified"
    assert result.repairs[0].source == f.result.invocation.repair_source
    assert (
        f.posts,
        len(f.audit),
        len(f.evidence),
        f.producer_fixture.native_checks,
        f.producer_fixture.d.native_calls,
    ) == before
    assert result.rechecker_checksum != result.decisions[0].recorded_checker_checksum
    raw = result.model_dump_json()
    for private in (
        "candidate_b64",
        "parsed_decision",
        "object_key",
        "api_key",
        "software-request-id",
    ):
        assert private not in raw


async def test_internal_historical_checks_come_from_original_bytes_without_an_execution_permit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    analysis = await f.decision_reader.read_with_checks(f.collector, f.native)
    assert f.result.decision is not None
    identity = f.result.decision.evidence_id
    checked = analysis.checks[identity]
    assert checked.steps and not hasattr(checked, "materialize")
    assert payload_checksum(checked.proposal.model_dump(mode="json")) == next(
        d.recheck_parsed_checksum
        for d in analysis.source.decisions
        if d.reference.evidence_id == identity
    )
    assert "arguments_json" not in repr(analysis)
    assert "goal_summary" not in repr(analysis)
    with pytest.raises(TypeError):
        analysis.checks[uuid4()] = checked  # type: ignore[index]


@pytest.mark.parametrize("repair,invalid", [(False, False), (True, True)])
async def test_no_repair_and_failed_repair_remain_distinct(
    monkeypatch: pytest.MonkeyPatch, repair: bool, invalid: bool
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=repair, invalid=invalid)
    result = await f.read_decisions()
    assert len(result.decisions) == (2 if repair else 1)
    assert len(result.repairs) == int(repair)
    assert all(d.agrees_with_recorded for d in result.decisions)
    if invalid:
        assert all(d.reference.result == "invalid" for d in result.decisions)


@pytest.mark.parametrize(
    "action", ["task:read", "execution:read", "evidence:read", "employee_release:read"]
)
async def test_current_reader_right_is_mandatory(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    f.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.read_decisions()


@pytest.mark.parametrize(
    "field",
    [
        "request_hash",
        "candidate_checksum",
        "input_evidence_checksum",
        "observation_evidence_checksum",
        "receipt_checksum",
        "checker_checksum",
        "parsed_decision_checksum",
    ],
)
async def test_even_consistent_metadata_hash_cannot_change_original_decision_facts(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    row = next(
        e
        for e in f.evidence.values()
        if e.source_kind == KIND and e.verification_details["result"] == "checked_candidate"
    )
    f.edit_doc(row.id, **{field: "b" * 64})
    with pytest.raises(InvalidMutation):
        await f.read_decisions()


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_kind", "other"),
        ("source", "other"),
        ("request_id", "other"),
        ("verification_status", "failed"),
        ("service_or_model_version", "other"),
        ("schema_version", 2),
        ("workspace_id", uuid4()),
        ("actor_id", None),
    ],
)
async def test_validation_metadata_scope_source_and_independence_are_required(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    row = next(e for e in f.evidence.values() if e.source_kind == KIND)
    setattr(
        row, field, f.prepared.request.context.actor_principal_id if field == "actor_id" else value
    )
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.read_decisions()


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_attempt", 2),
        ("attempt", 3),
        ("fence", 99),
        ("target_key", "another-target"),
        ("candidate_checksum", "b" * 64),
        ("checker_checksum", "b" * 64),
        pytest.param("collector_id", str(uuid4()), id="collector_id-random_uuid"),
    ],
)
async def test_repair_needs_original_failure_target_fence_and_independent_collector(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    row = next(e for e in f.evidence.values() if e.source_kind == REPAIR_KIND)
    f.edit_doc(row.id, **{field: value})
    with pytest.raises(InvalidMutation):
        await f.read_decisions()


async def test_archived_registry_content_can_be_rechecked_but_live_execution_still_rejects() -> (
    None
):
    f = DecisionFixture()
    f.status = "disabled"
    reader = replace(f.subject, principal_id=uuid4())
    response = json.dumps(f.decision).encode()
    checked = await f.checker.recheck_for_evaluation(
        subject=reader, request=f.m.request, release=f.m.release, response=response
    )
    assert isinstance(checked, HistoricalAgentDecisionCheck) and not hasattr(checked, "materialize")
    assert f.native_calls == 0
    with pytest.raises(AgentDecisionError, match="disabled"):
        await f.checker.check(
            subject=f.subject,
            binding=f.binding,
            request=f.m.request,
            release=f.m.release,
            response=response,
        )
    assert f.native_calls == 1


async def test_historical_auditor_cannot_be_used_as_a_live_actor() -> None:
    f = DecisionFixture()
    with pytest.raises(AgentDecisionError, match="context_mismatch"):
        await f.checker.check(
            subject=replace(f.subject, principal_id=uuid4()),
            binding=f.binding,
            request=f.m.request,
            release=f.m.release,
            response=json.dumps(f.decision).encode(),
        )


async def test_semantic_change_is_reported_without_rewriting_the_original_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    f.producer_fixture.d.autonomy = f.producer_fixture.d.autonomy.model_copy(
        update={"max_steps": 1}
    )
    # Immutable policy drift is rejected by the actual checker, not accepted as old correctness.
    policy = f.producer_fixture.d.policy
    snapshot = policy.snapshot.model_copy(update={"definition": f.producer_fixture.d.autonomy})
    f.producer_fixture.d.policy = replace(
        policy, snapshot=snapshot, checksum=payload_checksum(snapshot.model_dump(mode="json"))
    )
    result = await f.read_decisions()
    original = result.decisions[0]
    assert original.reference.result == "checked_candidate"
    assert original.recheck_result == "invalid" and not original.agrees_with_recorded
    assert original.recheck_reason == "agent.policy_mismatch"


async def test_current_semantic_read_revocation_propagates_without_faking_invalid_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    registry = f.producer_fixture.d.registry
    get_version = registry.get_version.side_effect
    reads = 0

    async def revoke(*args: object):  # type: ignore[no-untyped-def]
        nonlocal reads
        reads += 1
        if reads >= 3:
            raise AuthorizationDenied("synthetic-read-revoked")
        return await get_version(*args)

    registry.get_version.side_effect = revoke
    with pytest.raises(AuthorizationDenied):
        await f.read_decisions()


@pytest.mark.parametrize("target", ["candidate", "parsed"])
async def test_coherently_rehashed_bundle_still_needs_original_response_bytes(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    row = next(e for e in f.evidence.values() if e.source_kind == KIND)
    old = row.id
    doc = dict(row.verification_details)
    key = cast(str, doc["object_key"])
    bundle = json.loads(f.blobs.data[key])
    if target == "candidate":
        candidate = json.loads(base64.b64decode(bundle["candidate_b64"]))
        candidate["rationale"] = "另一个合成决定"
        raw_candidate = json.dumps(candidate).encode()
        bundle["candidate_b64"] = base64.b64encode(raw_candidate).decode()
        doc["candidate_checksum"] = hashlib.sha256(raw_candidate).hexdigest()
        bundle["parsed_decision"] = candidate
    else:
        bundle["parsed_decision"]["goal_summary"] = "篡改后的目标"
    doc["parsed_decision_checksum"] = payload_checksum(bundle["parsed_decision"])
    facts = {
        k: v
        for k, v in doc.items()
        if k not in {"profile", "checked_at", "body_checksum", "body_bytes", "object_key"}
    }
    bundle["facts"] = facts
    raw = json.dumps(bundle, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    doc.update(
        body_checksum=digest,
        body_bytes=len(raw),
        object_key=key.rsplit("/", 1)[0] + f"/{digest}.bin",
    )
    f.blobs.put_bytes(
        cast(str, doc["object_key"]), raw, media_type="application/octet-stream", checksum=digest
    )
    row.id = uuid5(NAMESPACE, payload_checksum(facts))
    row.verification_details, row.checksum, row.request_id = doc, payload_checksum(doc), str(row.id)
    del f.evidence[old]
    f.evidence[row.id] = row
    ref = _reference(row.id, AgentDecisionEvidenceDocument.model_validate(doc))
    run, activity = f.native.runs[0], f.native.runs[0].activities[0]
    assert isinstance(activity.fact, NativeCognitionFact)
    cognition = f.result.model_copy(update={"decision": ref})
    f.native = f.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "activities": (
                            activity.model_copy(
                                update={
                                    "fact": activity.fact.model_copy(update={"result": cognition})
                                }
                            ),
                        )
                    }
                ),
            )
        }
    )
    with pytest.raises(InvalidMutation, match=r"response|parsed decision"):
        await f.read_decisions()


@pytest.mark.parametrize("mode", ["same", "changed", "running"])
async def test_service_rechecks_native_case_after_all_semantic_and_byte_reads(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    native = NativeDouble(f.native, mode)
    service = EvaluationCaseDecisionSourceService(
        cast(EvaluationCaseNativeSourceService, native), f.decision_reader
    )
    if mode == "same":
        result = await service.read_case(f.collector, f.native.run_id, 1, f.native.case_id)
        assert result.assessment == "not_scored" and native.reads == 2
    else:
        with pytest.raises(InvalidMutation):
            await service.read_case(f.collector, f.native.run_id, 1, f.native.case_id)


async def test_after_io_revocation_of_validation_evidence_is_not_suppressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    identity = next(e.id for e in f.evidence.values() if e.source_kind == KIND)
    seen = 0

    def revoke(value: UUID) -> None:
        nonlocal seen
        if value == identity:
            seen += 1
            if seen == 2:
                f.denied.add("evidence:read")

    f.on_evidence_read = revoke
    with pytest.raises(AuthorizationDenied):
        await f.read_decisions()


async def test_manifest_inserted_during_collection_cannot_be_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    prior = f.decision_reader._decision

    async def insert(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        result = await prior(*args, **kwargs)
        if len(f.evidence) < 100:
            row = copy(next(e for e in f.evidence.values() if e.source_kind == KIND))
            row.id = uuid4()
            f.evidence[row.id] = row
        return result

    monkeypatch.setattr(f.decision_reader, "_decision", insert)
    with pytest.raises(InvalidMutation, match="rows changed"):
        await f.read_decisions()


async def test_reading_does_not_depend_on_a_current_execution_lease_or_old_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    f.producer_fixture.deny_original = True
    f.producer_fixture.cancel_on = f.producer_fixture.native_checks + 1
    for attempt in f.attempts:
        assert attempt.sent_at is not None
        attempt.lease_until = attempt.sent_at - timedelta(seconds=1)
    result = await f.read_decisions()
    assert all(d.agrees_with_recorded for d in result.decisions)


async def test_timeout_and_cancellation_are_bounded_and_do_not_return_partial_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)

    async def cancelled(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        raise asyncio.CancelledError

    monkeypatch.setattr(f.decision_reader._models, "read", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await f.read_decisions()

    async def timed_out(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        raise TimeoutError

    monkeypatch.setattr(f.decision_reader._models, "read", timed_out)
    with pytest.raises(InvalidMutation, match="bound"):
        await f.read_decisions()


def test_worker_composes_real_semantic_reader_without_enabling_live_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
    from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", lambda _: object())
    service = evaluation_sources.evaluation_decision_sources(
        generated_settings(), cast(AsyncEngine, None), cast(Client, None)
    )
    assert isinstance(service._decisions, SqlEvaluationDecisionSources)
    assert isinstance(service._decisions._checker._native, TemporalModelExecutionVerifier)
    assert service._decisions._checker.capabilities_checksum


async def test_fallback_and_structural_repair_keep_all_three_physical_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, fallback=True)
    result = await f.read_decisions()
    attempts = result.models.calls[0].attempts
    assert len(attempts) == 3
    assert attempts[0].target_key != attempts[1].target_key == attempts[2].target_key
    assert [d.attempt for d in result.decisions if d.reference.result == "invalid"] == [2]
    assert result.repairs[0].attempt == 3 and all(d.agrees_with_recorded for d in result.decisions)


async def test_unknown_repair_preserves_failure_and_does_not_invent_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, unknown_repair=True)
    result = await f.read_decisions()
    assert len(result.decisions) == 1 and result.decisions[0].reference.result == "invalid"
    assert result.models.calls[0].attempts[-1].observation_status == "transport_unknown"
    assert result.repairs[0].feedback_status == "verified"
    assert result.assessment == "not_scored"


async def test_rehashed_repair_input_requires_the_exact_fixed_feedback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, unknown_repair=True)
    binding = f.bindings[-1]
    assert binding.input_evidence_id is not None
    row = f.evidence[binding.input_evidence_id]
    doc = ModelInputEnvelopeDocument.model_validate(row.verification_details)
    bundle = json.loads(f.blobs.data[doc.object_key])
    messages = json.loads(base64.b64decode(bundle["messages_b64"]))
    messages[-1]["content"] = "篡改后的修复指令"
    encoded_messages = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
    count = doc.token_count.model_copy(
        update={"messages_checksum": hashlib.sha256(encoded_messages).hexdigest()}
    )
    payload = encode_chat_payload(f.prepared.request, count.target, encoded_messages, count)
    raw = json.dumps(
        {
            "messages_b64": base64.b64encode(encoded_messages).decode(),
            "payload_b64": base64.b64encode(payload).decode(),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    digest = hashlib.sha256(raw).hexdigest()
    doc = doc.model_copy(
        update={
            "token_count": count,
            "payload_checksum": hashlib.sha256(payload).hexdigest(),
            "body_checksum": digest,
            "body_bytes": len(raw),
            "object_key": doc.object_key.rsplit("/", 1)[0] + f"/{digest}.bin",
        }
    )
    row.verification_details = doc.model_dump(mode="json")
    row.checksum = payload_checksum(row.verification_details)
    binding.input_evidence_checksum, binding.input_payload_checksum = (
        row.checksum,
        doc.payload_checksum,
    )
    f.blobs.put_bytes(doc.object_key, raw, media_type="application/octet-stream", checksum=digest)
    with pytest.raises(InvalidMutation, match="feedback"):
        await f.read_decisions()


async def test_validation_manifest_has_a_hard_bound_instead_of_silent_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    original = next(e for e in f.evidence.values() if e.source_kind == KIND)
    for _ in range(64):
        row = copy(original)
        row.id = uuid4()
        f.evidence[row.id] = row
    with pytest.raises(InvalidMutation, match="bound exceeded"):
        await f.read_decisions()


async def test_missing_repair_intent_cannot_be_hidden_by_a_final_valid_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch)
    row = next(e for e in f.evidence.values() if e.source_kind == REPAIR_KIND)
    del f.evidence[row.id]
    with pytest.raises(InvalidMutation, match="repair intent"):
        await f.read_decisions()


async def test_abandoned_unsent_repair_is_distinct_from_the_one_sent_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, renew_repair=True)
    result = await f.read_decisions()
    assert len(result.models.calls[0].attempts) == 3
    assert result.models.calls[0].attempts[1].sent_at is None
    assert sorted(r.feedback_status for r in result.repairs) == ["not_sent", "verified"]
    assert f.posts == 2 and all(d.agrees_with_recorded for d in result.decisions)

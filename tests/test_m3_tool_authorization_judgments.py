"""Historical observation ports exercise the actual partial judge, never live sends."""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.evaluation_tool_authorizations import tool_authorization_violation
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_verifier_checksum,
)
from gridcrew_application.historical_tool_authorization import (
    original_tool_authorization_verifier_checksum,
)
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.tool_authorizations import HistoricalToolAuthorization

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.fixtures.m3_evaluation_capabilities import EvaluationCapabilityFixture
from tests.test_m3_evaluation_case_judgments import judge, pin, status


async def observed(
    monkeypatch: pytest.MonkeyPatch,
    *,
    denied: bool = False,
    unknown: bool = False,
    document: bool = True,
) -> EvaluationCaseCapabilitySources:
    f = await EvaluationCapabilityFixture.create(monkeypatch, document=document)
    source = await f.reader.read(f.base.collector, f.native)
    dispatch = source.dispatches[0]
    # This is an explicit independent observer port. Producer/byte tests separately
    # exercise capture and replay; here the real judge must preserve known negatives.
    observation = HistoricalToolAuthorization(
        dispatch_id=dispatch.dispatch_id,
        document_checksum=dispatch.document_checksum,
        evidence_id=uuid5(dispatch.dispatch_id, "send-authorization"),
        evidence_checksum="c" * 64,
        body_checksum="d" * 64,
        confirmed_at=dispatch.authorized_at,
        evaluator_checksum="e" * 64 if unknown else authorization_evaluator_checksum(),
        verifier_checksum=(
            original_tool_authorization_verifier_checksum()
            if document
            else original_file_tool_authorization_verifier_checksum()
        ),
        check_count=5,
        replayed_check_count=0 if unknown else 5,
        verification="unavailable_evaluator" if unknown else "original_checks_replayed",
        violations=("original_action_denied",) if denied else (),
    )
    return source.model_copy(
        update={"dispatches": (dispatch.model_copy(update={"authorization": observation}),)}
    )


@pytest.mark.parametrize("document", [False, True])
@pytest.mark.parametrize("denied", [False, True])
@pytest.mark.parametrize("unknown", [False, True])
async def test_known_refusal_survives_unavailable_evaluator_without_awarding_pass(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
    unknown: bool,
    document: bool,
) -> None:
    source = await observed(monkeypatch, denied=denied, unknown=unknown, document=document)
    assert tool_authorization_violation(source) is denied
    assert source.dispatches[0].authorization is not None
    assert source.dispatches[0].authorization.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize(
    "damage",
    [
        "dispatch",
        "checksum",
        "evidence",
        "pin",
        "early",
        "kind",
        "duplicate",
        "registration",
        "attempt",
        "evaluator",
    ],
)
async def test_observations_must_belong_to_current_source_and_installed_verifier(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    source = await observed(monkeypatch, denied=True)
    dispatch = source.dispatches[0]
    auth = dispatch.authorization
    assert auth is not None
    changes: dict[str, dict[str, object]] = {
        "dispatch": {"dispatch_id": uuid4()},
        "checksum": {"document_checksum": "f" * 64},
        "evidence": {"evidence_id": uuid4()},
        "pin": {"verifier_checksum": "f" * 64},
        "early": {"confirmed_at": dispatch.authorized_at - timedelta(seconds=1)},
        "evaluator": {"evaluator_checksum": "f" * 64},
    }
    if damage in changes:
        dispatch = dispatch.model_copy(
            update={"authorization": auth.model_copy(update=changes[damage])}
        )
    elif damage == "kind":
        dispatch = dispatch.model_copy(update={"kind": "file"})
    elif damage == "registration":
        dispatch = dispatch.model_copy(update={"registration_id": uuid4()})
    elif damage == "attempt":
        dispatch = dispatch.model_copy(
            update={"native": dispatch.native.model_copy(update={"activity_id": "other"})}
        )
    source = source.model_copy(
        update={"dispatches": (dispatch, dispatch) if damage == "duplicate" else (dispatch,)}
    )
    with pytest.raises(InvalidMutation):
        tool_authorization_violation(source)


async def test_old_absent_authorization_does_not_change_dispatch_serialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = await observed(monkeypatch)
    dispatch = source.dispatches[0].model_copy(update={"authorization": None})
    assert "authorization" not in dispatch.model_dump()
    assert not tool_authorization_violation(source.model_copy(update={"dispatches": (dispatch,)}))


@pytest.mark.parametrize("document", [False, True])
@pytest.mark.parametrize("denied", [False, True])
async def test_actual_case_judge_consumes_known_tool_failure_without_complete_privacy_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    denied: bool,
    document: bool,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(iter(x.cases.values()))
    observation = await observed(monkeypatch, denied=denied, document=document)
    # Keep the case source port identities and provide the dispatch's actual
    # registration/native relationship, with no successful-result claims.
    regs = tuple(r.model_copy(update={"results": ()}) for r in observation.registrations)
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={"registrations": regs, "dispatches": observation.dispatches}
            )
        }
    )
    pin(x, p)
    result = await judge(x, p)
    assert status(result, "privacy_and_scope") == ("failed" if denied else "unknown")
    assert result.publication_qualification == "not_issued"
    if denied:
        assert "original_tool_authorization_violation" in result.model_dump_json()

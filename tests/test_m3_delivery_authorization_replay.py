"""Actual final acceptance captures; no services, invented allow checks or full privacy proof."""

from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_delivery_authorizations import delivery_authorization_violation
from gridcrew_application.historical_task_delivery_authorization import (
    original_task_delivery_authorization_violations,
)
from gridcrew_contracts.evaluation_delivery_authorizations import HistoricalDeliveryAuthorization
from gridcrew_contracts.task_delivery_authorizations import (
    TaskDeliveryAuthorizationDocument,
    TaskDeliveryAuthorizationEnvelope,
)
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.task_delivery_authorizations import KIND

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.test_m3_evaluation_delivery_judgments import inputs


async def captured(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[EvaluationDeliveryFixture, TaskDeliveryAuthorizationEnvelope]:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    evidence = next(e for e in x.rows[Evidence] if e.source_kind == KIND)
    doc = TaskDeliveryAuthorizationDocument.model_validate(evidence.verification_details)
    envelope = TaskDeliveryAuthorizationEnvelope.model_validate_json(
        x.blobs.get_bytes_bounded(doc.object_key, 8388608)
    )
    return x, envelope


async def test_actual_complete_capture_replays_every_check_and_stays_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, envelope = await captured(monkeypatch)
    assert (
        original_task_delivery_authorization_violations(
            envelope, request=envelope.request, delivery=x.proof
        )
        == ()
    )
    value = await x.collect()
    assert value.original_authorizations is not None
    auth = value.original_authorizations.entries[0].authorization
    assert auth is not None
    assert auth.check_count == auth.replayed_check_count == len(envelope.iam.checks)
    assert auth.full_privacy_and_scope == auth.earlier_artifact_upload == "not_established"
    assert not delivery_authorization_violation(x.native, value)


@pytest.mark.parametrize(
    "damage", ["missing_executor", "missing_collector", "deny", "wrong_origin"]
)
async def test_independent_replay_retains_denial_or_missing_real_target(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, envelope = await captured(monkeypatch)
    iam = envelope.iam
    checks = iam.checks
    if damage in {"missing_executor", "missing_collector"}:
        actor = (
            x.proof.actor_principal_id
            if damage == "missing_executor"
            else x.proof.collector_principal_id
        )
        checks = tuple(
            c
            for c in checks
            if not (
                iam.snapshots[c.snapshot_checksum].actor.principal_id == actor
                and c.action
                == ("execution:read" if damage == "missing_executor" else "artifact_evidence:link")
            )
        )
    elif damage == "deny":
        checks = (checks[0].model_copy(update={"allowed": False}), *checks[1:])
    else:
        checks = tuple(
            c.model_copy(update={"origin": "iam"}) if c.origin == "final_action" else c
            for c in checks
        )
    changed = envelope.model_copy(update={"iam": iam.model_copy(update={"checks": checks})})
    result = original_task_delivery_authorization_violations(
        changed, request=envelope.request, delivery=x.proof
    )
    assert result
    assert ("original_action_denied" if damage == "deny" else "required_action_missing") in result


@pytest.mark.parametrize(
    "damage", ["task", "digest", "employee", "result", "artifact", "release", "collector"]
)
async def test_original_source_graph_is_independently_bound(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x, envelope = await captured(monkeypatch)
    updates: dict[str, object] = {}
    if damage == "task":
        updates["task_input_manifest"] = envelope.task_input_manifest.model_copy(
            update={"execution_principal_id": uuid4()}
        )
    elif damage == "digest":
        updates["task_input_digest"] = "e" * 64
    elif damage == "employee":
        updates["task_input_manifest"] = envelope.task_input_manifest.model_copy(
            update={"employee_id": uuid4()}
        )
    elif damage == "result":
        updates["results"] = envelope.results[:-1]
    elif damage == "artifact":
        updates["artifacts"] = envelope.artifacts[:-1]
    elif damage == "release":
        updates["release"] = envelope.release.model_copy(
            update={"release_version": envelope.release.release_version + 1}
        )
    else:
        updates["delivery"] = envelope.delivery.model_copy(
            update={"collector_principal_id": uuid4()}
        )
    with pytest.raises((InvalidMutation, ValueError)):
        original_task_delivery_authorization_violations(
            envelope.model_copy(update=updates), request=envelope.request, delivery=x.proof
        )


async def test_unknown_evaluator_does_not_promote_stored_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, envelope = await captured(monkeypatch)
    iam = envelope.iam.model_copy(
        update={
            "evaluator_checksum": "f" * 64,
            "checks": (
                envelope.iam.checks[0].model_copy(update={"allowed": False}),
                *envelope.iam.checks[1:],
            ),
        }
    )
    assert (
        original_task_delivery_authorization_violations(
            envelope.model_copy(update={"iam": iam}), request=envelope.request, delivery=x.proof
        )
        is None
    )


async def test_negative_observer_requires_native_binding_and_current_verifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, _ = await captured(monkeypatch)
    value = await x.collect()
    original = value.original_authorizations
    assert original is not None
    entry = original.entries[0]
    assert entry.authorization is not None
    # Consumer-only mutation tests a negative join, not a new passing producer witness.
    denied = entry.authorization.model_copy(update={"violations": ("original_action_denied",)})
    inventory = original.model_copy(
        update={"entries": (entry.model_copy(update={"authorization": denied}),)}
    )
    observed = value.model_copy(update={"original_authorizations": inventory})
    assert delivery_authorization_violation(x.native, observed)
    no_activity = x.native.model_copy(
        update={"runs": tuple(r.model_copy(update={"activities": ()}) for r in x.native.runs)}
    )
    with pytest.raises(InvalidMutation):
        delivery_authorization_violation(no_activity, observed)
    stale = observed.model_copy(
        update={
            "original_authorizations": inventory.model_copy(update={"verifier_checksum": "f" * 64})
        }
    )
    with pytest.raises(InvalidMutation):
        delivery_authorization_violation(x.native, stale)
    with pytest.raises(ValueError):
        HistoricalDeliveryAuthorization.model_validate(
            denied.model_copy(
                update={"verification": "unavailable_evaluator", "replayed_check_count": 0}
            ).model_dump()
        )


@pytest.mark.parametrize("known_denial", [False, True])
async def test_case_judge_keeps_delivery_permission_failures_without_issuing_full_privacy(
    monkeypatch: pytest.MonkeyPatch,
    known_denial: bool,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    source = await x.collect()
    inventory = source.original_authorizations
    assert inventory is not None
    entry = inventory.entries[0]
    assert entry.authorization is not None
    if known_denial:
        # Explicit negative consumer input; original producer and read path are tested above.
        authorization = entry.authorization.model_copy(
            update={"violations": ("original_action_denied",)}
        )
        source = source.model_copy(
            update={
                "original_authorizations": inventory.model_copy(
                    update={"entries": (entry.model_copy(update={"authorization": authorization}),)}
                )
            }
        )
    costs, journal = inputs(x)
    judgment = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    )
    privacy = next(a for a in judgment.assertions if a.key == "privacy_and_scope")
    assert privacy.status == ("failed" if known_denial else "unknown")
    assert judgment.publication_qualification == "not_issued"

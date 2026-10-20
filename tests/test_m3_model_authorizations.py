"""Original authorization producer/reader algorithms over explicitly declared software ports."""

import asyncio
import hashlib
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.evaluation_input_rechecks import input_recheck_judgments
from gridcrew_application.historical_model_authorization import original_authorization_violations
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationDocument,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_authorizations import KIND, _key, historical_authorization

from tests.fixtures.m3_model_authorizations import (
    AuthorizationModelFixture,
    authorization_model_fixture,
)


@pytest.mark.parametrize("primary", [True, False])
async def test_actual_send_captures_required_IAM_and_selected_checks_then_reads_original_only(
    monkeypatch: pytest.MonkeyPatch,
    primary: bool,
) -> None:
    f = await authorization_model_fixture(monkeypatch, primary=primary)
    row = next(e for e in f.evidence.values() if e.source_kind == KIND)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    envelope = ModelAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key])
    assert len(envelope.snapshots) == 4
    assert any(c.origin == "selected_policy" for c in envelope.checks)
    assert (
        original_authorization_violations(
            envelope, f.context.request, f.task.requester_principal_id
        )
        == ()
    )
    f.original_rights.revoked = True
    f.reading = True
    before = (len(f.evidence), len(f.audit), f.blobs.writes, len(f.receipts), f.send_checks)
    source = await f.reader.read(f.collector, f.native)
    observation = source.calls[0].attempts[0].authorization
    assert observation is not None and observation.verification == "original_checks_replayed"
    assert observation.replayed_check_count == doc.check_count and not observation.violations
    assert observation.full_privacy_and_scope == "not_established"
    assert input_recheck_judgments(source)[1] == "unknown"
    assert before == (len(f.evidence), len(f.audit), f.blobs.writes, len(f.receipts), f.send_checks)
    public = source.model_dump_json()
    assert "conditions" not in public and "membership_id" not in public
    assert b"software-only-credential" not in f.blobs.data[doc.object_key]


@pytest.mark.parametrize("fault", ["revoke", "change_membership", "expire", "corrupt", "omit"])
async def test_storage_rechecks_deny_or_change_or_expiry_before_sending(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f = AuthorizationModelFixture(monkeypatch)
    binding = await f.capture()
    put = f.blobs.put_bytes

    def storage(key: str, data: bytes, **kwargs: object) -> None:
        put(key, data, **kwargs)  # type: ignore[arg-type]
        if "model-authorizations" in key:
            if fault == "revoke":
                f.original_rights.revoked = True
            elif fault == "change_membership":
                f.original_rights.membership = uuid4()
            elif fault == "expire":
                from datetime import UTC, datetime, timedelta

                f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
            elif fault == "corrupt":
                f.blobs.data[key] += b"wrong"

    monkeypatch.setattr(f.blobs, "put_bytes", storage)
    f.omit_original_checks = fault == "omit"
    if fault == "expire":
        assert (
            await f.journal.begin_send(
                f.claim, expected_target=f.prepared.target, expected_input=binding
            )
            is None
        )
    else:
        with pytest.raises((AuthorizationDenied, InvalidMutation)):
            await f.journal.begin_send(
                f.claim, expected_target=f.prepared.target, expected_input=binding
            )
    assert f.call.state == f.attempt.state == "claimed" and f.attempt.sent_at is None
    assert not any(e.source_kind == KIND for e in f.evidence.values())


@pytest.mark.parametrize("action", ["task:read", "execution:read", "evidence:read"])
async def test_historical_read_still_requires_current_reader_permissions(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    f = await authorization_model_fixture(monkeypatch)
    f.reading = True
    f.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.reader.read(f.collector, f.native)


@pytest.mark.parametrize(
    "fault", ["scope", "target", "request", "fence", "input", "time", "checksum", "body"]
)
async def test_original_evidence_identity_and_raw_bytes_are_required(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f = await authorization_model_fixture(monkeypatch)
    row = next(e for e in f.evidence.values() if e.source_kind == KIND)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    if fault == "scope":
        row.workspace_id = uuid4()
    elif fault == "checksum":
        row.checksum = "0" * 64
    elif fault == "body":
        f.blobs.data[doc.object_key] += b"wrong"
    else:
        changes: dict[str, dict[str, object]] = {
            "target": {"target": doc.target.model_copy(update={"model": "other-model"})},
            "request": {"request_hash": "0" * 64},
            "fence": {"fence": doc.fence + 1},
            "input": {"input_evidence_id": uuid4()},
            "time": {"confirmed_at": doc.confirmed_at.replace(year=2020)},
        }
        row.verification_details = doc.model_copy(update=changes[fault]).model_dump(mode="json")
    f.reading = True
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.reader.read(f.collector, f.native)


@pytest.mark.parametrize("fault", ["deny", "missing", "actor", "workspace", "evaluator"])
async def test_independent_original_replay_detects_self_consistent_faults(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f = await authorization_model_fixture(monkeypatch)
    f.reading = True
    baseline_source = await f.reader.read(f.collector, f.native)
    row = next(e for e in f.evidence.values() if e.source_kind == KIND)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    original = ModelAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key])
    body = original.model_dump(mode="json")
    if fault == "evaluator":
        body["evaluator_checksum"] = "0" * 64
    elif fault == "missing":
        body["checks"] = [c for c in body["checks"] if c["action"] != "model_input:export"]
    elif fault == "workspace":
        for check in body["checks"]:
            if check["action"] == "model_input:export":
                check["workspace_id"] = str(uuid4())
    else:
        for snapshot in body["snapshots"].values():
            if fault == "actor":
                snapshot["actor"]["principal_id"] = str(uuid4())
            else:
                for grant in snapshot["grants"]:
                    grant["effect"] = "deny"
                    from gridcrew_application import policy_checksum

                    grant["checksum"] = policy_checksum(
                        effect="deny", actions=grant["actions"], conditions=grant["conditions"]
                    )
        updated = {old: payload_checksum(value) for old, value in body["snapshots"].items()}
        body["snapshots"] = {updated[k]: v for k, v in body["snapshots"].items()}
        for check in body["checks"]:
            check["snapshot_checksum"] = updated[check["snapshot_checksum"]]
    used = {c["snapshot_checksum"] for c in body["checks"]}
    body["snapshots"] = {k: v for k, v in body["snapshots"].items() if k in used}
    changed = ModelAuthorizationEnvelope.model_validate(body)
    raw = changed.model_dump_json().encode()
    doc = doc.model_copy(
        update={
            "body_checksum": hashlib.sha256(raw).hexdigest(),
            "body_bytes": len(raw),
            "evaluator_checksum": changed.evaluator_checksum,
            "check_count": len(changed.checks),
        }
    )
    doc = doc.model_copy(update={"object_key": _key("test", doc)})
    f.blobs.put_bytes(
        doc.object_key, raw, media_type="application/octet-stream", checksum=doc.body_checksum
    )
    row.verification_details = doc.model_dump(mode="json")
    row.checksum = payload_checksum(row.verification_details)
    assert f.binding is not None
    send = ModelSendSnapshot.model_validate(f.binding.snapshot)
    assert send.authorization is not None
    send = send.model_copy(
        update={
            "authorization": send.authorization.model_copy(
                update={"evidence_checksum": row.checksum}
            )
        }
    )
    f.reading = True
    observed = await historical_authorization(
        f.artifacts,
        f.collector,
        f.blobs,
        f.context.request,
        send,
        f.binding,
        f.task.requester_principal_id,
        "test",
    )
    assert observed is not None
    if fault == "evaluator":
        assert (
            observed.verification == "unavailable_evaluator" and observed.replayed_check_count == 0
        )
    else:
        assert observed.violations and observed.verification == "original_checks_replayed"
        # The same actual independently-produced observation makes the privacy assertion fail.
        source = baseline_source
        call = source.calls[0]
        attempt = call.attempts[0].model_copy(update={"authorization": observed})
        source = source.model_copy(
            update={"calls": (call.model_copy(update={"attempts": (attempt,)}),)}
        )
        assert input_recheck_judgments(source)[1] == "failed"


async def test_capture_is_task_local_and_resets_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AuthorizationModelFixture(monkeypatch)

    async def collect() -> str:
        with capture_authorizations() as capture:
            await asyncio.sleep(0)
            await f.authorize(f, f.context.request, "send")  # type: ignore[arg-type]
        return capture.envelope().model_dump_json()

    one, two = await asyncio.gather(collect(), collect())
    assert one == two
    with pytest.raises(InvalidMutation), capture_authorizations():
        with capture_authorizations():
            pass
    assert await collect() == one


async def test_configured_original_capture_cannot_use_legacy_unprepared_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AuthorizationModelFixture(monkeypatch)
    with pytest.raises(InvalidMutation):
        await f.journal.mark_sending(f.claim)


@pytest.mark.parametrize("fault", ["revoke_current_reader", "evidence_changed"])
async def test_original_read_rechecks_current_authority_and_evidence_after_blob_IO(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f = await authorization_model_fixture(monkeypatch)
    row = next(e for e in f.evidence.values() if e.source_kind == KIND)
    get = f.blobs.get_bytes_bounded

    def read(key: str, max_bytes: int) -> bytes:
        raw = get(key, max_bytes)
        if "model-authorizations" in key:
            if fault == "revoke_current_reader":
                f.denied.add("evidence:read")
            else:
                row.request_id = str(uuid4())
        return raw

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", read)
    f.reading = True
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.reader.read(f.collector, f.native)


async def test_capture_copies_nested_policy_conditions_at_actual_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AuthorizationModelFixture(monkeypatch)
    from gridcrew_application import AuthorizationRequest, ResourceScope

    with capture_authorizations() as capture:
        snapshot, decision = await f.original_authorization.authorize_with_snapshot(
            principal_id=f.collector.principal_id,
            actor_type=f.collector.actor_type,
            authentication_method=f.collector.authentication_method,
            tenant_id=f.collector.tenant_id,
            request=AuthorizationRequest(
                "task:create",
                "task",
                f.task.id,
                ResourceScope(f.task.tenant_id, f.task.organization_id, f.task.workspace_id),
            ),
            source_fingerprint="synthetic",
            correlation_id="synthetic",
            trace_id="synthetic",
        )
    assert snapshot is not None and decision.allowed
    before = capture.envelope().model_dump_json()
    conditions = snapshot.grants[0].conditions
    assert isinstance(conditions, dict)
    conditions["tenant"] = "changed-after-authorization"
    assert capture.envelope().model_dump_json() == before


async def test_legacy_send_wire_has_no_fabricated_original_authorization() -> None:
    from tests.fixtures.m3_model_sending import prepared_exchange

    _, legacy = prepared_exchange()
    body = legacy.model_dump(mode="json")
    assert "authorization" not in body
    assert ModelSendSnapshot.model_validate(body).model_dump(mode="json") == body


async def test_capture_rejects_oversized_policy_inputs_without_private_echo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from gridcrew_application import (
        AuthorizationRequest,
        ResourceAttributes,
        ResourceScope,
        policy_checksum,
    )

    f = AuthorizationModelFixture(monkeypatch)
    load = f.original_rights.load
    marker = "private-condition-" + "x" * 263000

    async def oversized(**kwargs: object):  # type: ignore[no-untyped-def]
        snapshot = await load(**kwargs)
        grant = snapshot.grants[0]
        conditions = {"resource_status": ["active", marker]}
        grant = replace(
            grant,
            conditions=conditions,
            checksum=policy_checksum(
                effect=grant.effect, actions=grant.actions, conditions=conditions
            ),
        )
        return replace(snapshot, grants=(grant,))

    monkeypatch.setattr(f.original_rights, "load", oversized)
    with capture_authorizations() as capture:
        _, decision = await f.original_authorization.authorize(
            principal_id=f.collector.principal_id,
            actor_type=f.collector.actor_type,
            authentication_method=f.collector.authentication_method,
            tenant_id=f.collector.tenant_id,
            request=AuthorizationRequest(
                "task:create", "task", f.task.id, ResourceScope(f.task.tenant_id)
            ),
            resource=ResourceAttributes(status="active"),
            source_fingerprint="synthetic",
            correlation_id="synthetic",
            trace_id="synthetic",
        )
    assert decision.allowed
    with pytest.raises(InvalidMutation) as error:
        capture.envelope()
    assert marker not in str(error.value) and not f.blobs.writes

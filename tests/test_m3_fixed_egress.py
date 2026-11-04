"""Actual send/qualification algorithms over declared SQL, policy, native and storage ports."""

import pytest
from gridcrew_application.evaluation_input_rechecks import input_recheck_judgments
from gridcrew_application.evaluation_model_egress import observe_model_egress
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationDocument,
    ModelAuthorizationEnvelope,
)
from gridcrew_persistence.model_authorizations import KIND

from tests.fixtures.m3_qualified_egress import qualified_egress_fixture


@pytest.mark.parametrize("primary", [True, False])
async def test_real_export_prefix_capture_send_and_independent_read_match_fixed_policies(
    monkeypatch: pytest.MonkeyPatch,
    primary: bool,
) -> None:
    f = await qualified_egress_fixture(monkeypatch, primary=primary)
    row = next(r for r in f.evidence.values() if r.source_kind == KIND)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    envelope = ModelAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key])
    assert envelope.egress is not None and not envelope.egress.revision_prefix
    observed = observe_model_egress(envelope, f.context.request, doc.target, ())
    assert observed is not None and not observed.violations
    f.original_rights.revoked = True
    f.reading = True
    before = (len(f.evidence), len(f.audit), len(f.receipts), f.blobs.writes, f.send_checks)
    source = await f.reader.read(f.collector, f.native)
    authorization = source.calls[0].attempts[0].authorization
    assert authorization is not None and authorization.egress == observed
    assert before == (len(f.evidence), len(f.audit), len(f.receipts), f.blobs.writes, f.send_checks)
    assert input_recheck_judgments(source)[1] == "unknown"
    raw = source.model_dump_json()
    assert "fixed_policies_and_revision_exports_matched" in raw and "permission_policies" not in raw


@pytest.mark.parametrize(
    "fault",
    [
        "release_status",
        "release_body",
        "model_status",
        "model_body",
        "data_status",
        "data_body",
        "workspace",
        "export_set",
        "selected",
        "selected_index",
        "owner",
    ],
)
async def test_independent_egress_rejects_self_consistent_but_wrong_qualification(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f = await qualified_egress_fixture(monkeypatch)
    row = next(r for r in f.evidence.values() if r.source_kind == KIND)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    body = ModelAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key]).model_dump(
        mode="json"
    )
    q = body["egress"]
    if fault == "release_status":
        q["release_status"] = "revoked"
    elif fault == "release_body":
        q["release"]["content"]["responsibilities"].append("extra synthetic responsibility")
    elif fault == "model_status":
        q["model_policy_status"] = "disabled"
    elif fault == "model_body":
        q["model_policy"]["definition"]["max_input_tokens"] = 1
    elif fault == "data_status":
        q["data_scope_policy_status"] = "disabled"
    elif fault == "data_body":
        q["data_scope_policy"]["definition"]["name"] = "different synthetic scope"
    elif fault == "workspace":
        q["workspace_status"] = "archived"
    elif fault == "export_set":
        q["exports"] = []
    elif fault == "owner":
        from uuid import uuid4

        q["task_owner_principal_id"] = str(uuid4())
    elif fault == "selected":
        q["exports"][0]["check_indices"] = [
            i
            for i in q["exports"][0]["check_indices"]
            if body["checks"][i]["origin"] != "selected_policy"
        ]
    else:
        q["exports"][0]["check_indices"] = [2047]
    envelope = ModelAuthorizationEnvelope.model_validate(body)
    observed = observe_model_egress(envelope, f.context.request, doc.target, ())
    assert (
        observed is not None
        and observed.violations
        and observed.verification == "violation_observed"
    )


@pytest.mark.parametrize("profile", ["parameter", "review", "handoff"])
async def test_actual_revision_writers_live_export_and_independent_native_prefix_match(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
) -> None:
    from gridcrew_application.model_egress_capture import revision_authorization_prefix

    from tests.fixtures.m3_model_sending import prepared_exchange
    from tests.fixtures.m3_revision_egress import revision_egress_probe

    p = await revision_egress_probe(monkeypatch, profile)
    assert p.original.request.context.purpose == "evaluation"
    assert p.original.fixture.task.input_manifest["purpose"] == "evaluation"
    original = revision_authorization_prefix(p.live)
    historical = revision_authorization_prefix(p.historical.revisions)
    assert len(original) == 1 and original == historical and original[0].kind == profile
    observation = observe_model_egress(
        p.envelope, p.original.request, prepared_exchange()[0].target, historical
    )
    assert observation is not None and not observation.violations
    assert (
        observation.revision_count == 1
        and observation.export_count == len(p.original.request.input_references) + 1
    )
    damaged = (historical[0].model_copy(update={"values_checksum": "0" * 64}),)
    rejected = observe_model_egress(
        p.envelope, p.original.request, prepared_exchange()[0].target, damaged
    )
    assert rejected is not None and "original_revision_prefix_differs" in rejected.violations


async def test_default_sender_rejects_IAM_only_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    from gridcrew_application import InvalidMutation
    from gridcrew_persistence.model_authorizations import KIND

    from tests.fixtures.m3_model_authorizations import AuthorizationModelFixture

    f = AuthorizationModelFixture(monkeypatch)
    f.authorizations._require_qualification = True
    binding = await f.capture()
    with pytest.raises(InvalidMutation, match="fixed policy"):
        await f.journal.begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=binding
        )
    assert f.attempt.sent_at is None and not any(e.source_kind == KIND for e in f.evidence.values())


@pytest.mark.parametrize("fault", ["disable_data_policy", "replace_permission", "change_owner"])
async def test_policy_or_owner_change_during_storage_cannot_send(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from uuid import uuid4

    from gridcrew_application import AuthorizationDenied, InvalidMutation

    from tests.fixtures.m3_qualified_egress import QualifiedEgressFixture

    f = QualifiedEgressFixture(monkeypatch)
    # The actual capture preparer uses this fixture's current request.
    f.call.request_body = f.context.request.model_dump(mode="json")
    f.call.call_key = f.context.request.call_key
    f.call.request_hash = f.context.request.request_hash
    from dataclasses import replace

    f.prepared = replace(
        f.prepared,
        request=f.context.request,
        token_count=f.prepared.token_count.model_copy(
            update={"request_hash": f.context.request.request_hash}
        ),
    )
    f.counter_template = f.prepared.token_count
    binding = await f.capture()
    put = f.blobs.put_bytes

    def storage(key: str, raw: bytes, **kwargs: object) -> None:
        put(key, raw, **kwargs)  # type: ignore[arg-type]
        if "model-authorizations" in key:
            if fault == "disable_data_policy":
                f.export_store.policy_status = "disabled"
            elif fault == "replace_permission":
                f.export_store.permission_row.actions = ["artifact:read"]
            else:
                f.task.owner_principal_id = uuid4()

    monkeypatch.setattr(f.blobs, "put_bytes", storage)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.journal.begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=binding
        )
    assert f.attempt.sent_at is None and not any(e.source_kind == KIND for e in f.evidence.values())


@pytest.mark.parametrize("profile", ["parameter", "review", "handoff"])
@pytest.mark.parametrize("fault", ["human_action", "revision_export", "captured_submitter"])
async def test_original_revision_permission_and_export_must_match_the_actual_prefix(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    fault: str,
) -> None:
    from uuid import uuid4

    from gridcrew_application.model_egress_capture import revision_authorization_prefix

    from tests.fixtures.m3_model_sending import prepared_exchange
    from tests.fixtures.m3_revision_egress import revision_egress_probe

    p = await revision_egress_probe(monkeypatch, profile)
    body = p.envelope.model_dump(mode="json")
    if fault == "human_action":
        action = "approval:decide" if profile == "review" else "task:provide_input"
        for check in body["checks"]:
            if check["action"] == action:
                check["action"] = "task:read"
    elif fault == "revision_export":
        body["egress"]["exports"][-1]["resource_id"] = str(uuid4())
    else:
        body["egress"]["revision_prefix"][0]["submitted_by"] = str(uuid4())
    envelope = ModelAuthorizationEnvelope.model_validate(body)
    observed = observe_model_egress(
        envelope,
        p.original.request,
        prepared_exchange()[0].target,
        revision_authorization_prefix(p.historical.revisions),
    )
    expected = {
        "human_action": "original_human_permission_missing",
        "revision_export": "export_set_differs",
        "captured_submitter": "original_revision_prefix_differs",
    }[fault]
    assert observed is not None and expected in observed.violations


async def test_known_fixed_policy_violation_reaches_case_privacy_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await qualified_egress_fixture(monkeypatch)
    f.reading = True
    source = await f.reader.read(f.collector, f.native)
    row = next(r for r in f.evidence.values() if r.source_kind == KIND)
    doc = ModelAuthorizationDocument.model_validate(row.verification_details)
    body = ModelAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key]).model_dump(
        mode="json"
    )
    body["egress"]["workspace_status"] = "archived"
    observed = observe_model_egress(
        ModelAuthorizationEnvelope.model_validate(body), f.context.request, doc.target, ()
    )
    assert observed is not None and observed.violations
    call = source.calls[0]
    attempt = call.attempts[0]
    authorization = attempt.authorization
    assert authorization is not None
    attempt = attempt.model_copy(
        update={"authorization": authorization.model_copy(update={"egress": observed})}
    )
    source = source.model_copy(
        update={"calls": (call.model_copy(update={"attempts": (attempt,)}),)}
    )
    assert input_recheck_judgments(source)[1] == "failed"

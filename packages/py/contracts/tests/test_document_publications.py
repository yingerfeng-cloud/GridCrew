"""Operation identity, parameter shape and diagnostic read catalog checks."""

from datetime import timedelta

import pytest
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationIntent,
)
from gridcrew_tool_gateway.agent_contracts import platform_agent_contracts

from tests.fixtures.m3_publications import PublicationCase


@pytest.fixture
async def case(monkeypatch: pytest.MonkeyPatch) -> PublicationCase:
    return await PublicationCase.create(monkeypatch, "http://127.0.0.1:18329")


def test_stable_operation_conflicts_on_changed_parameters_target_or_expiry(
    case: PublicationCase,
) -> None:
    original = case.intent
    changed = [
        original.model_copy(
            update={
                "parameters": original.parameters.model_copy(
                    update={"publication_key": "another.result"}
                )
            }
        ),
        original.model_copy(update={"target_checksum": "0" * 64}),
        original.model_copy(update={"expires_at": original.expires_at + timedelta(seconds=1)}),
    ]
    assert all(
        c.operation_id == original.operation_id and c.checksum != original.checksum for c in changed
    )
    assert original.model_copy(update={"input_revision": 2}).operation_id != original.operation_id
    assert (
        original.model_copy(update={"step_key": "next.publish"}).operation_id
        != original.operation_id
    )


@pytest.mark.parametrize("field", ["approved", "run_id", "attempt", "url", "secret"])
def test_caller_cannot_add_authority_or_random_attempt_keys(
    case: PublicationCase, field: str
) -> None:
    value = case.intent.model_dump(mode="json")
    value[field] = "forbidden"
    with pytest.raises(ValueError):
        DocumentPublicationIntent.model_validate(value)


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:18329",
        "https://127.0.0.1:18329",
        "http://192.168.1.1:18329",
        "http://127.0.0.1:18329/path",
    ],
)
def test_publication_target_has_no_arbitrary_egress(case: PublicationCase, origin: str) -> None:
    with pytest.raises(ValueError):
        PublicationTarget("test.publish", case.authority.permit.target.scope, origin)


async def test_missing_real_approval_is_blocked_before_artifact_or_network_io(
    case: PublicationCase,
) -> None:
    from gridcrew_tool_gateway.document_publications import PublicationRejected

    with pytest.raises(PublicationRejected, match="actual_approval_required"):
        await case.gateway.publish(case.subject, case.intent)
    case.artifacts.download_bounded.assert_not_awaited()


def test_optional_write_binding_is_not_prematurely_enabled() -> None:
    # Preserve the diagnostic read subset; Task factories use deployed_agent_contracts.
    assert all(
        c.binding.binding_id != PUBLICATION_TOOL_BINDING and c.effect == "read"
        for c in platform_agent_contracts()
    )


@pytest.mark.parametrize("seconds", [31, 60])
def test_publication_http_deadline_cannot_exceed_frozen_thirty_seconds(
    case: PublicationCase, seconds: int
) -> None:
    target = case.authority.permit.target
    with pytest.raises(ValueError):
        PublicationTarget(
            target.target_key, target.scope, target.origin, target.credential_ref, seconds
        )

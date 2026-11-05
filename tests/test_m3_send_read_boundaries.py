"""Real send journal and authorization capture, with declared SQL/read-proof ports.

The expensive fresh source/Release proof must follow both asynchronous reads.
Permission, target, policy and lease changes must still prevent a persisted send.
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationDocument,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_persistence.model_authorizations import KIND
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_task_usage_ports import ModelTaskUsageProof
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_authorizations import AuthorizationModelFixture


class ReadProof:
    """One asynchronous read boundary; never a model, tool or settlement double."""

    def __init__(self, hook: Callable[[], Awaitable[None]]) -> None:
        self.hook = hook
        self.calls = 0

    async def verify_sending(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
    ) -> None:
        self.calls += 1
        await self.hook()


def journal(
    f: AuthorizationModelFixture, proof: ReadProof | None, *, archive: bool
) -> SqlModelCallJournal:
    return SqlModelCallJournal(
        cast(async_sessionmaker[AsyncSession], f),
        f,
        inputs=f.inputs,
        authorizations=f.authorizations if archive else None,
        usage_limits=cast(ModelTaskUsageProof, proof) if proof is not None else None,
    )


@pytest.mark.parametrize("archive", [True, False])
@pytest.mark.parametrize("read_proof", [True, False])
async def test_adjacent_reads_share_fresh_proof_and_preserve_exact_archival(
    monkeypatch: pytest.MonkeyPatch, archive: bool, read_proof: bool
) -> None:
    f = AuthorizationModelFixture(monkeypatch)
    binding = await f.capture()

    async def read() -> None:
        assert f.call.state == "claimed" and f.attempt.sent_at is None
        assert not any(e.source_kind == KIND for e in f.evidence.values())

    proof = ReadProof(read) if read_proof else None
    sent = await journal(f, proof, archive=archive).begin_send(
        f.claim, expected_target=f.prepared.target, expected_input=binding
    )
    assert sent is not None and f.call.state == "sending"
    assert sent.target == f.prepared.target and sent.request_hash == f.call.request_hash
    # This is a read-amplification budget, independent of wall-clock timing.
    # Enabling a second read proof must not add a full source/Release traversal.
    assert f.send_checks == (3 if archive else 2)
    if proof is not None:
        assert proof.calls == 1
    if archive:
        row = next(e for e in f.evidence.values() if e.source_kind == KIND)
        doc = ModelAuthorizationDocument.model_validate(row.verification_details)
        envelope = ModelAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key])
        from gridcrew_application.historical_model_authorization import (
            original_authorization_violations,
        )

        assert not original_authorization_violations(
            envelope, f.context.request, f.task.requester_principal_id
        )
        assert sent.authorization is not None
        assert sent.authorization.evidence_checksum == row.checksum
    else:
        assert sent.authorization is None


@pytest.mark.parametrize("archive", [True, False])
@pytest.mark.parametrize("fault", ["revoke", "target", "policy", "expire"])
async def test_changes_during_last_read_prevent_send(
    monkeypatch: pytest.MonkeyPatch, archive: bool, fault: str
) -> None:
    f = AuthorizationModelFixture(monkeypatch)
    f.grant = replace(f.grant, model_policy_definition=ModelPolicyDefinition(name="Read boundary"))
    binding = await f.capture()

    async def read() -> None:
        if fault == "revoke":
            f.original_rights.revoked = True
        elif fault == "target":
            f.grant = replace(f.grant, verified_targets=())
        elif fault == "policy":
            assert f.grant.model_policy_definition is not None
            f.grant = replace(
                f.grant,
                model_policy_definition=f.grant.model_policy_definition.model_copy(
                    update={"name": "Changed during read"}
                ),
            )
        else:
            f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)

    proof = ReadProof(read)
    sender = journal(f, proof, archive=archive)
    if fault == "expire":
        assert (
            await sender.begin_send(
                f.claim, expected_target=f.prepared.target, expected_input=binding
            )
            is None
        )
    else:
        with pytest.raises((AuthorizationDenied, InvalidMutation)):
            await sender.begin_send(
                f.claim, expected_target=f.prepared.target, expected_input=binding
            )
    assert proof.calls == 1
    assert f.call.state == f.attempt.state == "claimed" and f.attempt.sent_at is None
    assert not any(e.source_kind == KIND for e in f.evidence.values())


async def test_final_capture_still_rejects_membership_change_during_archival(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AuthorizationModelFixture(monkeypatch)
    binding = await f.capture()
    put = f.blobs.put_bytes

    def storage(key: str, data: bytes, **kwargs: object) -> None:
        put(key, data, **kwargs)  # type: ignore[arg-type]
        if "model-authorizations" in key:
            f.original_rights.membership = uuid4()

    monkeypatch.setattr(f.blobs, "put_bytes", storage)

    async def read() -> None:
        pass

    with pytest.raises(InvalidMutation):
        await journal(f, ReadProof(read), archive=True).begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=binding
        )
    assert f.call.state == f.attempt.state == "claimed" and f.attempt.sent_at is None
    assert not any(e.source_kind == KIND for e in f.evidence.values())

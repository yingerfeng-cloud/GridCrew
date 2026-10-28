"""Preflight ordering with SQL/artifact/runtime doubles; not live authorization proof."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Literal, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    InvalidMutation,
)
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_execution import ModelNativeSendWindow
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain import ActorType
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_call_models import ModelCall
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_model_sending import software_native_window


class Fixture:
    def __init__(self) -> None:
        value = inputs().model_copy(update={"deadline": datetime.now(UTC) + timedelta(seconds=60)})
        self.request = ModelCallRequest(
            **value.model_dump(),
            call_key=model_call_key(value),
            request_hash=model_request_hash(value),
            budget_reservation_id=uuid4(),
        )
        scope = value.context.scope
        actor = ActorContext(
            value.context.actor_principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            scope.tenant_id,
            uuid4(),
            correlation_id="unit",
            trace_id="a" * 32,
        )
        self.policy = ModelPolicyDefinition(name="software fixed policy")
        self.grant = BudgetGrant(
            actor,
            tuple(uuid4() for _ in range(4)),
            scope.organization_id,
            scope.workspace_id,
            ("unit-policy:1",),
            6,
            (self.policy.primary_target, self.policy.fallback_target),
            value.policy,
            self.policy,
        )
        self.operation = SimpleNamespace(
            operation_id=uuid4(),
            tenant_id=scope.tenant_id,
            task_id=value.context.owner_id,
            request_hash=self.request.request_hash,
        )
        self.task = SimpleNamespace(
            id=value.context.owner_id,
            tenant_id=scope.tenant_id,
            employee_release_id=value.context.release.object_id,
        )
        self.release = SimpleNamespace(
            checksum=value.context.release.checksum, release_version=value.context.release.version
        )
        self.rows: Iterator[object] = iter((self.operation, self.task, self.release))
        self.events: list[str] = []
        self.deny_live = self.deny_export = self.deny_target = False
        self.checksum = value.input_references[0].checksum
        self.authority = SqlModelCallAuthority(
            cast(SqlTaskModelBudgetAdmission, self),
            cast(ArtifactService, self),
            self,
            self,
            self,
            self,
            (value.output_contract,),
        )

    async def scalar(self, _: object) -> object:
        return next(self.rows)

    async def get(self, *_: object) -> SimpleNamespace:
        return SimpleNamespace(current_generation=1)

    async def verify_operation(self, *_: object) -> BudgetGrant:
        self.events.append("budget")
        return self.grant

    async def verify_current_execution(self, *_: object) -> ModelNativeSendWindow:
        self.events.append("execution")
        if self.deny_live:
            raise AuthorizationDenied("closed or stale execution")
        return software_native_window(self.request)

    async def download(self, *_: object) -> ArtifactDownload:
        self.events.append("artifact")
        return ArtifactDownload("synthetic.txt", "text/plain", self.checksum, 4, b"test")

    async def verify_export(self, *_: object) -> None:
        self.events.append("export")
        if self.deny_export:
            raise AuthorizationDenied("not approved for model egress")

    async def verify_targets(self, *_: object) -> tuple[ModelTargetDescriptor, ...]:
        self.events.append("target")
        if self.deny_target:
            raise AuthorizationDenied("target or price unverified")
        return ()

    async def verify_observation(self, *_: object) -> BudgetGrant:
        self.events.append("observation")
        return self.grant

    async def verify_retry(self, *_: object) -> None:
        self.events.append("retry-proof")

    async def verify_sending_day(self, *_: object) -> None:
        self.events.append("calendar")


async def test_all_proofs_are_required_in_order_before_sending() -> None:
    f = Fixture()
    grant = await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
    assert grant.native_send_window is not None
    assert replace(grant, native_send_window=None) == f.grant
    assert f.events == ["budget", "execution", "artifact", "export", "target", "calendar"]


@pytest.mark.parametrize("stage", ["register", "claim", "send", "retry", "reuse"])
async def test_revised_input_requires_current_proof_before_target_and_send(
    stage: Literal["register", "claim", "send", "retry", "reuse"],
) -> None:
    f = Fixture()
    f.request = f.request.model_copy(
        update={
            "context": f.request.context.model_copy(
                update={"input_revision": 2, "logical_step": "input-plan-2"}
            )
        }
    )
    f.request = f.request.model_copy(
        update={
            "call_key": model_call_key(f.request),
            "request_hash": model_request_hash(f.request),
        }
    )
    f.operation.request_hash = f.request.request_hash
    with pytest.raises(InvalidMutation, match="revision proof"):
        await f.authority.authorize(cast(AsyncSession, f), f.request, stage)
    assert f.events == ["budget", "execution", "artifact", "export"]


@pytest.mark.parametrize(
    "proof,last", [("deny_live", "execution"), ("deny_export", "export"), ("deny_target", "target")]
)
async def test_failed_proof_never_reaches_the_next_stage(proof: str, last: str) -> None:
    f = Fixture()
    setattr(f, proof, True)
    with pytest.raises(AuthorizationDenied):
        await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
    assert f.events[-1] == last


async def test_changed_artifact_checksum_stops_before_export_or_target() -> None:
    f = Fixture()
    f.checksum = "f" * 64
    with pytest.raises(InvalidMutation, match="artifact version"):
        await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
    assert f.events == ["budget", "execution", "artifact"]


async def test_unregistered_output_contract_stops_before_input_reads() -> None:
    f = Fixture()
    f.request = f.request.model_copy(
        update={
            "output_contract": f.request.output_contract.model_copy(update={"checksum": "f" * 64})
        }
    )
    with pytest.raises(InvalidMutation, match="output contract"):
        await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
    assert f.events == ["budget"]


async def test_token_caps_are_checked_against_fixed_policy() -> None:
    f = Fixture()
    f.request = f.request.model_copy(update={"max_input_tokens": 8001})
    with pytest.raises(InvalidMutation, match="token caps"):
        await f.authority.authorize(cast(AsyncSession, f), f.request, "send")
    assert f.events == ["budget"]


async def test_late_observation_does_not_reuse_task_execution_permission() -> None:
    f = Fixture()
    f.deny_live = True
    receipt = ModelCallReceipt.model_validate(
        {
            "call_key": f.request.call_key,
            "request_hash": f.request.request_hash,
            "attempt": 1,
            "outcome": "unknown",
            "provider_key": "synthetic.provider",
            "requested_target": "synthetic.target",
            "usage": {},
            "cost": {"status": "unknown"},
            "error": {"category": "outcome_unknown", "reason_code": "receipt.unavailable"},
        }
    )
    await f.authority.authorize(cast(AsyncSession, f), f.request, "receipt", receipt)
    assert f.events == ["observation"]


def sent_call(f: Fixture, state: str = "received") -> ModelCall:
    r = f.request
    return ModelCall(
        id=uuid4(),
        tenant_id=r.context.scope.tenant_id,
        operation_id=f.operation.operation_id,
        call_key=r.call_key,
        request_hash=r.request_hash,
        request_body=r.model_dump(mode="json"),
        deadline=r.deadline,
        budget_reservation_id=r.budget_reservation_id,
        state=state,
    )


@pytest.mark.parametrize("state", ["sending", "unknown", "received"])
async def test_current_reuse_authority_never_needs_new_send_credentials_or_quotes(
    state: str,
) -> None:
    f = Fixture()
    f.rows = iter((f.operation, f.task, f.release, sent_call(f, state)))
    f.deny_target = True
    grant = await f.authority.authorize(cast(AsyncSession, f), f.request, "reuse")
    assert grant.verified_targets == ()
    assert f.events == ["budget", "execution", "artifact", "export"]


@pytest.mark.parametrize("state", ["registered", "claimed", "absent", "changed"])
async def test_reuse_cannot_authorize_an_unsent_missing_or_different_request(state: str) -> None:
    f = Fixture()
    call = None if state == "absent" else sent_call(f, state)
    if state == "changed":
        assert call is not None
        call.state = "received"
        call.request_hash = "f" * 64
    f.rows = iter((f.operation, f.task, f.release, call))
    with pytest.raises(InvalidMutation):
        await f.authority.authorize(cast(AsyncSession, f), f.request, "reuse")
    assert "target" not in f.events


@pytest.mark.parametrize("denial", ["deny_live", "deny_export"])
async def test_reuse_still_requires_current_native_and_input_permissions(denial: str) -> None:
    f = Fixture()
    f.rows = iter((f.operation, f.task, f.release, sent_call(f)))
    setattr(f, denial, True)
    with pytest.raises(AuthorizationDenied):
        await f.authority.authorize(cast(AsyncSession, f), f.request, "reuse")
    assert "target" not in f.events

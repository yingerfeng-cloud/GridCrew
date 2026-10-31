"""SQL/input/policy doubles with the real message composer; no real key, counter or provider."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Self, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    InvalidMutation,
)
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim, ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_call_models import ModelCall, ModelCallAttempt
from gridcrew_persistence.model_send_preparation import SqlModelSendPreparer
from gridcrew_persistence.models import EmployeeRelease
from gridcrew_persistence.task_input_revisions import ModelInputRevisionReader
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_messages import MessageFixture
from tests.fixtures.m3_task_input_revisions import InputRevisionFixture
from tests.fixtures.m3_trusted_governance import pin_autonomy


class Harness:
    def __init__(self, mode: str = "valid", *, usage_based: bool = False) -> None:
        self.mode, self.messages = mode, MessageFixture()
        pin_autonomy(self.messages)
        self.messages.rebind()
        self.request = self.messages.request
        self.events: list[str] = []
        self.depth = 0
        settings = ModelGatewaySettings(
            paid_calls_authorized=True,
            egress_mode="synthetic_non_sensitive",
            calls_enabled=True,
            bailian_api_key=SecretStr("software-primary-key"),
            ark_api_key=SecretStr("software-backup-key"),
            bailian_price_version="bailian-cn-flash-reference-20261012-v1",
            ark_price_version="ark-cn-lite-standard-reference-20261012-v1",
        )
        self.inventory = ModelTargetInventory(settings, self.request.context.scope.tenant_id)
        self.target = ModelTargetDescriptor.model_validate(
            self.inventory.descriptor_data("bailian.cn.flash.20260715")
        )
        self.call = ModelCall(
            id=uuid4(),
            tenant_id=self.request.context.scope.tenant_id,
            operation_id=model_operation_id(self.request),
            call_key=self.request.call_key,
            request_hash=self.request.request_hash,
            request_body=self.request.model_dump(mode="json"),
            budget_reservation_id=self.request.budget_reservation_id,
            deadline=self.request.deadline,
            state="claimed",
            fence=1,
            attempt_count=1,
        )
        self.attempt = ModelCallAttempt(
            tenant_id=self.call.tenant_id,
            call_id=self.call.id,
            number=1,
            fence=1,
            claim_handle=uuid4(),
            lease_until=datetime.now(UTC) + timedelta(seconds=30),
            target_key=self.target.target_key,
            state="claimed",
            owner_principal_id=self.request.context.actor_principal_id,
        )
        self.claim = ModelAttemptClaim(
            self.call.tenant_id,
            self.call.id,
            1,
            1,
            self.attempt.claim_handle,
            self.attempt.lease_until,
        )
        self.release = EmployeeRelease(
            id=self.request.context.release.object_id,
            tenant_id=self.call.tenant_id,
            source_kind="assembly",
            status="executable",
            release_version=self.messages.release.release_version,
            checksum=self.request.context.release.checksum,
            snapshot=self.messages.release.model_dump(mode="json"),
        )
        self.grant = BudgetGrant(
            ActorContext(
                self.request.context.actor_principal_id,
                ActorType.SERVICE,
                AuthenticationMethod.TRUSTED_SYSTEM,
                self.call.tenant_id,
                uuid4(),
                correlation_id="software",
                trace_id="a" * 32,
            ),
            tuple(uuid4() for _ in range(4)),
            self.request.context.scope.organization_id,
            self.request.context.scope.workspace_id,
            (),
            allowed_model_targets=(self.target.target_key,),
            verified_targets=(self.target,),
            model_policy_definition=ModelPolicyDefinition(
                name="synthetic fixed policy",
                input_verification="observed_usage_reference_v2" if usage_based else None,
            ),
        )
        self.preparer = SqlModelSendPreparer(
            cast(async_sessionmaker[AsyncSession], self),
            self,
            cast(ArtifactService, self),
            self,
            cast(RuntimePolicyService, self),
            self.inventory,
            self.messages.composer,
            self,
        )

    def __call__(self) -> Self:
        return self

    def begin(self) -> Self:
        return self

    async def __aenter__(self) -> Self:
        self.depth += 1
        return self

    async def __aexit__(self, *_: object) -> None:
        self.depth -= 1

    async def scalar(self, statement: Any) -> object:
        entity = statement.column_descriptions[0]["entity"]
        return self.call if entity is ModelCall else self.release

    async def get(self, entity: Any, _identity: object) -> object:
        assert entity is ModelCallAttempt
        return self.attempt

    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: str,
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant:
        assert cast(object, session) is self and receipt is None
        assert request == self.request and stage == "claim"
        self.events.append("authority")
        if self.mode == "authority_denied":
            raise AuthorizationDenied("runtime/egress/target proof denied")
        return self.grant

    async def get_object(self, _subject: object, kind: object, *_: object) -> SimpleNamespace:
        if kind == "prompt":
            self.events.append("prompt_read")
        if self.mode == "prompt_denied":
            raise AuthorizationDenied("prompt read denied")
        return SimpleNamespace(status="disabled" if self.mode == "prompt_disabled" else "active")

    async def get_version(
        self, _subject: object, kind: object, *_: object
    ) -> RuntimePolicyVersionRecord:
        if kind == "autonomy_policy":
            assert self.messages.autonomy_policy is not None
            return self.messages.autonomy_policy
        return self.messages.prompt

    async def download(self, _subject: object, identity: object, _version: int) -> ArtifactDownload:
        self.events.append("artifact")
        for ref, source in zip(self.messages.references, self.messages.sources, strict=True):
            if ref.artifact_id == identity:
                return source
        raise AssertionError("unknown structural artifact")

    async def verify_export(self, *_: object) -> None:
        self.events.append("export")
        if self.mode == "export_denied":
            raise AuthorizationDenied("current export denied")

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages: bytes,
    ) -> ModelInputTokenCount:
        assert self.depth == 0
        self.events.append("local_count")
        if self.mode == "counter_missing":
            raise ValueError("private message must not echo")
        result = ModelInputTokenCount(
            request_hash=model_request_hash(request),
            target=target,
            messages_checksum=hashlib.sha256(messages).hexdigest(),
            tokenizer_profile="software.counter-double.v1",
            tokenizer_profile_checksum="c" * 64,
            input_token_upper_bound=500,
            includes_chat_framing=True,
        )
        changes: dict[str, object] = {
            "wrong_count_request": {"request_hash": "f" * 64},
            "wrong_count_messages": {"messages_checksum": "f" * 64},
            "wrong_count_target": {
                "target": target.model_copy(update={"credential_binding_id": uuid4()})
            },
            "count_exceeded": {"input_token_upper_bound": request.max_input_tokens + 1},
        }
        if self.mode in changes:
            return result.model_copy(update=cast(dict[str, Any], changes[self.mode]))
        return result


async def test_real_composer_and_bound_counter_result_reach_private_prepared_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness()
    original = ModelTargetInventory.resolve_credential

    def resolve(inventory: ModelTargetInventory, *args: Any) -> SecretStr:
        f.events.append("credential_reference")
        return original(inventory, *args)

    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", resolve)
    prepared = await f.preparer.prepare(f.request, f.claim)
    assert prepared.request == f.request and prepared.target == f.target
    assert prepared.messages_json == f.messages.compose()
    assert (
        prepared.token_count.messages_checksum == hashlib.sha256(prepared.messages_json).hexdigest()
    )
    assert f.events == [
        "authority",
        "prompt_read",
        "artifact",
        "export",
        "artifact",
        "export",
        "local_count",
        "credential_reference",
    ]
    assert prepared.credential is f.inventory._settings.bailian_api_key
    assert f.call.state == "claimed" and f.attempt.sent_at is None
    assert "private-filename" not in prepared.messages_json.decode()


async def test_fallback_is_composed_and_counted_for_its_exact_model_and_credential() -> None:
    f = Harness()
    backup = ModelTargetDescriptor.model_validate(f.inventory.descriptor_data("ark.cn.lite.260915"))
    f.attempt.target_key = backup.target_key
    f.grant = replace(
        f.grant, allowed_model_targets=(backup.target_key,), verified_targets=(backup,)
    )
    prepared = await f.preparer.prepare(f.request, f.claim)
    assert prepared.target == prepared.token_count.target == backup
    assert prepared.credential is f.inventory._settings.ark_api_key
    assert prepared.token_count.includes_chat_framing
    assert prepared.request.budget_reservation_id == f.request.budget_reservation_id
    assert f.call.state == "claimed" and f.attempt.sent_at is None


async def test_missing_revised_input_proof_precedes_secret_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness()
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
    f.call.request_body = f.request.model_dump(mode="json")
    f.call.call_key, f.call.request_hash = f.request.call_key, f.request.request_hash
    f.call.operation_id = model_operation_id(f.request)

    def forbidden(*_: object) -> SecretStr:
        raise AssertionError("unproved revised inputs must not resolve credentials")

    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", forbidden)
    with pytest.raises(InvalidMutation, match="revision proof"):
        await f.preparer.prepare(f.request, f.claim)
    assert "local_count" not in f.events
    assert f.call.state == "claimed" and f.attempt.sent_at is None


async def test_accepted_revision_values_reach_private_send_and_exact_message_counter() -> None:
    from unittest.mock import AsyncMock

    source = await InputRevisionFixture().initialize()
    facts = await source.reader.read(
        cast(AsyncSession, source), source.execution_subject, source.inputs
    )
    assert facts is not None
    f = Harness()
    f.messages = source.d.m
    f.messages.autonomy_policy = source.d.policy
    f.request = ModelCallRequest(
        **source.inputs.model_dump(),
        call_key=model_call_key(source.inputs),
        request_hash=model_request_hash(source.inputs),
        budget_reservation_id=f.request.budget_reservation_id,
    )
    f.call.call_key, f.call.request_hash = f.request.call_key, f.request.request_hash
    f.call.operation_id = model_operation_id(f.request)
    f.call.deadline, f.call.request_body = f.request.deadline, f.request.model_dump(mode="json")
    f.release = source.rows[EmployeeRelease][0]
    f.grant = replace(
        f.grant,
        context=replace(f.grant.context, principal_id=source.execution_subject.principal_id),
        organization_id=f.request.context.scope.organization_id,
        workspace_id=f.request.context.scope.workspace_id,
    )
    # Read/authority ports are explicit doubles here; facts came from the actual reader
    # above. This checks their passage through real send composition and local counting.
    reader = AsyncMock(return_value=facts)
    f.preparer._revisions = cast(ModelInputRevisionReader, SimpleNamespace(read=reader))
    f.preparer._composer = f.messages.composer
    prepared = await f.preparer.prepare(f.request, f.claim)
    assert prepared.request.context.input_revision == 2
    assert (
        prepared.token_count.messages_checksum == hashlib.sha256(prepared.messages_json).hexdigest()
    )
    assert str(source.revision.id).encode() in prepared.messages_json
    assert prepared.messages_json != f.messages.compose()
    reader.assert_awaited_once()
    assert f.events.count("local_count") == 1
    assert f.call.state == "claimed" and f.attempt.sent_at is None


@pytest.mark.parametrize(
    "mode",
    [
        "authority_denied",
        "prompt_denied",
        "prompt_disabled",
        "export_denied",
        "counter_missing",
        "wrong_count_request",
        "wrong_count_messages",
        "wrong_count_target",
        "count_exceeded",
    ],
)
async def test_preparation_failure_never_resolves_secret_or_marks_sending(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    f = Harness(mode)

    def forbidden(*_: object) -> SecretStr:
        raise AssertionError("failed preparation must not resolve a secret")

    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", forbidden)
    with pytest.raises((InvalidMutation, AuthorizationDenied)) as caught:
        await f.preparer.prepare(f.request, f.claim)
    assert "private message" not in str(caught.value)
    assert f.call.state == "claimed" and f.attempt.sent_at is None


@pytest.mark.parametrize(
    "mode",
    [
        "tenant",
        "fence",
        "expired",
        "already_sending",
        "request",
        "target_snapshot",
        "release_checksum",
    ],
)
async def test_actual_claim_target_or_release_drift_fails_before_count_or_credentials(
    mode: str,
) -> None:
    f = Harness()
    claim = f.claim
    if mode == "tenant":
        claim = replace(claim, tenant_id=uuid4())
    elif mode == "fence":
        claim = replace(claim, fence=2)
    elif mode == "expired":
        f.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    elif mode == "already_sending":
        f.call.state = "sending"
        f.attempt.sent_at = datetime.now(UTC)
    elif mode == "request":
        f.call.request_hash = "f" * 64
    elif mode == "target_snapshot":
        f.grant = replace(
            f.grant,
            verified_targets=(f.target.model_copy(update={"credential_binding_id": uuid4()}),),
        )
    else:
        f.release.checksum = "f" * 64
    with pytest.raises(InvalidMutation):
        await f.preparer.prepare(f.request, claim)
    assert "local_count" not in f.events


@pytest.mark.parametrize("change", ["disabled", "replaced"])
async def test_autonomy_is_rechecked_after_send_artifact_io(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = Harness()
    download = f.download
    changed = False

    async def read(*args: Any) -> ArtifactDownload:
        nonlocal changed
        result = await download(*args)
        changed = True
        if change == "replaced":
            assert f.messages.autonomy_policy is not None
            p = f.messages.autonomy_policy.snapshot
            p = p.model_copy(
                update={"definition": p.definition.model_copy(update={"name": "replaced"})}
            )
            f.messages.autonomy_policy = RuntimePolicyVersionRecord(
                p, payload_checksum(p.model_dump(mode="json"))
            )
        return result

    async def parent(_subject: object, kind: object, *_: object) -> SimpleNamespace:
        return SimpleNamespace(
            status="disabled"
            if changed and kind == "autonomy_policy" and change == "disabled"
            else "active"
        )

    monkeypatch.setattr(f, "download", read)
    monkeypatch.setattr(f, "get_object", parent)
    with pytest.raises(InvalidMutation, match="autonomy policy"):
        await f.preparer.prepare(f.request, f.claim)
    assert "local_count" not in f.events and "credential_reference" not in f.events
    assert f.call.state == "claimed" and f.attempt.sent_at is None

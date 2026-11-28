"""Exercise formal first-use through the real Task service on its existing software SQL port."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4

import pytest
from gridcrew_application import ActorContext, InvalidMutation, ResourceNotFound
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.task_delivery import TaskAgentDeliveryAssembler
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_authorizations import ModelAuthorizationBinding
from gridcrew_contracts.model_first_business import (
    FORMAL_ACCESS_ID,
    FORMAL_PRIMARY_ID,
    FORMAL_SOURCES,
    PRIMARY,
    STANDBY,
    FormalFirstBusinessApproval,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import model_first_business as first
from gridcrew_persistence.evaluation_start_admission import _target_configuration
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.models import Evidence, Task

from scripts.m3_formal_first_delivery import verify_file_bytes
from tests.fixtures.m3_file_v3_results import delivery_fixture_v3
from tests.fixtures.m3_formal_tasks import FormalTaskFixture
from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_model_sending import software_native_window


@pytest.mark.parametrize("slot", tuple(FORMAL_SOURCES))
async def test_formal_opening_pins_original_business_task_and_is_consumed_by_its_only_native_send(
    monkeypatch: pytest.MonkeyPatch,
    slot: Literal["file_formal", "file_formal_replacement"],
) -> None:
    f = FormalTaskFixture(monkeypatch)
    await f.activate()
    selected = await f.formal_request()
    registered = await f.formal.create(f.subject, selected, "formal-first-use")
    async with f.sessions() as session:
        task = await session.get(Task, registered.id)
        assert task is not None
        doc = await read_formal_task_binding(session, task)
        now = datetime.now(UTC)
        approval = FormalFirstBusinessApproval(
            slot=slot,
            scope=doc.scope,
            task_id=doc.task_id,
            employee_id=doc.employee_id,
            release_id=selected.employee_release_id,
            candidate_checksum=selected.release_checksum,
            requester_id=doc.requested_by,
            executor_id=doc.execution_principal_id,
            goal_input=selected.goal_input,
            source_input=selected.sources[0],
            input_digest=doc.input_digest,
            binding_checksum=payload_checksum(doc.model_dump(mode="json")),
            observed_at=now,
            expires_at=now + timedelta(hours=3),
        )
        sample = inputs()
        c = sample.context.model_copy(
            update={
                "owner_id": task.id,
                "actor_principal_id": approval.executor_id,
                "purpose": "formal",
                "scope": doc.scope,
                "input_digest": doc.input_digest,
                "release": sample.context.release.model_copy(
                    update={
                        "object_id": approval.release_id,
                        "checksum": approval.candidate_checksum,
                        "scope": doc.scope,
                        "version": doc.release_version,
                    }
                ),
            }
        )
        model = ModelCallInputs.model_validate(
            {
                **sample.model_dump(),
                "context": c,
                "policy": sample.policy.model_copy(update={"scope": doc.scope}),
                "deadline": now + timedelta(minutes=2),
                "input_references": (selected.goal_input, *selected.sources),
            }
        )
        request = ModelCallRequest(
            **model.model_dump(),
            budget_reservation_id=uuid4(),
            call_key=model_call_key(model),
            request_hash=model_request_hash(model),
        )
        executor = ActorContext(
            principal_id=approval.executor_id,
            tenant_id=doc.scope.tenant_id,
            membership_id=uuid4(),
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            correlation_id=str(c.correlation_id),
            trace_id=uuid4().hex,
        )
        target = ModelTargetDescriptor.model_validate(
            {
                **_target_configuration(PRIMARY),
                "target_key": PRIMARY,
                "price_version": "formal-software.v1",
                "credential_binding_id": uuid4(),
            }
        )
        with pytest.raises(ResourceNotFound):
            await first.request_basis(session, request, target, None)
        for field, bad in (
            ("requester_id", uuid4()),
            ("binding_checksum", "f" * 64),
            ("source_input", selected.goal_input),
            ("employee_id", uuid4()),
        ):
            changed = approval.model_copy(update={field: bad})
            with pytest.raises(InvalidMutation):
                first.validate_formal_binding(changed, doc, request)
        primary, basis = await first.request_basis(
            session, request, target, None, formal=approval, context=executor
        )
        assert (
            primary.id == approval.primary_id
            and primary.request_id == str(task.id)
            and basis.approval == approval
        )
        for change in (
            {"purpose": "evaluation"},
            {"actor_principal_id": uuid4()},
            {"owner_id": uuid4()},
            {"input_revision": 2},
        ):
            with pytest.raises(ValueError):
                first.validate_request(
                    basis, request.model_copy(update={"context": c.model_copy(update=change)})
                )
        with pytest.raises(ValueError):
            first.validate_request(
                basis,
                request.model_copy(
                    update={"input_references": tuple(reversed(request.input_references))}
                ),
            )
        with pytest.raises(InvalidMutation):
            await first.request_basis(
                session,
                request,
                target.model_copy(update={"credential_binding_id": uuid4()}),
                primary.id,
            )
        standby = ModelTargetDescriptor.model_validate(
            {**target.model_dump(), **_target_configuration(STANDBY), "target_key": STANDBY}
        )
        reserve, quote = await first.request_basis(
            session, request, standby, None, formal=approval, context=executor
        )
        assert (
            reserve.id != primary.id
            and quote.approval == approval
            and await session.get(Evidence, approval.use_id) is None
        )
        native = software_native_window(request)
        send = ModelSendSnapshot(
            tenant_id=doc.scope.tenant_id,
            call_id=uuid4(),
            attempt=1,
            fence=1,
            target=target,
            sent_at=datetime.now(UTC),
            request_hash=request.request_hash,
            authorization=ModelAuthorizationBinding(
                evidence_id=uuid4(), evidence_checksum="a" * 64
            ),
            native_window=native,
        )
        with pytest.raises(InvalidMutation, match="native"):
            await first.consume_first_send(session, executor, request, send, primary.id)
        window = native.model_copy(
            update={
                "binding": native.binding.model_copy(
                    update={"workflow_id": task_workflow_id(doc.scope.tenant_id, task.id)}
                )
            }
        )
        send = send.model_copy(update={"native_window": window})
        await first.consume_first_send(session, executor, request, send, primary.id)
        used = await session.get(Evidence, approval.use_id)
        assert (
            used is not None
            and used.verification_details["task_id"] == str(task.id)
            and used.request_id == str(send.call_id)
        )
        with pytest.raises(InvalidMutation, match="consumed"):
            await first.consume_first_send(session, executor, request, send, primary.id)
        if slot == "file_formal":
            assert (
                approval.primary_id == FORMAL_PRIMARY_ID and approval.access_id == FORMAL_ACCESS_ID
            )
        else:
            assert (
                approval.primary_id != FORMAL_PRIMARY_ID and approval.access_id != FORMAL_ACCESS_ID
            )
        assert await session.get(Evidence, approval.access_id) is None


async def test_file_proof_reads_real_source_bytes_and_rejects_changed_file_or_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = b'{"records":[{"value":"single record"}],"private":"not selected","record_count":999}'
    fixture = await delivery_fixture_v3(monkeypatch, raw)
    material = await TaskAgentDeliveryAssembler(fixture.f.outputs).prepare(fixture.request)
    item = material.document.results[0].result
    assert item.kind == "file_verification_v3"
    ref = item.facts.artifact
    source = ArtifactDownload(
        "test.json", "application/json", sha256(raw).hexdigest(), len(raw), raw
    )
    verify_file_bytes(material.document, ref, source)
    for changed in (replace(source, content=b"other"), replace(source, size_bytes=len(raw) + 1)):
        with pytest.raises(InvalidMutation):
            verify_file_bytes(material.document, ref, changed)

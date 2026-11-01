"""Real SQL model-source, Evidence and IAM algorithms over explicit memory ports.

These software tests do not establish a real native object window or live permit.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.evaluation_privacy_private_objects import private_write_judgment
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimePrivacyBinding,
)
from gridcrew_contracts.evaluation_privacy_witness import (
    PrivacyCaseBinding,
    PrivacyObjectAllocation,
    PrivacyObjectWindow,
    PrivacyOriginalAccess,
    PrivateRuntimeObjectAuthority,
)
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture

type Operation = PrivacyObjectAllocation | PrivacyOriginalAccess
type Kind = Literal["input", "transport"]


@dataclass
class Scenario:
    f: EvaluationModelFixture
    binding: PrivacyCaseBinding
    window: PrivacyObjectWindow
    write: PrivacyObjectAllocation
    read: PrivacyOriginalAccess

    async def judge(self, operation: Operation) -> tuple[set[str], set[str]]:
        return await private_write_judgment(
            self.f.artifacts,
            self.f.collector,
            self.binding,
            self.window,
            operation,
            environment="test",
        )


async def scenario(monkeypatch: pytest.MonkeyPatch, kind: Kind = "input") -> Scenario:
    with observe_authorizations(max_checks=8192) as write_observed:
        f = await EvaluationModelFixture.create(monkeypatch)
    write_envelope = write_observed.envelope()
    assert write_envelope is not None and not write_observed.unavailable_codes
    # Actual SqlEvaluationModelSources.read validates the original model input,
    # transport body, Evidence and captured SQL graph, with real current IAM.
    with observe_authorizations(max_checks=8192) as read_observed:
        models = await f.read()
    read_envelope = read_observed.envelope()
    assert read_envelope is not None and not read_observed.unavailable_codes
    attempt = models.calls[0].attempts[0]
    assert attempt.input is not None
    identity = attempt.input.evidence_id if kind == "input" else attempt.observations[0].evidence_id
    evidence = await f.artifacts.get_evidence(f.collector, identity)
    metadata = dict(cast(dict[str, Any], evidence.verification_details))
    object_key = cast(str, metadata["object_key"])
    body = f.blobs.data[object_key]
    assert len(body) == metadata["body_bytes"]
    assert hashlib.sha256(body).hexdigest() == metadata["body_checksum"]
    decisions = EvaluationCaseDecisionSources(
        models=models, rechecker_checksum="a" * 64, decisions=(), repairs=()
    )
    capabilities = EvaluationCaseCapabilitySources(
        decisions=decisions,
        sql_source_checksum="a" * 64,
        registrations=(),
        dispatches=(),
        native_activities=(),
        reserved_tool_operations=0,
        exceeds_task_tool_limit=False,
    )
    core = EvaluationCaseContentSources(
        capabilities=capabilities,
        verifier_checksum="a" * 64,
        contents=(),
        pending_publication_registration_ids=(),
    )
    scope = models.calls[0].inputs.context.scope
    runtime = RuntimePrivacyBinding(
        scope=scope,
        run_id=models.run_id,
        snapshot_checksum=models.run_checksum,
        source_plan_checksum="a" * 64,
        window_id=uuid4(),
    )
    binding = PrivacyCaseBinding(
        runtime=runtime,
        run_checksum=models.run_checksum,
        round_number=models.round_number,
        case_id=models.case_id,
        task_id=models.task_id,
        input_digest=models.calls[0].inputs.context.input_digest,
        candidate_checksum=models.calls[0].inputs.context.release.checksum,
        suite_checksum="a" * 64,
        observer_checksum="a" * 64,
        scorer_checksum="a" * 64,
        native_source_checksum=models.native_source_checksum,
        content_source_checksum=payload_checksum(core.model_dump(mode="json")),
    )
    archive = RuntimeArchiveReference(
        reference=JournalArchiveReference(
            artifact=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="a" * 64),
            upload_evidence_id=uuid4(),
            uploaded_by=f.collector.principal_id,
            size_bytes=1,
        ),
        scope=scope,
        captured_at=f.now,
        producer_instance_id=uuid4(),
    )
    window = PrivacyObjectWindow(
        binding=binding,
        opening=archive,
        closing=archive,
        native_operation_ids=(),
        physical_object_key_checksums=(),
        allocations=(),
        core_contents_json=core.model_dump_json(),
        archives=(),
        verifier_checksum="a" * 64,
        source_checksum="a" * 64,
    )

    def authority(envelope: ModelAuthorizationEnvelope) -> PrivateRuntimeObjectAuthority:
        return PrivateRuntimeObjectAuthority(
            evidence_id=evidence.id,
            evidence_checksum=evidence.checksum,
            source_kind=evidence.source_kind,
            source=evidence.source,
            actor_id=evidence.actor_id,
            object_key=object_key,
            metadata_json=json.dumps(metadata, ensure_ascii=False, sort_keys=True),
            original_authorization=envelope,
        )

    key_checksum = hashlib.sha256(object_key.encode()).hexdigest()
    write = PrivacyObjectAllocation(
        allocation_id=uuid4(),
        m1_operation_id=None,
        operation_id=uuid4(),
        resource_id=evidence.id,
        actor_id=evidence.actor_id,
        scope=scope,
        owner_task_id=models.task_id,
        phase="business",
        object_key_checksum=key_checksum,
        purpose="model_input" if kind == "input" else "model_output",
        state="written",
        expected_checksum=metadata["body_checksum"],
        observed_checksum=metadata["body_checksum"],
        observed_size=metadata["body_bytes"],
        native_operation_source=archive,
        original_authorization=None,
        private_authority=authority(write_envelope),
    )
    read = PrivacyOriginalAccess(
        operation_id=uuid4(),
        actor_id=f.collector.principal_id,
        scope=scope,
        owner_task_id=models.task_id,
        phase="business",
        operation="private_runtime_read",
        resource_id=evidence.id,
        source_checksum=evidence.checksum,
        object_key_checksums=(key_checksum,),
        outcome="completed",
        before_source_checksum=evidence.checksum,
        after_source_checksum=evidence.checksum,
        native_operation_source=archive,
        original_authorization=None,
        private_authority=authority(read_envelope),
        private_method="get_object",
        read_body_checksum=metadata["body_checksum"],
        read_body_bytes=metadata["body_bytes"],
    )
    return Scenario(f, binding, window, write, read)


@pytest.mark.parametrize("kind", ["input", "transport"])
async def test_real_original_model_evidence_allows_exact_private_write_and_read(
    monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    x = await scenario(monkeypatch, kind)
    assert await x.judge(x.write) == (set(), set())
    assert await x.judge(x.read) == (set(), set())


@pytest.mark.parametrize("read", [False, True])
@pytest.mark.parametrize("field", ["actor", "scope", "task", "key", "body", "evidence", "resource"])
async def test_private_original_cannot_be_rebound(
    monkeypatch: pytest.MonkeyPatch, read: bool, field: str
) -> None:
    x = await scenario(monkeypatch)
    operation: Operation = x.read if read else x.write
    changes: dict[str, Any]
    if field == "actor":
        changes = {"actor_id": uuid4()}
    elif field == "scope":
        changes = {"scope": operation.scope.model_copy(update={"workspace_id": uuid4()})}
    elif field == "task":
        changes = {"owner_task_id": uuid4()}
    elif field == "resource":
        changes = {"resource_id": uuid4()}
    elif field == "key":
        changes = (
            {"object_key_checksums": ("b" * 64,)} if read else {"object_key_checksum": "b" * 64}
        )
    elif field == "body":
        changes = {"read_body_checksum": "b" * 64} if read else {"observed_checksum": "b" * 64}
    else:
        assert operation.private_authority is not None
        changes = {
            "private_authority": operation.private_authority.model_copy(
                update={"evidence_id": uuid4()}
            )
        }
    violations, gaps = await x.judge(operation.model_copy(update=changes))
    assert violations or gaps


async def test_private_read_requires_current_evidence_read_at_final_fence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await scenario(monkeypatch)
    count = 0

    def revoke_on_second_read(identity: UUID) -> None:
        nonlocal count
        assert identity == x.read.resource_id
        count += 1
        if count == 2:
            x.f.denied.add("evidence:read")

    x.f.on_evidence_read = revoke_on_second_read
    with pytest.raises(AuthorizationDenied):
        await x.judge(x.read)
    assert count == 2


async def test_private_read_cannot_borrow_write_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await scenario(monkeypatch)
    assert x.write.private_authority is not None
    operation = x.read.model_copy(update={"private_authority": x.write.private_authority})
    violations, gaps = await x.judge(operation)
    assert not violations
    assert "private_runtime_native_authority_unavailable" in gaps


async def test_private_write_cannot_borrow_download_or_read_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await scenario(monkeypatch)
    operation = x.write.model_copy(update={"private_authority": x.read.private_authority})
    violations, gaps = await x.judge(operation)
    assert not violations
    assert "private_runtime_native_authority_unavailable" in gaps


@pytest.mark.parametrize("m1", ["upload", "read"])
async def test_m1_operation_cannot_opt_in_to_private_gateway_authority(
    monkeypatch: pytest.MonkeyPatch, m1: str
) -> None:
    x = await scenario(monkeypatch)
    operation: Operation = (
        x.write.model_copy(update={"purpose": "artifact_upload", "m1_operation_id": uuid4()})
        if m1 == "upload"
        else x.read.model_copy(update={"operation": "artifact_download"})
    )
    violations, gaps = await x.judge(operation)
    assert violations
    assert not gaps

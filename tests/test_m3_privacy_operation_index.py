"""Software ledgers exercise full replay and linear M1/SDK association work."""

import hashlib
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_application import evaluation_privacy_operations_replay as replay
from gridcrew_application.evaluation_privacy_sealed_sources import SealedNativeEvent
from pydantic import BaseModel

from tests.test_m3_privacy_witness_chain import witness_fixture


class SoftwareContents(BaseModel):
    pass


async def test_complete_sdk_association_does_not_rescan_every_request_for_every_m1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, binding, _, _, supplement, _, _ = await witness_fixture()
    producer, epoch = uuid4(), uuid4()
    references = supplement.sources.host.archives
    snapshot = SimpleNamespace(
        binding=binding.runtime,
        archives=references,
        manifest=SimpleNamespace(opening=references[0], closing=references[1]),
    )
    events = []

    def event(kind: str, payload: dict[str, Any], raw: bytes = b"") -> None:
        events.append(
            SealedNativeEvent(
                kind, "business", payload, raw, producer, epoch, len(events) + 1, references
            )
        )

    for phase in ("opening", "closing"):
        event(
            "physical_inventory_page",
            dict(
                inventory_phase=phase,
                page_number=1,
                prefix=f"test/tenants/{binding.runtime.scope.tenant_id}/",
                keys=[],
                is_truncated=False,
            ),
        )
    parents = [uuid4() for _ in range(64)]
    for parent in parents:
        fields = dict(
            operation_id=str(parent),
            task_id=str(binding.task_id),
            actor_id=str(x.f.subject.principal_id),
            resource_id=str(uuid4()),
            operation="artifact_read",
            phase="business",
        )
        event("m1_operation_start", fields)
        event("m1_operation_end", dict(fields, outcome="completed"), b"{}")
    for number in range(200):
        identity = uuid4()
        # Preserve a foreign/unowned SDK operation as a global gap.
        fields = dict(
            physical_operation_id=str(identity),
            task_id=str(binding.task_id if number < 199 else uuid4()),
            m1_operation_id=str(parents[number]) if number < len(parents) else None,
            operation="head_object",
            request_json=json.dumps({"Key": f"software-original-{number}"}),
        )
        event("object_sdk_start", fields)
        event("object_sdk_end", dict(fields, outcome="response", response_json="{}"))
    calls = []
    original = replay._uuid

    def count(value: Any) -> Any:
        calls.append(True)
        return original(value)

    monkeypatch.setattr(replay, "_uuid", count)
    objects, accesses = await replay.compile_operation_windows(
        x.f.subject,
        binding,
        events,
        snapshot,
        x.artifacts,
        SoftwareContents(),  # Explicit empty software contents; not a complete live case.
        all_task_ids=frozenset({binding.task_id}),
        environment="test",
    )
    assert len(accesses.operations) == len(parents)
    assert accesses.native_operation_ids[: len(parents)] == tuple(parents)
    for number, access in enumerate(accesses.operations):
        assert access.object_key_checksums == (
            hashlib.sha256(f"software-original-{number}".encode()).hexdigest(),
        )
    assert "business_operation_original_task_unavailable" in accesses.unavailable_codes
    assert "private_object_read_authority_unavailable" in accesses.unavailable_codes
    assert not objects.allocations
    assert len(calls) < 20 * (len(parents) + 200)
    ledger = replay.build_operation_ledger(
        events, snapshot, binding.runtime, frozenset({binding.task_id}), "test"
    )
    with pytest.raises(TypeError):
        ledger.starts[parents[0]] = None  # type: ignore[index]
    with pytest.raises(TypeError):
        ledger.starts[parents[0]].payload["task_id"] = str(uuid4())
    second = await replay.compile_operation_windows(
        x.f.subject,
        binding,
        events,
        snapshot,
        x.artifacts,
        SoftwareContents(),
        all_task_ids=frozenset({binding.task_id}),
        environment="test",
        ledger=ledger,
    )
    assert second == (objects, accesses)
    with pytest.raises(replay.InvalidMutation, match="original source window"):
        await replay.compile_operation_windows(
            x.f.subject,
            binding,
            list(events),
            snapshot,
            x.artifacts,
            SoftwareContents(),
            all_task_ids=frozenset({binding.task_id}),
            environment="test",
            ledger=ledger,
        )


async def test_reused_operation_ledger_still_requires_current_private_evidence_reads() -> None:
    from gridcrew_application import AuthorizationDenied

    class EvidenceContents(BaseModel):
        evidence_id: UUID
        evidence_checksum: str

    x, binding, _, _, supplement, _, _ = await witness_fixture()
    references = supplement.sources.host.archives
    snapshot = SimpleNamespace(
        binding=binding.runtime,
        archives=references,
        manifest=SimpleNamespace(opening=references[0], closing=references[1]),
    )
    events: tuple[Any, ...] = ()
    tasks = frozenset({binding.task_id})
    ledger = replay.build_operation_ledger(events, snapshot, binding.runtime, tasks, "test")
    evidence = await x.artifacts.get_evidence(
        x.f.subject, references[0].reference.upload_evidence_id
    )
    contents = EvidenceContents(evidence_id=evidence.id, evidence_checksum=evidence.checksum)
    await replay.compile_operation_windows(
        x.f.subject,
        binding,
        events,
        snapshot,
        x.artifacts,
        contents,
        all_task_ids=tasks,
        environment="test",
        ledger=ledger,
    )
    x.iam.denied.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await replay.compile_operation_windows(
            x.f.subject,
            binding,
            events,
            snapshot,
            x.artifacts,
            contents,
            all_task_ids=tasks,
            environment="test",
            ledger=ledger,
        )

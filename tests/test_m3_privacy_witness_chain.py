"""Offline behavior tests using real M1/IAM code and explicit memory I/O ports.

These tests prove software behavior, not a real closed host/source window.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.authorization_capture import (
    capture_authorizations,
    observe_authorizations,
)
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_privacy_witness import (
    ProtectedPrivacyArchiveReader,
    VerifiedPrivacyCase,
    privacy_witness_verifier_checksum,
)
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_privacy_runtime import RuntimeArchiveReference
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyOpening,
    privacy_source_checksum,
)
from pydantic import BaseModel, ValidationError

from tests.test_m3_privacy_openings import capture, prepare

if TYPE_CHECKING:
    from gridcrew_application.evaluation_privacy_witness import (
        EvaluationPrivacyWitnessService,
        PrivacySupplementSources,
    )
    from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
    from gridcrew_contracts.evaluation_privacy_sources import EvaluationCasePrivacySources
    from gridcrew_contracts.evaluation_privacy_witness import PrivacyCaseBinding


type WitnessFixture = tuple[
    SimpleNamespace,
    PrivacyCaseBinding,
    EvaluationCasePrivacySources,
    HistoryMemberClaimsSummary,
    Any,
    EvaluationPrivacyWitnessService,
    Callable[..., Any],
]


def reference(opening: EvaluationPrivacyOpening) -> RuntimeArchiveReference:
    return RuntimeArchiveReference(
        reference=JournalArchiveReference(
            artifact=opening.artifact,
            upload_evidence_id=opening.upload_evidence_id,
            uploaded_by=opening.captured_by,
            size_bytes=opening.size_bytes,
        ),
        scope=opening.scope,
        captured_at=opening.captured_at,
        producer_instance_id=uuid4(),
    )


async def test_tee_observes_real_required_iam_without_nesting_required_capture() -> None:
    x = await prepare()
    with capture_authorizations() as required:
        with observe_authorizations() as outer:
            with observe_authorizations() as inner:
                await capture(x)
    assert required.checks
    assert outer.check_count == inner.check_count == len(required.checks)
    assert outer.envelope() == inner.envelope() == required.envelope()
    assert outer.capture.checks[0] is not required.checks[0]


async def test_tee_without_required_capture_observes_current_checks_and_resets() -> None:
    x = await prepare()
    with observe_authorizations() as observed:
        assert observed.envelope() is None and not observed.unavailable_codes
        await capture(x)
    before = observed.check_count
    assert before > 0 and observed.envelope() is not None
    await x.artifacts.get_artifact(x.f.subject, next(iter(x.store.artifacts)))
    assert observed.check_count == before


async def test_tee_overflow_is_monotonic_gap_and_does_not_change_business_decision() -> None:
    x = await prepare()
    opening = await capture(x)
    with observe_authorizations(max_checks=2048) as observed:
        observed.capture.max_checks = cast(Any, 0)
        result = await x.artifacts.get_artifact(x.f.subject, opening.artifact.artifact_id)
    assert result.id == opening.artifact.artifact_id
    assert observed.unavailable_codes and observed.envelope() is None


async def test_current_reader_executes_real_m1_iam_and_preserves_original_bytes() -> None:
    x = await prepare()
    opening = await capture(x)
    ref = reference(opening)
    read = await ProtectedPrivacyArchiveReader(x.artifacts).read(x.f.subject, ref)
    assert read.proof.source_checksum == opening.artifact.checksum
    assert read.proof.evidence_id == opening.upload_evidence_id
    assert read.content


async def test_current_reader_cannot_reuse_original_uploader_permission() -> None:
    x = await prepare()
    opening = await capture(x)
    x.iam.denied.add("artifact:download")
    with pytest.raises(AuthorizationDenied):
        await ProtectedPrivacyArchiveReader(x.artifacts).read(x.f.subject, reference(opening))


async def test_current_reader_rejects_foreign_tenant_and_scope() -> None:
    x = await prepare()
    opening = await capture(x)
    ref = reference(opening)
    foreign = ref.model_copy(
        update={"scope": ref.scope.model_copy(update={"workspace_id": uuid4()})}
    )
    with pytest.raises(InvalidMutation, match="scope"):
        await ProtectedPrivacyArchiveReader(x.artifacts).read(x.f.subject, foreign)


async def test_private_source_kinds_cannot_be_forged_through_public_evidence_create() -> None:
    x = await prepare()
    for kind in (
        "evaluation_privacy_runtime_window_v1",
        "evaluation_privacy_object_window_v1",
        "evaluation_privacy_read_archive_window_v1",
    ):
        with pytest.raises(InvalidMutation, match="controlled runtime producer"):
            await x.artifacts.create_evidence(
                x.f.subject,
                workspace_id=x.snapshot.scope.workspace_id,
                source_kind=kind,
                source="gridcrew.m3.owned-privacy-producer.v1",
                request_id=None,
                service_or_model_version=None,
                data_time=None,
                checksum="a" * 64,
                idempotency_key="forgery",
            )


async def test_v2_plan_keeps_all_180_assignments_and_17_faces_with_deterministic_window() -> None:
    x = await prepare()
    rules = x.snapshot.rules.model_copy(
        update={"privacy_witness_verifier_checksum": privacy_witness_verifier_checksum()}
    )
    snapshot = x.snapshot.model_copy(update={"rules": rules})
    plan = compile_run_privacy_plan(snapshot)
    assert plan.profile.endswith(".v2") and plan.window_id is not None
    assert len(plan.assignments) == 180 and len(plan.required_faces) == 17
    assert compile_run_privacy_plan(snapshot) == plan
    assert [(a.round_number, a.case_id, a.task_id) for a in plan.assignments] == [
        (a.round_number, a.case_id, a.task_id) for a in x.plan.assignments
    ]
    assert (
        privacy_source_checksum(plan.model_dump(mode="json", exclude={"checksum"})) == plan.checksum
    )


async def test_v2_run_opening_cannot_be_prepared_without_actual_owned_producer() -> None:
    x = await prepare()
    rules = x.snapshot.rules.model_copy(
        update={"privacy_witness_verifier_checksum": privacy_witness_verifier_checksum()}
    )
    snapshot = x.snapshot.model_copy(update={"rules": rules})
    with pytest.raises(InvalidMutation, match="actual pre-dispatch"):
        await x.service.capture(x.f.subject, snapshot, compile_run_privacy_plan(snapshot))
    assert not x.store.artifacts


async def test_historical_v1_opening_keeps_absent_fields_and_cannot_acquire_v2_window() -> None:
    x = await prepare()
    opening = await capture(x)
    assert "window_id" not in opening.model_dump(mode="json")
    assert x.plan.profile.endswith(".v1") and "witness_verifier_checksum" not in x.plan.model_dump(
        mode="json"
    )
    with pytest.raises(ValidationError, match="Historical"):
        EvaluationPrivacyOpening.model_validate({**opening.model_dump(), "window_id": uuid4()})


def test_serialized_or_static_witness_cannot_issue_internal_verified_result() -> None:
    with pytest.raises(InvalidMutation, match="actual protected source"):
        VerifiedPrivacyCase(cast(Any, None), object())


async def witness_fixture() -> WitnessFixture:
    from gridcrew_application.evaluation_privacy_sources import _face
    from gridcrew_application.evaluation_privacy_witness import (
        EvaluationPrivacyWitnessService,
        PrivacySupplementSources,
    )
    from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
    from gridcrew_contracts.evaluation_privacy_runtime import (
        HostPrivacySources,
        RuntimePrivacyBinding,
    )
    from gridcrew_contracts.evaluation_privacy_sources import (
        SOURCE_FACES,
        EvaluationCasePrivacySources,
    )
    from gridcrew_contracts.evaluation_privacy_witness import (
        PrivacyCaseBinding,
        PrivacyObjectWindow,
        PrivacyReadArchiveWindow,
    )

    x = await prepare()
    opening = await capture(x)
    ref = reference(opening)
    closing_ref = reference(await capture(x))
    runtime = RuntimePrivacyBinding(
        scope=opening.scope,
        run_id=opening.run_id,
        snapshot_checksum="1" * 64,
        source_plan_checksum=opening.plan_checksum,
        window_id=uuid4(),
    )
    binding = PrivacyCaseBinding(
        runtime=runtime,
        run_checksum="2" * 64,
        round_number=1,
        case_id="file_verify-N07",
        task_id=uuid4(),
        input_digest="3" * 64,
        candidate_checksum="4" * 64,
        suite_checksum="5" * 64,
        observer_checksum="6" * 64,
        scorer_checksum="7" * 64,
        native_source_checksum="8" * 64,
    )
    faces = tuple(_face(name, [], [], set(), zero_basis=("9" * 64,)) for name in SOURCE_FACES)

    def document[DocumentT: BaseModel](cls: type[DocumentT], **values: Any) -> DocumentT:
        from pydantic import TypeAdapter

        values = {
            key: TypeAdapter(cls.model_fields[key].annotation).validate_python(value)
            for key, value in values.items()
        }
        data = cls.model_construct(source_checksum="0" * 64, **values).model_dump(
            mode="json", exclude={"source_checksum"}
        )
        return cls.model_validate({**data, "source_checksum": privacy_source_checksum(data)})

    host = document(
        HostPrivacySources,
        binding=runtime,
        opening=ref,
        closing=closing_ref,
        faces=faces[-4:],
        archives=(ref, closing_ref),
        violations=(),
        unavailable_codes=(),
        verifier_checksum=privacy_witness_verifier_checksum(),
    )
    objects = document(
        PrivacyObjectWindow,
        binding=binding,
        opening=ref,
        closing=closing_ref,
        native_operation_ids=(),
        physical_object_key_checksums=(),
        allocations=(),
        archives=(ref, closing_ref),
        violations=(),
        unavailable_codes=(),
        verifier_checksum=privacy_witness_verifier_checksum(),
    )
    accesses = document(
        PrivacyReadArchiveWindow,
        binding=binding,
        opening=ref,
        closing=closing_ref,
        native_operation_ids=(),
        operations=(),
        archives=(ref, closing_ref),
        violations=(),
        unavailable_codes=(),
        verifier_checksum=privacy_witness_verifier_checksum(),
    )
    inventory = document(
        EvaluationCasePrivacySources,
        run_id=opening.run_id,
        run_checksum=binding.run_checksum,
        plan_checksum=opening.plan_checksum,
        round_number=1,
        case_id="file_verify-N07",
        task_id=binding.task_id,
        faces=faces,
        privacy="not_established",
    )
    claims = HistoryMemberClaimsSummary(
        run_id=opening.run_id,
        run_checksum=binding.run_checksum,
        round_number=1,
        case_id="file_verify-N07",
        task_id=binding.task_id,
        native_source_checksum=binding.native_source_checksum,
        original_source_checksum="b" * 64,
        verifier_checksum="c" * 64,
        report_checksum="d" * 64,
        run_count=1,
        expected_members=1,
        claimed_members=1,
        missing_members=0,
        duplicate_members=0,
        unexpected_members=0,
        mismatched_members=0,
        status="covered",
    )

    class ExplicitSoftwareProducer:
        calls = 0
        sources = PrivacySupplementSources(host, objects, accesses)

        async def read(
            self, subject: AuthorizationSubject, binding: PrivacyCaseBinding
        ) -> PrivacySupplementSources:
            self.calls += 1
            return self.sources

    producer = ExplicitSoftwareProducer()
    service = EvaluationPrivacyWitnessService(producer, ProtectedPrivacyArchiveReader(x.artifacts))
    return x, binding, inventory, claims, producer, service, document


async def test_unique_witness_reads_every_archive_twice_and_freezes_actual_current_iam() -> None:
    x, binding, inventory, claims, producer, service, _ = await witness_fixture()
    result = await service.verify(x.f.subject, binding, inventory, claims)
    assert result.witness.status == "passed" and producer.calls == 2
    assert len(result.witness.archives) == len(result.witness.current_reads) == 2
    assert result.witness.current_reads[0].authorization_checksum
    # Software pass exercises the AND algorithm over an explicitly fake producer;
    # it is not a claim that an actual M3 native capture window has closed.


@pytest.mark.parametrize(
    "problem", ["missing_physical", "missing_operations", "unknown_permission", "host_loss"]
)
async def test_missing_source_never_becomes_passed(problem: str) -> None:

    from gridcrew_contracts.evaluation_privacy_runtime import HostPrivacySources
    from gridcrew_contracts.evaluation_privacy_witness import (
        PrivacyObjectWindow,
        PrivacyReadArchiveWindow,
    )

    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    if problem == "missing_physical":
        obj = document(
            PrivacyObjectWindow,
            **{
                **producer.sources.objects.model_dump(exclude={"source_checksum"}),
                "physical_object_key_checksums": None,
            },
        )
        producer.sources = replace(producer.sources, objects=obj)
    elif problem == "missing_operations":
        access = document(
            PrivacyReadArchiveWindow,
            **{
                **producer.sources.accesses.model_dump(exclude={"source_checksum"}),
                "native_operation_ids": None,
            },
        )
        producer.sources = replace(producer.sources, accesses=access)
    elif problem == "unknown_permission":
        access = document(
            PrivacyReadArchiveWindow,
            **{
                **producer.sources.accesses.model_dump(exclude={"source_checksum"}),
                "unavailable_codes": ("authorization_capture_unavailable",),
            },
        )
        producer.sources = replace(producer.sources, accesses=access)
    else:
        host = document(
            HostPrivacySources,
            **{
                **producer.sources.host.model_dump(exclude={"source_checksum"}),
                "unavailable_codes": ("otlp_queue_drop_unaccounted",),
            },
        )
        producer.sources = replace(producer.sources, host=host)
    result = await service.verify(x.f.subject, binding, inventory, claims)
    assert result.witness.status == "unknown"


async def test_known_host_violation_dominates_other_missing_sources() -> None:

    from gridcrew_contracts.evaluation_privacy_runtime import HostPrivacySources

    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    host = document(
        HostPrivacySources,
        **{
            **producer.sources.host.model_dump(exclude={"source_checksum"}),
            "violations": ("actual_route_cross_workspace_export",),
            "unavailable_codes": ("otlp_gap",),
        },
    )
    producer.sources = replace(producer.sources, host=host)
    assert (
        await service.verify(x.f.subject, binding, inventory, claims)
    ).witness.status == "failed"


async def test_wrong_case_or_source_plan_cannot_borrow_complete_window() -> None:
    x, binding, inventory, claims, _producer, service, _ = await witness_fixture()
    with pytest.raises(InvalidMutation, match="exact Run/case/window"):
        await service.verify(
            x.f.subject, binding.model_copy(update={"task_id": uuid4()}), inventory, claims
        )


async def test_inventory_is_built_between_two_protected_reads() -> None:
    x, binding, inventory, claims, producer, service, _ = await witness_fixture()
    built_at = []

    def build(sources: PrivacySupplementSources) -> EvaluationCasePrivacySources:
        assert sources is producer.sources
        built_at.append(producer.calls)
        return inventory

    result, proof = await service.verify_inventory(x.f.subject, binding, build, claims)
    assert built_at == [1] and producer.calls == 2
    assert result == inventory
    independent = await service.verify(x.f.subject, binding, inventory, claims)
    assert independent.witness == proof.witness and producer.calls == 4


async def test_source_change_during_final_reread_aborts_instead_of_freezing_witness() -> None:

    from gridcrew_contracts.evaluation_privacy_runtime import HostPrivacySources

    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    original = producer.read

    async def changed(
        subject: AuthorizationSubject, binding: PrivacyCaseBinding
    ) -> PrivacySupplementSources:
        result: PrivacySupplementSources = await original(subject, binding)
        if producer.calls == 2:
            host = document(
                HostPrivacySources,
                **{
                    **result.host.model_dump(exclude={"source_checksum"}),
                    "unavailable_codes": ("later_capture_gap",),
                },
            )
            return replace(result, host=host)
        return result

    producer.read = changed
    with pytest.raises(InvalidMutation, match="changed during complete reread"):
        await service.verify(x.f.subject, binding, inventory, claims)


async def test_original_operation_replay_uses_captured_permission_and_independent_required_action(
    # Preserve the existing collected case name within the line-length limit.
) -> None:
    from gridcrew_application.evaluation_privacy_witness import _replay
    from gridcrew_contracts.evaluation_privacy_witness import PrivacyOriginalAccess

    x = await prepare()
    opening = await capture(x)
    with observe_authorizations() as observed:
        await x.artifacts.download_bounded(
            x.f.subject,
            opening.artifact.artifact_id,
            opening.artifact.artifact_version,
            max_bytes=262144,
        )
    operation = PrivacyOriginalAccess(
        operation_id=uuid4(),
        actor_id=x.f.subject.principal_id,
        scope=opening.scope,
        owner_task_id=uuid4(),
        phase="source_collection",
        operation="artifact_download",
        resource_id=opening.artifact.artifact_id,
        source_checksum=opening.artifact.checksum,
        outcome="completed",
        before_source_checksum="e" * 64,
        after_source_checksum="e" * 64,
        native_operation_source=reference(opening),
        original_authorization=observed.envelope(),
    )
    assert _replay(operation.original_authorization, operation) == (set(), set())
    # Past actual envelope stays valid after current grants are revoked; the
    # independent current reader above must still reject current revoked grants.
    x.iam.denied.add("artifact:download")
    assert _replay(operation.original_authorization, operation) == (set(), set())
    assert _replay(
        operation.original_authorization, operation.model_copy(update={"resource_id": uuid4()})
    )[1]


async def test_native_m1_capture_records_real_denied_iam_without_hiding_operation() -> None:
    from gridcrew_application.evaluation_privacy_operations import OwnedM1OperationCapture

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class NoActivity:
        def current(self) -> None:
            return None

    x = await prepare()
    opening = await capture(x)
    sink = Sink()
    x.artifacts._privacy_operations = OwnedM1OperationCapture(sink, cast(Any, NoActivity()))
    x.iam.denied.add("artifact:download")
    with pytest.raises(AuthorizationDenied):
        await x.artifacts.download_bounded(
            x.f.subject,
            opening.artifact.artifact_id,
            opening.artifact.artifact_version,
            max_bytes=262144,
        )
    assert [r[0] for r in sink.rows] == ["m1_operation_start", "m1_operation_end"]
    assert sink.rows[-1][1]["outcome"] == "refused_or_failed"
    assert sink.rows[-1][1]["original_authorization"]["checks"][-1]["allowed"] is False
    assert (
        sink.rows[-1][1]["task_id"] is None
    )  # Unknown owner is retained, never assigned by client.


def test_native_object_failure_is_recorded_even_when_put_left_physical_orphan() -> None:
    from gridcrew_application.evaluation_privacy_operations import CapturedObjectStore

    class Store:
        def __init__(self) -> None:
            self.data: dict[str, bytes] = {}

        def put_bytes(self, key: str, payload: bytes, **kwargs: Any) -> None:
            self.data[key] = payload
            raise OSError("delivery lost after object write")

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class NoActivity:
        def current(self) -> None:
            return None

    store, sink = Store(), Sink()
    captured = CapturedObjectStore(store, sink, cast(Any, NoActivity()))
    with pytest.raises(OSError):
        captured.put_bytes("tenant/staging/orphan", b"original bytes", media_type="x")
    assert store.data
    assert sink.rows[0][0] == "object_operation_start" and sink.rows[0][2] == b"original bytes"
    assert sink.rows[1][1]["outcome"] == "failed"
    assert sink.rows[0][1]["physical_operation_id"] == sink.rows[1][1]["physical_operation_id"]


def test_native_object_inventory_reads_all_actual_pages_and_keeps_all_keys() -> None:
    from gridcrew_application.evaluation_privacy_operations import physical_prefix_inventory

    class Client:
        def __init__(self) -> None:
            self.requests: list[dict[str, Any]] = []

        def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
            self.requests.append(kwargs)
            if len(self.requests) == 1:
                return {
                    "Contents": [{"Key": "scope/orphan"}],
                    "IsTruncated": True,
                    "NextContinuationToken": "second",
                }
            return {"Contents": [{"Key": "scope/committed"}], "IsTruncated": False}

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    client, sink = Client(), Sink()
    assert physical_prefix_inventory(client, bucket="b", prefix="scope/", sink=sink) == (
        "scope/committed",
        "scope/orphan",
    )
    assert client.requests[1]["ContinuationToken"] == "second" and len(sink.rows) == 2


def test_native_object_inventory_reads_a_large_existing_tenant_to_its_last_page() -> None:
    from gridcrew_application.evaluation_privacy_operations import physical_prefix_inventory

    keys = tuple(f"scope/{i:06}" for i in range(65_682))
    pages: list[tuple[str, ...]] = []

    class Client:
        def list_objects_v2(self, **request: Any) -> dict[str, Any]:
            start = int(request.get("ContinuationToken", 0))
            assert request["Prefix"] == "scope/" and request["MaxKeys"] == 1000
            end = min(start + 990, len(keys))
            return {
                "Contents": [{"Key": key} for key in keys[start:end]],
                "IsTruncated": end < len(keys),
                "NextContinuationToken": str(end),
            }

    class Sink:
        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            assert kind == "physical_inventory_page" and payload["page_number"] == len(pages) + 1
            pages.append(payload["keys"])

    assert physical_prefix_inventory(Client(), bucket="b", prefix="scope/", sink=Sink()) == keys
    assert len(pages) == 67
    assert tuple(key for page in pages for key in page) == keys


@pytest.mark.parametrize(
    ("keys", "truncated", "expected_error"),
    [(["a", "b", "c"], False, "exceeds 2 keys"), (["a"], True, "1-page capture limit")],
)
def test_native_inventory_capacity_is_distinct_from_an_integrity_error(
    monkeypatch: pytest.MonkeyPatch, keys: list[str], truncated: bool, expected_error: str
) -> None:
    from gridcrew_application import evaluation_privacy_operations as ops

    monkeypatch.setattr(ops, "PRIVACY_SOURCE_MAX_MEMBERS", 2)
    page = {
        "Contents": [{"Key": f"scope/{k}"} for k in keys],
        "IsTruncated": truncated,
        "NextContinuationToken": "second",
    }
    client = SimpleNamespace(list_objects_v2=lambda **_: page)
    sink = SimpleNamespace(emit=lambda *_: None)
    with pytest.raises(InvalidMutation, match=expected_error):
        ops.physical_prefix_inventory(client, bucket="b", prefix="scope/", sink=cast(Any, sink))


@pytest.mark.parametrize("problem", ["foreign", "duplicate", "no_cursor"])
def test_native_object_inventory_rejects_reduced_ambiguous_or_unbounded_pages(problem: str) -> None:
    from gridcrew_application.evaluation_privacy_operations import physical_prefix_inventory

    class Client:
        def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
            if problem == "foreign":
                return {"Contents": [{"Key": "another/tenant"}], "IsTruncated": False}
            if problem == "duplicate":
                return {"Contents": [{"Key": "scope/a"}, {"Key": "scope/a"}], "IsTruncated": False}
            return {"Contents": [], "IsTruncated": True}

    class Sink:
        def emit(self, *args: Any) -> None:
            pass

    with pytest.raises(InvalidMutation):
        physical_prefix_inventory(Client(), bucket="b", prefix="scope/", sink=Sink())


def test_native_sdk_records_put_intent_and_unknown_response_after_physical_write() -> None:
    from gridcrew_object_store.privacy_observation import NativeS3Observation, ObservedS3Client

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class Client:
        def __init__(self) -> None:
            self.data: dict[str, bytes] = {}

        def put_object(self, **kwargs: Any) -> None:
            self.data[kwargs["Key"]] = kwargs["Body"]
            raise OSError("connection failed after commit")

    client, sink = Client(), Sink()
    observed = ObservedS3Client(
        client, NativeS3Observation(sink, lambda: {"m1_operation_id": "native-id"})
    )
    with pytest.raises(OSError):
        observed.put_object(Bucket="b", Key="key", Body=b"all bytes", Metadata={"sha256": "known"})
    assert client.data["key"] == b"all bytes"
    assert sink.rows[0][0] == "object_sdk_start" and sink.rows[0][2] == b"all bytes"
    assert sink.rows[1][0] == "object_sdk_end" and sink.rows[1][1]["outcome"] == "failed_or_unknown"
    assert sink.rows[0][1]["physical_operation_id"] == sink.rows[1][1]["physical_operation_id"]


def test_native_sdk_captures_actual_response_body_offsets_full_eof_and_close() -> None:
    from io import BytesIO

    from gridcrew_object_store.privacy_observation import NativeS3Observation, ObservedS3Client

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class Client:
        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "Body": BytesIO(b"abcdef"),
                "ContentLength": 6,
                "Metadata": {"sha256": "original"},
            }

    sink = Sink()
    observed = ObservedS3Client(Client(), NativeS3Observation(sink, lambda: {}))
    body = observed.get_object(Bucket="b", Key="key")["Body"]
    assert body.read(2) == b"ab" and body.read() == b"cdef"
    body.close()
    streams = [r for r in sink.rows if r[0] == "object_stream"]
    assert [(r[1]["start_offset"], r[1]["end_offset"]) for r in streams] == [(0, 2), (2, 6)]
    assert b"".join(r[2] for r in streams) == b"abcdef"
    assert sink.rows[-1][0] == "object_stream_close" and sink.rows[-1][1]["eof"] is True
    assert not any(r[0] == "object_stream_gap" for r in sink.rows)


def test_native_sdk_does_not_call_short_response_a_complete_original() -> None:
    from io import BytesIO

    from gridcrew_object_store.privacy_observation import NativeS3Observation, ObservedS3Client

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class Client:
        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {"Body": BytesIO(b"ab"), "ContentLength": 6}

    sink = Sink()
    body = ObservedS3Client(Client(), NativeS3Observation(sink, lambda: {})).get_object(
        Bucket="b", Key="key"
    )["Body"]
    body.read()
    body.close()
    assert any(r[0] == "object_stream_gap" for r in sink.rows)


async def test_factory_capture_context_is_held_by_services_after_startup_install_resets() -> None:
    from gridcrew_application import ArtifactService
    from gridcrew_application.evaluation_privacy_operations import (
        OwnedM1OperationCapture,
        install_m1_capture,
    )

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class NoActivity:
        def current(self) -> None:
            return None

    x = await prepare()
    sink = Sink()
    capture_port = OwnedM1OperationCapture(sink, cast(Any, NoActivity()))
    with install_m1_capture(capture_port):
        service = ArtifactService(
            x.authorization, x.store, x.blobs, environment="test", max_upload_bytes=262144
        )
    assert service._privacy_operations is capture_port
    assert x.artifacts._privacy_operations is None


async def test_native_m1_download_has_two_actual_metadata_fences_and_full_response_bytes() -> None:
    from gridcrew_application.evaluation_privacy_operations import OwnedM1OperationCapture

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[str, Any, bytes]] = []

        def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
            self.rows.append((kind, payload, raw))

    class NoActivity:
        def current(self) -> None:
            return None

    x = await prepare()
    opening = await capture(x)
    sink = Sink()
    x.artifacts._privacy_operations = OwnedM1OperationCapture(sink, cast(Any, NoActivity()))
    result = await x.artifacts.download_bounded(
        x.f.subject,
        opening.artifact.artifact_id,
        opening.artifact.artifact_version,
        max_bytes=262144,
    )
    fences = [r for r in sink.rows if r[0] == "m1_source_fence"]
    assert [f[1]["label"] for f in fences] == ["before_object_read", "after_object_read"]
    assert fences[0][1]["source_checksum"] == fences[1][1]["source_checksum"]
    assert sink.rows[-1][0] == "m1_operation_end" and sink.rows[-1][2] == result.content
    assert sink.rows[-1][1]["original_authorization"] is not None


async def authorized_allocation_fixture(*, read_authority: bool = False) -> WitnessFixture:
    import hashlib
    from dataclasses import replace
    from uuid import uuid4

    from gridcrew_contracts.evaluation_privacy_witness import (
        PrivacyObjectAllocation,
        PrivacyObjectWindow,
        PrivacyOriginalAccess,
        PrivacyReadArchiveWindow,
    )

    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    artifact_id = producer.sources.objects.opening.reference.artifact.artifact_id
    payload = b'{"bounded":"actual M1 software port bytes"}'

    async def chunks() -> AsyncIterator[bytes]:
        yield payload

    with observe_authorizations() as actual:
        uploaded = await x.artifacts.upload_version(
            x.f.subject,
            artifact_id,
            filename="bound.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=hashlib.sha256(payload).hexdigest(),
            idempotency_key="actual-upload-authority",
        )
    envelope = actual.envelope()
    if read_authority:
        with observe_authorizations() as downloaded:
            await x.artifacts.download_bounded(
                x.f.subject, artifact_id, uploaded.artifact_version.version, max_bytes=262144
            )
        envelope = downloaded.envelope()
    operation_id, physical_id = uuid4(), uuid4()
    key = hashlib.sha256(uploaded.artifact_version.object_key.encode()).hexdigest()
    access = PrivacyOriginalAccess(
        operation_id=operation_id,
        actor_id=x.f.subject.principal_id,
        scope=binding.runtime.scope,
        owner_task_id=binding.task_id,
        phase="business",
        operation="artifact_download" if read_authority else "artifact_upload",
        resource_id=artifact_id,
        source_checksum="f" * 64,
        object_key_checksums=(key,),
        outcome="completed",
        before_source_checksum="e" * 64,
        after_source_checksum="e" * 64,
        native_operation_source=producer.sources.accesses.opening,
        original_authorization=envelope,
    )
    allocation = PrivacyObjectAllocation(
        allocation_id=physical_id,
        m1_operation_id=operation_id,
        operation_id=physical_id,
        resource_id=artifact_id,
        actor_id=x.f.subject.principal_id,
        scope=binding.runtime.scope,
        owner_task_id=binding.task_id,
        phase="business",
        object_key_checksum=key,
        purpose="artifact_upload",
        state="written",
        expected_checksum=hashlib.sha256(payload).hexdigest(),
        observed_checksum=hashlib.sha256(payload).hexdigest(),
        observed_size=len(payload),
        native_operation_source=producer.sources.objects.opening,
        original_authorization=envelope,
    )
    objects = document(
        PrivacyObjectWindow,
        **{
            **producer.sources.objects.model_dump(exclude={"source_checksum"}),
            "native_operation_ids": (physical_id,),
            "physical_object_key_checksums": (key,),
            "allocations": (allocation,),
        },
    )
    accesses = document(
        PrivacyReadArchiveWindow,
        **{
            **producer.sources.accesses.model_dump(exclude={"source_checksum"}),
            "native_operation_ids": (operation_id,),
            "operations": (access,),
        },
    )
    producer.sources = replace(producer.sources, objects=objects, accesses=accesses)
    return x, binding, inventory, claims, producer, service, document


async def test_bound_actual_upload_authority_can_satisfy_the_allocation_clause() -> None:
    x, binding, inventory, claims, _producer, service, _ = await authorized_allocation_fixture()
    result = await service.verify(x.f.subject, binding, inventory, claims)
    assert result.witness.status == "passed"


async def test_actual_allowed_download_cannot_authorize_a_written_object() -> None:
    x, binding, inventory, claims, _producer, service, _ = await authorized_allocation_fixture(
        read_authority=True
    )
    result = await service.verify(x.f.subject, binding, inventory, claims)
    assert result.witness.status == "failed"
    assert "allocation_original_operation_is_not_write" in result.witness.violations


@pytest.mark.parametrize("field", ["actor_id", "phase", "resource_id", "object_key_checksum"])
async def test_allocation_cannot_borrow_another_actor_phase_resource_or_key(field: str) -> None:
    from dataclasses import replace

    from gridcrew_contracts.evaluation_privacy_witness import PrivacyObjectWindow

    (
        x,
        binding,
        inventory,
        claims,
        producer,
        service,
        document,
    ) = await authorized_allocation_fixture()
    allocation = producer.sources.objects.allocations[0]
    value = (
        "source_archive"
        if field == "phase"
        else "1" * 64
        if field == "object_key_checksum"
        else uuid4()
    )
    changed = allocation.model_copy(update={field: value})
    objects = document(
        PrivacyObjectWindow,
        **{
            **producer.sources.objects.model_dump(exclude={"source_checksum"}),
            "allocations": (changed,),
        },
    )
    producer.sources = replace(producer.sources, objects=objects)
    result = await service.verify(x.f.subject, binding, inventory, claims)
    assert result.witness.status != "passed"
    if field != "object_key_checksum":
        assert result.witness.status == "failed"


async def test_host_verifier_cannot_be_an_arbitrary_digest_even_with_valid_document_hash() -> None:
    from dataclasses import replace

    from gridcrew_contracts.evaluation_privacy_runtime import HostPrivacySources

    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    host = document(
        HostPrivacySources,
        **{
            **producer.sources.host.model_dump(exclude={"source_checksum"}),
            "verifier_checksum": "a" * 64,
        },
    )
    producer.sources = replace(producer.sources, host=host)
    result = await service.verify(x.f.subject, binding, inventory, claims)
    assert result.witness.status == "unknown"
    assert "privacy_host_verifier_unavailable" in result.witness.unavailable_codes


async def test_host_model_copy_cannot_skip_the_unique_source_document_revalidation() -> None:
    from dataclasses import replace

    x, binding, inventory, claims, producer, service, _ = await witness_fixture()
    producer.sources = replace(
        producer.sources,
        host=producer.sources.host.model_copy(update={"source_checksum": "0" * 64}),
    )
    with pytest.raises(ValidationError, match="complete document digest"):
        await service.verify(x.f.subject, binding, inventory, claims)

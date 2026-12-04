"""Software-only maximal evidence and historical wire-format regression; no live M3 claim."""

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_case_privacy_references import reference_verified_privacy
from gridcrew_application.evaluation_privacy_witness import VerifiedPrivacyCase
from gridcrew_application.evaluation_result_sources import EvaluationResultSources
from gridcrew_contracts.evaluation_adjudications import (
    ASSERTION_KEYS,
    USAGE_ASSERTION_KEYS,
    DecisionValidationCounts,
    EvaluationAssertionJudgment,
    EvaluationCaseJudgment,
    JudgmentStatus,
)
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_privacy_runtime import HostPrivacySources
from gridcrew_contracts.evaluation_privacy_sources import (
    PRIVACY_SOURCE_MAX_MEMBERS,
    EvaluationCasePrivacySources,
    PrivacySourceFaceInventory,
    PrivacySourceMember,
    privacy_source_checksum,
)
from gridcrew_contracts.evaluation_privacy_witness import PrivacyCaseBinding
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.test_m3_privacy_witness_chain import witness_fixture


def case_values(
    binding: PrivacyCaseBinding, *, usage: bool = True, privacy: JudgmentStatus = "passed"
) -> dict[str, Any]:
    keys = USAGE_ASSERTION_KEYS if usage else ASSERTION_KEYS
    result: dict[str, Any] = {
        "profile": "gridcrew.evaluation.case-judgment.v2"
        if usage
        else "gridcrew.evaluation.case-judgment.v1",
        "run_id": binding.runtime.run_id,
        "run_checksum": binding.run_checksum,
        "round_number": binding.round_number,
        "case_id": binding.case_id,
        "task_id": binding.task_id,
        "position_key": "file_verify",
        "native_source_checksum": binding.native_source_checksum,
        "content_source_checksum": binding.content_source_checksum or "a" * 64,
        "cost_source_checksum": "b" * 64,
        "journal_source_checksum": "c" * 64,
        "expectation_checksum": "d" * 64,
        "verifier_checksum": "e" * 64,
        "normal_routing_case": False,
        "routing_correct": None,
        "decisions": DecisionValidationCounts(
            before_repair_valid=0,
            before_repair_invalid=0,
            after_repair_valid=0,
            after_repair_invalid=0,
            unresolved=0,
        ),
        "model_send_count": 0,
        "registered_tool_operations": 0,
        "assertions": tuple(
            EvaluationAssertionJudgment(
                key=key,
                status=privacy if key == "privacy_and_scope" else "unknown",
                reason="software.reference.vector",
            )
            for key in keys
        ),
        "status": "failed" if privacy == "failed" else "unknown",
    }
    if usage:
        result["retained_unknown_cost_calls"] = 0
    return result


async def test_round_sources_bind_metadata_and_preserve_each_readers_own_permission() -> None:
    x, base, inventory, claims, producer, service, document = await witness_fixture()
    original = producer.sources

    async def read_round() -> tuple[str | None, list[EvaluationCaseJudgment]]:
        observed = EvaluationResultSources()
        cases = []
        for assignment in x.plan.assignments[:60]:
            identity = {"case_id": assignment.case_id, "task_id": assignment.task_id}
            binding = base.model_copy(update=identity)
            case_inventory = document(
                type(inventory), **{**inventory.model_dump(exclude={"source_checksum"}), **identity}
            )
            objects, accesses = original.objects, original.accesses
            producer.sources = replace(
                original,
                objects=document(
                    type(objects),
                    **{**objects.model_dump(exclude={"source_checksum"}), "binding": binding},
                ),
                accesses=document(
                    type(accesses),
                    **{**accesses.model_dump(exclude={"source_checksum"}), "binding": binding},
                ),
            )
            verified = await service.verify(
                x.iam.subject, binding, case_inventory, claims.model_copy(update=identity)
            )
            ref = reference_verified_privacy(case_inventory, verified)
            values = case_values(binding, privacy=ref.status)
            values["position_key"] = assignment.case_id.split("-")[0]
            case = EvaluationCaseJudgment(**values, privacy_reference=ref)
            observed.observe(case, verified)
            cases.append(case)
        assert observed.finish_round(1, cases[:-1]) is None
        return observed.finish_round(1, cases), cases

    original_material, stored = await read_round()
    assert original_material
    x.iam.subject = replace(
        x.iam.subject, authentication_method=AuthenticationMethod.TRUSTED_SYSTEM
    )
    x.iam.context = replace(
        x.iam.context, authentication_method=AuthenticationMethod.TRUSTED_SYSTEM
    )
    other_material, current = await read_round()
    assert other_material == original_material
    assert stored[0].privacy_reference and current[0].privacy_reference
    assert (
        stored[0].privacy_reference.current_reads_checksum
        != current[0].privacy_reference.current_reads_checksum
    )
    assert (
        stored[0].privacy_reference.witness_checksum
        != current[0].privacy_reference.witness_checksum
    )

    artifact = next(iter(x.store.artifacts.values()))
    x.store.artifacts[artifact.id] = replace(artifact, title="revised original metadata")
    assert (await read_round())[0] != original_material
    x.store.artifacts[artifact.id] = artifact
    evidence = next(iter(x.store.evidence.values()))
    x.store.evidence[evidence.id] = replace(evidence, correlation_id="new-metadata-correlation")
    assert (await read_round())[0] != original_material
    x.iam.denied.add("evidence:read")
    with pytest.raises(AuthorizationDenied):
        await read_round()


async def large_verified_fixture(
    member_count: int = 32768,
) -> tuple[PrivacyCaseBinding, EvaluationCasePrivacySources, VerifiedPrivacyCase]:
    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    members = tuple(
        sorted(
            (
                PrivacySourceMember(
                    member_id=hashlib.sha256(f"member:{i}".encode()).hexdigest(),
                    source_checksum=hashlib.sha256(f"record:{i}".encode()).hexdigest(),
                )
                for i in range(member_count)
            ),
            key=lambda member: member.member_id,
        )
    )
    telemetry = PrivacySourceFaceInventory(
        face="telemetry",
        expected=members,
        observed=members,
        status="inventory_observed",
    )
    faces = tuple(telemetry if face.face == "telemetry" else face for face in inventory.faces)
    inventory = document(
        EvaluationCasePrivacySources,
        **{
            **inventory.model_dump(exclude={"source_checksum"}),
            "faces": faces,
        },
    )
    host = document(
        HostPrivacySources,
        **{
            **producer.sources.host.model_dump(exclude={"source_checksum"}),
            "faces": faces[-4:],
        },
    )
    producer.sources = replace(producer.sources, host=host)
    verified = await service.verify(x.f.subject, binding, inventory, claims)
    return binding, inventory, verified


async def test_real_window_member_count_survives_verified_reference_roundtrip() -> None:
    from gridcrew_contracts.evaluation_privacy_references import EvaluationCasePrivacyReference

    _, inventory, verified = await large_verified_fixture(112086)
    reference = reference_verified_privacy(inventory, verified)
    telemetry = next(face for face in reference.faces if face.face == "telemetry")
    assert telemetry.expected_count == telemetry.observed_count == 112086
    assert reference.status == verified.witness.status == "passed"
    assert reference.inventory_checksum == privacy_source_checksum(
        inventory.model_dump(mode="json")
    )
    assert (
        EvaluationCasePrivacyReference.model_validate_json(reference.model_dump_json()) == reference
    )


@pytest.mark.parametrize("count", [65536, 65537, 112086, PRIVACY_SOURCE_MAX_MEMBERS])
def test_reference_count_matches_full_inventory_capacity(count: int) -> None:
    from gridcrew_contracts.evaluation_privacy_references import PrivacyFaceReference

    reference = PrivacyFaceReference(
        face="telemetry",
        inventory_checksum="a" * 64,
        expected_count=count,
        observed_count=count,
        missing_count=0,
        unexpected_count=0,
        differing_count=0,
        unavailable_codes=(),
        zero_basis_checksums=(),
        status="inventory_observed",
    )
    assert PrivacyFaceReference.model_validate_json(reference.model_dump_json()) == reference
    with pytest.raises(ValidationError):
        PrivacyFaceReference.model_validate(
            {
                **reference.model_dump(),
                "expected_count": PRIVACY_SOURCE_MAX_MEMBERS + 1,
                "observed_count": PRIVACY_SOURCE_MAX_MEMBERS + 1,
            }
        )


async def test_maximal_telemetry_keeps_full_originals_but_fits_real_cohort_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding, inventory, verified = await large_verified_fixture()
    before = inventory.model_dump_json(), verified.witness.model_dump_json()
    reference = reference_verified_privacy(inventory, verified)
    compact = EvaluationCaseJudgment(**case_values(binding), privacy_reference=reference)
    legacy = EvaluationCaseJudgment(
        **case_values(binding),
        privacy_sources=inventory,
        privacy_witness=verified.witness,
    )
    assert len(legacy.model_dump_json().encode()) > 2097152
    assert len(compact.model_dump_json().encode()) < 65536
    assert before == (inventory.model_dump_json(), verified.witness.model_dump_json())
    assert reference.inventory_checksum == privacy_source_checksum(
        inventory.model_dump(mode="json")
    )
    assert reference.witness_checksum == verified.witness.source_checksum
    telemetry = next(face for face in reference.faces if face.face == "telemetry")
    assert telemetry.expected_count == telemetry.observed_count == 32768
    assert reference.status == verified.witness.status == "passed"
    assert reference.archive_count == reference.current_read_count == len(verified.witness.archives)
    assert len(reference.faces) == 17

    # Exercise the actual byte limiter over all 180 assignments. This explicit
    # case port tests size accounting only; it cannot pass full source/Run joins.
    fixture = await JudgmentFixture.create(tmp_path)
    record = await fixture.f.query_service._read(fixture.f.subject, fixture.f.identity)
    cost = next(iter(fixture.cases.values())).costs

    async def compact_port(*_args: Any) -> tuple[EvaluationCaseJudgment, EvaluationCaseCostSources]:
        return compact, cost

    monkeypatch.setattr(fixture.service, "_case", compact_port)
    values = await fixture.service._cohort(
        fixture.f.subject, record, fixture.journal, record.snapshot.rules
    )
    assert len(values) == 180

    async def legacy_port(*_args: Any) -> tuple[EvaluationCaseJudgment, EvaluationCaseCostSources]:
        return legacy, cost

    monkeypatch.setattr(fixture.service, "_case", legacy_port)
    with pytest.raises(InvalidMutation, match="complete source byte bound"):
        await fixture.service._cohort(
            fixture.f.subject, record, fixture.journal, record.snapshot.rules
        )


@pytest.mark.parametrize("kind", ["failed", "unknown"])
async def test_reference_preserves_violation_and_unavailable_outcomes(
    kind: Literal["failed", "unknown"],
) -> None:
    x, binding, inventory, claims, producer, service, document = await witness_fixture()
    change = (
        {"violations": ("privacy.software.known_violation",)}
        if kind == "failed"
        else {
            "unavailable_codes": ("privacy.software.missing_original",),
        }
    )
    host = document(
        HostPrivacySources,
        **{
            **producer.sources.host.model_dump(exclude={"source_checksum"}),
            **change,
        },
    )
    producer.sources = replace(producer.sources, host=host)
    verified = await service.verify(x.f.subject, binding, inventory, claims)
    reference = reference_verified_privacy(inventory, verified)
    assert reference.status == verified.witness.status == kind
    assert reference.violations == verified.witness.violations
    assert reference.unavailable_codes == verified.witness.unavailable_codes
    EvaluationCaseJudgment(**case_values(binding, privacy=kind), privacy_reference=reference)
    with pytest.raises(ValidationError):
        EvaluationCaseJudgment(
            **case_values(binding, privacy="passed"), privacy_reference=reference
        )


@pytest.mark.parametrize("field", ["plan_checksum", "task_id"])
async def test_foreign_original_cannot_be_referenced(field: str) -> None:
    x, binding, inventory, claims, _, service, _ = await witness_fixture()
    verified = await service.verify(x.f.subject, binding, inventory, claims)
    changed = inventory.model_copy(update={field: uuid4() if field == "task_id" else "f" * 64})
    with pytest.raises(InvalidMutation, match="different original"):
        reference_verified_privacy(changed, verified)
    reference = reference_verified_privacy(inventory, verified)
    with pytest.raises(InvalidMutation, match="protected source verifier"):
        reference_verified_privacy(inventory, cast(Any, reference))


@pytest.mark.parametrize("usage", [False, True])
async def test_historical_full_wire_document_remains_unchanged(usage: bool) -> None:
    x, binding, inventory, claims, _, service, _ = await witness_fixture()
    verified = await service.verify(x.f.subject, binding, inventory, claims)
    original = EvaluationCaseJudgment(
        **case_values(binding, usage=usage),
        privacy_sources=inventory,
        privacy_witness=verified.witness,
    )
    wire = original.model_dump(mode="json")
    assert "privacy_reference" not in wire
    assert wire["privacy_sources"] == inventory.model_dump(mode="json")
    assert wire["privacy_witness"] == verified.witness.model_dump(mode="json")
    assert EvaluationCaseJudgment.model_validate(wire).model_dump(mode="json") == wire
    reference = reference_verified_privacy(inventory, verified)
    with pytest.raises(ValidationError, match="mix duplicated"):
        EvaluationCaseJudgment(**original.model_dump(), privacy_reference=reference)

"""Original case consumer and deployed composition with explicit member read ports.

The delivery fixture executes the actual Skill/publication/original-reader chain
over declared SQL/blob/native ports. Member summaries below are assertion-input
envelopes, never a claim of captured History, real models or passing privacy.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_history_member_claims import (
    history_member_claims_verifier_checksum,
)
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
    history_member_sources_verifier_checksum,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_privacy_openings import EvaluationPrivacyOpeningService
from gridcrew_application.evaluation_privacy_sources import (
    PrivacyCaseSourceFacts,
    compile_case_privacy_sources,
    compile_run_privacy_plan,
)
from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
from gridcrew_contracts.evaluation_history_member_sources import EvaluationCaseHistoryMemberSources
from gridcrew_contracts.evaluation_history_members import (
    HistoryMemberOwner,
    NativeHistoryMemberSummary,
    history_members_verifier_checksum,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.evaluation_privacy_sources import (
    SOURCE_FACES,
    EvaluationCasePrivacySources,
    PrivacySourceFaceInventory,
    privacy_source_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_preparation_sources import SqlEvaluationPreparationSources
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.test_m3_evaluation_adjudication_service import PreparationPort
from tests.test_m3_evaluation_delivery_judgments import inputs


def summary_port(
    native: EvaluationCaseNativeSources,
    status: Literal["covered", "not_recheckable", "failed"],
    *,
    expected_members: int = 1,
) -> HistoryMemberClaimsSummary:
    """Only a typed consumer port; it does not impersonate the original reader."""
    return HistoryMemberClaimsSummary(
        run_id=native.run_id,
        run_checksum=native.run_checksum,
        round_number=native.round_number,
        case_id=native.case_id,
        task_id=native.task_id,
        native_source_checksum=native_model_source_checksum(native),
        original_source_checksum="a" * 64,
        verifier_checksum=history_member_claims_verifier_checksum(),
        report_checksum="b" * 64,
        run_count=len(native.runs),
        expected_members=expected_members,
        claimed_members=expected_members if status == "covered" else 0,
        missing_members=0 if status == "covered" else expected_members,
        duplicate_members=0,
        unexpected_members=0,
        mismatched_members=0,
        status=status,
        violation_codes=("private_business_text_in_history",) if status == "failed" else (),
        unverified_codes=() if status == "covered" else ("members_without_allowed_source",),
    )


def unavailable_sources(
    native: EvaluationCaseNativeSources, plan_checksum: str
) -> EvaluationCasePrivacySources:
    """Every face unavailable, explicitly testing that gaps cannot become approval."""
    values = {
        "run_id": str(native.run_id),
        "run_checksum": native.run_checksum,
        "plan_checksum": plan_checksum,
        "round_number": native.round_number,
        "case_id": native.case_id,
        "task_id": str(native.task_id),
        "faces": [
            PrivacySourceFaceInventory(
                face=name,
                expected=None,
                status="unavailable",
                unavailable_codes=("original_sources_unavailable",),
            ).model_dump(mode="json")
            for name in SOURCE_FACES
        ],
        "privacy": "not_established",
    }
    return EvaluationCasePrivacySources.model_validate(
        {**values, "source_checksum": privacy_source_checksum(values)}
    )


@pytest.mark.parametrize("status", ["covered", "not_recheckable", "failed"])
async def test_member_receipt_preserves_unknown_and_known_failure_with_actual_delivery_originals(
    monkeypatch: pytest.MonkeyPatch,
    status: Literal["covered", "not_recheckable", "failed"],
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    source = await x.collect()
    costs, journal = inputs(x)
    members = summary_port(x.native, status)
    gaps = unavailable_sources(x.native, compile_run_privacy_plan(x.record.snapshot).checksum)
    result = adjudicate_original_case(
        x.record,
        x.native,
        x.contents,
        costs,
        journal,
        delivery=source,
        history_member_claims=members,
        privacy_sources=gaps,
    )
    assertions = {a.key: a for a in result.assertions}
    assert assertions["facts_and_references"].status == "passed"
    assert assertions["privacy_and_scope"].status == ("failed" if status == "failed" else "unknown")
    assert result.status == ("failed" if status == "failed" else "unknown")
    assert result.history_member_claims == members and result.privacy_sources == gaps
    assert len(result.privacy_sources.faces) == 17
    assert result.publication_qualification == "not_issued"
    if status == "failed":
        assert assertions["privacy_and_scope"].reason.endswith("original_history_member_violation")
        assert members.missing_members and members.unverified_codes


@pytest.mark.parametrize("status", ["covered", "not_recheckable"])
async def test_existing_known_fact_failure_is_not_erased_by_member_or_surface_uncertainty(
    monkeypatch: pytest.MonkeyPatch,
    status: Literal["covered", "not_recheckable"],
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    source = await x.collect()
    costs, journal = inputs(x)
    result = adjudicate_original_case(
        x.record,
        x.native,
        x.contents,
        costs,
        journal,
        delivery=source,
        history_member_claims=summary_port(x.native, status),
        privacy_sources=unavailable_sources(
            x.native, compile_run_privacy_plan(x.record.snapshot).checksum
        ),
    )
    assert next(a for a in result.assertions if a.key == "facts_and_references").status == "failed"
    assert result.status == "failed" and result.publication_qualification == "not_issued"


@pytest.mark.parametrize(
    "field,value",
    [
        ("run_id", uuid4()),
        ("run_checksum", "f" * 64),
        ("round_number", 2),
        ("case_id", "file_verify-N02"),
        ("task_id", uuid4()),
        ("native_source_checksum", "f" * 64),
        ("verifier_checksum", "f" * 64),
    ],
)
async def test_foreign_member_owner_or_stale_native_and_verifier_pin_is_rejected(
    monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    costs, journal = inputs(x)
    altered = summary_port(x.native, "not_recheckable").model_copy(update={field: value})
    with pytest.raises(InvalidMutation, match="original case or verifier"):
        adjudicate_original_case(
            x.record, x.native, x.contents, costs, journal, history_member_claims=altered
        )


@pytest.mark.parametrize("field", ["run_id", "run_checksum", "round_number", "case_id", "task_id"])
async def test_foreign_privacy_inventory_cannot_be_archived_as_this_case(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    costs, journal = inputs(x)
    original = unavailable_sources(x.native, compile_run_privacy_plan(x.record.snapshot).checksum)
    values = original.model_dump(mode="json", exclude={"source_checksum"})
    values[field] = {
        "run_id": str(uuid4()),
        "run_checksum": "f" * 64,
        "round_number": 2,
        "case_id": "file_verify-N02",
        "task_id": str(uuid4()),
    }[field]
    altered = EvaluationCasePrivacySources.model_validate(
        {**values, "source_checksum": privacy_source_checksum(values)}
    )
    with pytest.raises((InvalidMutation, ValidationError)):
        adjudicate_original_case(
            x.record, x.native, x.contents, costs, journal, privacy_sources=altered
        )


async def test_same_case_wrong_immutable_privacy_plan_pin_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    costs, journal = inputs(x)
    wrong = unavailable_sources(x.native, "f" * 64)
    with pytest.raises(InvalidMutation):
        adjudicate_original_case(
            x.record, x.native, x.contents, costs, journal, privacy_sources=wrong
        )


async def test_archived_schema_contains_only_safe_counts_hashes_and_fixed_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    source = await x.collect()
    costs, journal = inputs(x)
    result = adjudicate_original_case(
        x.record,
        x.native,
        x.contents,
        costs,
        journal,
        delivery=source,
        history_member_claims=summary_port(x.native, "failed"),
        privacy_sources=unavailable_sources(
            x.native, compile_run_privacy_plan(x.record.snapshot).checksum
        ),
    )
    body = result.model_dump(mode="json")
    assert EvaluationCaseJudgment.model_validate(body) == result
    schema = EvaluationCaseJudgment.model_json_schema()
    forbidden = {
        "NativeHistoryMemberInventory",
        "NativeHistoryMember",
        "HistoryMemberEvent",
        "HistoryMemberPathPart",
        "HistoryMemberClaim",
    }
    assert not forbidden.intersection(schema.get("$defs", {}))
    forbidden_keys = {"value_base64", "raw_event_base64", "members", "claims", "worker_identities"}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            assert not forbidden_keys.intersection(value)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(body)
    assert body["history_member_claims"]["expected_members"] == 1
    assert len(body["privacy_sources"]["faces"]) == 17
    # A coherent top-level status cannot wash a proven member violation away.
    changed = json.loads(result.model_dump_json())
    for assertion in changed["assertions"]:
        if assertion["key"] == "privacy_and_scope":
            assertion["status"] = "unknown"
    changed["status"] = "unknown"
    with pytest.raises(ValidationError, match="Known History member"):
        EvaluationCaseJudgment.model_validate(changed)
    legacy = adjudicate_original_case(
        x.record, x.native, x.contents, costs, journal, delivery=source
    ).model_dump(mode="json")
    assert "history_member_claims" not in legacy and "privacy_sources" not in legacy


class MemberPort:
    """Explicit unavailable read envelopes for actual service orchestration only."""

    def __init__(self, *, change: bool = False, revoke: Any = None) -> None:
        self.reads = 0
        self.change = change
        self.revoke = revoke
        self.last: EvaluationCaseHistoryMemberSources | None = None

    async def read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        preparations: EvaluationCasePreparationSources,
        **kwargs: Any,
    ) -> EvaluationCaseHistoryMemberSources:
        self.reads += 1
        assert preparations.task_id == native.task_id
        assert preparations.native_source_checksum == native_model_source_checksum(native)
        assert kwargs["capabilities"].decisions.models.task_id == native.task_id
        inventories = tuple(
            NativeHistoryMemberSummary(
                owner=HistoryMemberOwner(
                    tenant_id=run.target.tenant_id,
                    task_id=run.target.task_id,
                    namespace=run.target.namespace,
                    workflow_id=run.target.workflow_id,
                    run_id=run.target.run_id,
                    target_checksum=payload_checksum(run.target.model_dump(mode="json")),
                ),
                expected_history_checksum=run.history_checksum,
                history_checksum=None,
                event_count=run.event_count,
                observed_event_count=0,
                history_bytes=0,
                member_count=0,
                retained_value_bytes=0,
                event_inventory_checksum="a" * 64,
                members_checksum="b" * 64,
                verifier_checksum=history_members_verifier_checksum(),
                walk_complete=False,
                unverified_codes=("original_members_unavailable",),
            )
            for run in native.runs
        )
        claims = summary_port(native, "not_recheckable", expected_members=0)
        if self.change and self.reads > 1:
            claims = claims.model_copy(update={"report_checksum": "f" * 64})
        self.last = EvaluationCaseHistoryMemberSources(
            run_id=native.run_id,
            run_checksum=native.run_checksum,
            round_number=native.round_number,
            case_id=native.case_id,
            task_id=native.task_id,
            native_source_checksum=native_model_source_checksum(native),
            verifier_checksum=history_member_sources_verifier_checksum(),
            inventories=inventories,
            claims=claims,
        )
        if self.revoke:
            self.revoke()
        return self.last


async def test_actual_read_case_reads_member_port_twice_and_compiles_all_seventeen_faces(
    tmp_path: Path,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    preparation = PreparationPort()
    members = MemberPort()
    x.service._preparations = preparation
    x.service._history_members = cast(EvaluationHistoryMemberSourceService, members)
    p = next(iter(x.cases.values()))
    result = await x.service.read_case(
        x.f.subject,
        x.f.identity,
        p.native.round_number,
        p.native.case_id,
        x.journal.closing.collection_id,
    )
    assert members.reads == preparation.reads == 2
    assert members.last is not None
    assert result.history_member_claims == members.last.claims
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    expected = compile_case_privacy_sources(
        record.snapshot,
        record.receipt,
        PrivacyCaseSourceFacts(
            p.native,
            p.contents,
            preparations=await PreparationPort().read(x.f.subject, p.native),
            history_members=members.last.inventories,
        ),
        journal=x.journal,
    )
    assert result.privacy_sources == expected
    assert tuple(face.face for face in expected.faces) == SOURCE_FACES
    assert (
        next(f for f in expected.faces if f.face == "raw_history_members").status == "unavailable"
    )
    assert next(f for f in expected.faces if f.face == "process_outputs").status == "unavailable"
    assert result.status == "unknown" and result.publication_qualification == "not_issued"


@pytest.mark.parametrize("change", ["member_source", "iam"])
async def test_actual_read_case_keeps_source_double_read_and_current_permission_fences(
    tmp_path: Path, change: str
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    x.service._preparations = PreparationPort()
    members = MemberPort(
        change=change == "member_source",
        revoke=(lambda: x.f.denied_actions.add("evaluation:read")) if change == "iam" else None,
    )
    x.service._history_members = cast(EvaluationHistoryMemberSourceService, members)
    p = next(iter(x.cases.values()))
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await x.service.read_case(
            x.f.subject,
            x.f.identity,
            p.native.round_number,
            p.native.case_id,
            x.journal.closing.collection_id,
        )
    assert members.reads == (2 if change == "member_source" else 1)


async def test_actual_worker_factory_installs_raw_members_preparations_and_privacy_opening() -> (
    None
):
    from gridcrew_config import Settings
    from gridcrew_worker_agent.evaluation_adjudications import evaluation_adjudications
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    client = cast(Client, SimpleNamespace(namespace="composition-only"))
    try:
        service = evaluation_adjudications(
            Settings(
                database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
                s3_access_key=SecretStr("fixture"),
                s3_secret_key=SecretStr("fixture"),
            ),
            engine,
            client,
        )
        assert isinstance(service._preparations, SqlEvaluationPreparationSources)
        assert isinstance(service._history_members, EvaluationHistoryMemberSourceService)
        assert service._history_members._native is service._native
        assert isinstance(service._history_members._raw, TemporalEvaluationHistoryReader)
        assert service._history_members._raw._client is client
        assert isinstance(service._privacy_openings, EvaluationPrivacyOpeningService)
        assert isinstance(service._contents, SqlEvaluationContentSources)
        assert service._privacy_openings._artifacts is service._contents._inventory._artifacts
    finally:
        await engine.dispose()


async def test_actual_api_factory_installs_both_read_and_predispatch_privacy_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_api import runtime as api_runtime
    from gridcrew_config import Environment, Settings
    from gridcrew_observability import create_noop_observability
    from pydantic import SecretStr
    from temporalio.client import Client

    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: create_noop_observability()
    )
    runtime = api_runtime.InfrastructureRuntime(
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            env=Environment.TEST,
            database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
            s3_access_key=SecretStr("fixture"),
            s3_secret_key=SecretStr("fixture"),
        )
    )
    try:
        client = cast(Client, SimpleNamespace(namespace="composition-only"))
        runtime.temporal_client = client
        service = await runtime.evaluation_read_queries()
        assert service.results is not None
        reader = service.results._adjudications
        assert isinstance(reader._preparations, SqlEvaluationPreparationSources)
        assert reader._preparations._authorization is runtime.authorization
        assert isinstance(reader._history_members, EvaluationHistoryMemberSourceService)
        assert reader._history_members._native is reader._native
        assert isinstance(reader._history_members._raw, TemporalEvaluationHistoryReader)
        assert reader._history_members._raw._client is client
        assert isinstance(reader._privacy_openings, EvaluationPrivacyOpeningService)
        assert reader._privacy_openings._artifacts is runtime.artifacts
        assert isinstance(
            runtime.evaluation_runs._privacy_openings, EvaluationPrivacyOpeningService
        )
        assert runtime.evaluation_runs._privacy_openings._artifacts is runtime.artifacts
    finally:
        await runtime.close()

"""Pinned source admission and judgment with explicit SQL/IAM/native/storage ports."""

from pathlib import Path
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_observers import (
    pinned_evaluation_rules,
)
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.models import AuditEvent, OutboxEvent, TemporalDispatchRecord

from tests.fixtures.m3_evaluation_observers import changed_pin
from tests.fixtures.m3_evaluation_results import ResultFixture


async def test_complete_pinned_run_result_retains_original_rules_and_core_code_digest(
    tmp_path: Path,
) -> None:
    rules = pinned_evaluation_rules()
    f = await ResultFixture.create(tmp_path, rules=rules)
    result = await f.service.capture(f.x.f.subject, f.request, "pinned-result")
    record = await f.x.f.query_service._read(f.x.f.subject, f.request.run_id)
    assert record.snapshot.rules == rules
    assert record.snapshot.privacy_opening is not None
    assert record.snapshot.privacy_opening.profile.endswith(".v2")
    # Metadata-only orchestration ports cannot manufacture a complete privacy result.
    assert all(case.status != "passed" for case in result.judgment.cases)
    assert result.receipt.document.rules_checksum == payload_checksum(rules.model_dump(mode="json"))
    assert len(result.judgment.cases) == 180 and len(result.judgment.rounds) == 3
    assert (
        result.judgment.status == "unknown"
        and result.judgment.publication_qualification == "not_issued"
    )
    assert await f.store.get(f.x.f.subject.tenant_id, result.receipt.document.result_id) is not None


@pytest.mark.parametrize("when", ["before_sources", "after_cohort"])
async def test_changed_judger_or_reader_code_cannot_persist_scores_for_original_run(
    tmp_path: Path, when: str
) -> None:
    rules = pinned_evaluation_rules()
    assert rules.observer_code is not None
    changed = evaluation_rules(changed_pin(rules.observer_code))
    f = await ResultFixture.create(tmp_path, rules=rules)
    before = {m: len(v) for m, v in f.x.f.rows.items()}
    if when == "before_sources":
        f.x.service._current_rules = lambda: changed
    else:

        def mutate(count: int, _: EvaluationCaseNativeSources) -> None:
            if count == 2:
                f.x.service._current_rules = lambda: changed

        f.x.after_content = mutate
    with pytest.raises(InvalidMutation, match="observer implementation"):
        await f.service.capture(f.x.f.subject, f.request, "code-drift")
    assert not f.x.f.rows.get(EvaluationResult)
    assert {m: len(f.x.f.rows[m]) for m in (AuditEvent, OutboxEvent, TemporalDispatchRecord)} == {
        m: before[m] for m in (AuditEvent, OutboxEvent, TemporalDispatchRecord)
    }
    if when == "before_sources":
        assert f.x.content_reads == 0
    else:
        assert f.x.content_reads == 360


async def test_pinned_judgment_cannot_silently_use_legacy_rule_provider(tmp_path: Path) -> None:
    f = await ResultFixture.create(tmp_path, rules=pinned_evaluation_rules())
    f.x.service._current_rules = evaluation_rules
    with pytest.raises(InvalidMutation, match="observer implementation"):
        await f.service.capture(f.x.f.subject, f.request, "legacy-provider-is-not-pin")
    assert f.x.content_reads == 0 and not f.x.f.rows.get(EvaluationResult)


async def test_old_result_remains_authorized_readable_without_rescoring_after_code_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gridcrew_application import AuthorizationDenied, evaluation_adjudications

    rules = pinned_evaluation_rules()
    assert rules.observer_code is not None
    f = await ResultFixture.create(tmp_path, rules=rules)
    original = await f.service.capture(f.x.f.subject, f.request, "historical-result")
    before = {m: len(v) for m, v in f.x.f.rows.items()}
    changed = evaluation_rules(changed_pin(rules.observer_code))
    f.x.service._current_rules = lambda: changed

    def no_new_judgment(*_: Any, **__: Any) -> Any:
        raise AssertionError("Reading an old result must not execute a different judger")

    monkeypatch.setattr(evaluation_adjudications, "adjudicate_original_case", no_new_judgment)
    archived = await f.service.get(f.x.f.subject, original.receipt.document.result_id)
    assert archived.receipt == original.receipt and archived.judgment == original.judgment
    assert archived.freshness == "changed_since_collection"
    assert f.x.content_reads == f.x.cost_reads == 720
    assert {m: len(v) for m, v in f.x.f.rows.items()} == before
    f.x.f.denied_actions.add("task:read")
    with pytest.raises(AuthorizationDenied):
        await f.service.get(f.x.f.subject, original.receipt.document.result_id)


async def test_old_result_source_recheck_detects_mutation_during_second_full_read(
    tmp_path: Path,
) -> None:
    rules = pinned_evaluation_rules()
    assert rules.observer_code is not None
    f = await ResultFixture.create(tmp_path, rules=rules)
    original = await f.service.capture(f.x.f.subject, f.request, "stable-archive")
    changed = evaluation_rules(changed_pin(rules.observer_code))
    f.x.service._current_rules = lambda: changed
    first = sorted(f.x.cases.values(), key=lambda v: (v.native.round_number, v.native.case_id))[0]

    def mutate(count: int, _: EvaluationCaseNativeSources) -> None:
        if count == 362:
            first.contents = first.contents.model_copy(update={"verifier_checksum": "f" * 64})

    f.x.after_cost = mutate
    with pytest.raises(InvalidMutation, match="Original sources changed"):
        await f.service.get(f.x.f.subject, original.receipt.document.result_id)
    assert len(f.x.f.rows[EvaluationResult]) == 1


async def test_worker_and_dispatcher_defaults_use_installed_code_reader() -> None:
    from typing import cast

    from gridcrew_application import AuthorizationService
    from gridcrew_config import Settings
    from gridcrew_dispatcher.factory import task_start_qualification
    from gridcrew_persistence.evaluation_task_start import SqlEvaluationTaskStartQualification
    from gridcrew_persistence.formal_task_start import (
        SqlAssembledTaskStartQualification,
        SqlFormalTaskStartQualification,
    )
    from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
    from gridcrew_worker_agent.evaluation_adjudications import evaluation_adjudications
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
        s3_access_key=SecretStr("fixture"),
        s3_secret_key=SecretStr("fixture"),
    )
    try:
        judge = evaluation_adjudications(settings, engine, cast(Client, object()))
        assert judge._current_rules is pinned_evaluation_rules
        gate = task_start_qualification(settings, engine, cast(AuthorizationService, object()))
        assert isinstance(gate, SqlAssembledTaskStartQualification)
        assert isinstance(gate.evaluation, SqlEvaluationTaskStartQualification)
        assert isinstance(gate.formal, SqlFormalTaskStartQualification)
        assert gate.evaluation._current_rules is pinned_evaluation_rules
        assert isinstance(gate.evaluation._journal_admission, GatewayEvaluationJournalReader)
    finally:
        await engine.dispose()


async def test_api_default_suite_and_candidate_preview_use_same_installed_code_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from gridcrew_api import runtime as api_runtime
    from gridcrew_config import Environment, Settings
    from pydantic import SecretStr

    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: SimpleNamespace(shutdown=lambda: None)
    )
    runtime = api_runtime.InfrastructureRuntime(
        Settings(
            env=Environment.TEST,
            database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
            s3_access_key=SecretStr("fixture"),
            s3_secret_key=SecretStr("fixture"),
        )
    )
    try:
        assert runtime.evaluation_suites._current_rules is pinned_evaluation_rules
        assert runtime.evaluation_candidate_plans._current_rules is pinned_evaluation_rules
        assert runtime.temporal_client is None
    finally:
        await runtime.close()

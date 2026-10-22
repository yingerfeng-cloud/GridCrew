"""Current authorization, immutable assignment and exact-chain checks around native collection."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import Task

from tests.fixtures.m3_evaluation_native_sources import NativeSourceFixture


@pytest.mark.parametrize(
    "change", ["none", "digest", "revision", "checksum", "operation", "deadline", "missing"]
)
async def test_next_run_uses_the_exact_actual_parent_agent_checkpoint(change: str) -> None:
    from gridcrew_contracts.evaluation_native import EvaluationNativeRun, EvaluationNativeTarget

    f = await NativeSourceFixture.create(generations=2)
    reference = TaskAgentContinuation(
        run_generation=2,
        parent_run_id=f.execution.first_run_id,
        preparation_operation_id=uuid4(),
        preparation_checksum="c" * 64,
        input_revision=2,
        input_digest="d" * 64,
        deadline=datetime.now(UTC) + timedelta(seconds=300),
    )
    original = f.read_run

    async def revised(target: EvaluationNativeTarget, **_: object) -> EvaluationNativeRun:
        snapshot = await original(target)
        if target.run_generation == 1:
            return snapshot.model_copy(update={"continued_agent_continuation": reference})
        assert (target.input_revision, target.input_digest) == (2, reference.input_digest)
        fields: dict[str, dict[str, object]] = {
            "digest": {"input_digest": "e" * 64},
            "revision": {"input_revision": 3},
            "checksum": {"preparation_checksum": "f" * 64},
            "operation": {"preparation_operation_id": uuid4()},
            "deadline": {"deadline": reference.deadline + timedelta(seconds=1)},
        }
        return snapshot.model_copy(
            update={
                "started_agent_continuation": None
                if change == "missing"
                else reference.model_copy(update=fields.get(change, {}))
            }
        )

    f.source_service._native = type("RevisedSource", (), {"read_run": staticmethod(revised)})()
    if change == "none":
        result = await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
        assert result.runs[0].target.input_revision == 1
        assert result.runs[1].target.input_revision == 2 and result.assessment == "not_scored"
    else:
        with pytest.raises(EvaluationNativeUnavailable):
            await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)


@pytest.mark.parametrize("generations", [1, 2])
async def test_source_collection_keeps_all_original_runs_and_creates_no_score_or_business_facts(
    generations: int,
) -> None:
    f = await NativeSourceFixture.create(generations=generations)
    before = {k: len(v) for k, v in f.rows.items()}
    result = await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
    assert result.assessment == "not_scored" and result.task_id == f.assignment.task_id
    assert len(result.runs) == len(f.targets) == generations
    assert result.runs[-1].status == "failed"
    assert all(t.input_digest == f.assignment.input_digest for t in f.targets)
    assert {k: len(v) for k, v in f.rows.items()} == before


@pytest.mark.parametrize("action", ["evaluation:read", "task:read", "execution:read"])
async def test_each_permission_is_required_before_native_history_is_requested(action: str) -> None:
    f = await NativeSourceFixture.create()
    f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
    assert not f.targets


@pytest.mark.parametrize("action", ["evaluation:read", "task:read", "execution:read"])
async def test_permissions_revoked_during_native_io_prevent_returning_the_source(
    action: str,
) -> None:
    f = await NativeSourceFixture.create()
    f.after_native = lambda: f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
    assert len(f.targets) == 1


@pytest.mark.parametrize("change", ["task", "workflow", "queue", "generation", "run", "parent"])
async def test_unrelated_or_incomplete_task_chains_never_trigger_native_requests(
    change: str,
) -> None:
    f = await NativeSourceFixture.create(generations=2)
    if change == "task":
        f.execution = replace(f.execution, task_id=uuid4())
    elif change == "workflow":
        f.execution = replace(f.execution, workflow_id="unrelated-native-task")
    elif change == "queue":
        f.execution = replace(f.execution, task_queue="unrelated-native-queue")
    elif change == "generation":
        f.execution = replace(f.execution, current_generation=3)
    elif change == "run":
        f.execution = replace(f.execution, current_run_id="unrecorded-latest")
    else:
        f.execution = replace(
            f.execution,
            runs=(f.execution.runs[0], replace(f.execution.runs[1], parent_run_id="wrong-parent")),
        )
    with pytest.raises(InvalidMutation):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
    assert not f.targets


async def test_altered_case_inputs_are_not_collected_under_the_original_dataset() -> None:
    f = await NativeSourceFixture.create()
    row = next(t for t in f.rows[Task] if t.id == f.assignment.task_id)
    row.input_manifest = {**row.input_manifest, "changed": True}
    row.input_digest = payload_checksum(row.input_manifest)
    with pytest.raises(InvalidMutation):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
    assert not f.targets


@pytest.mark.parametrize("change", ["target", "next", "new_run", "size"])
async def test_inconsistent_native_results_never_produce_a_partial_chain(change: str) -> None:
    f = await NativeSourceFixture.create(generations=2)
    f.wrong_target, f.wrong_next, f.force_continue = (
        change == "target",
        change == "next",
        change == "new_run",
    )
    f.history_size = 8388608 if change == "size" else 1
    with pytest.raises(EvaluationNativeUnavailable):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)


@pytest.mark.parametrize("change", ["chain", "inputs"])
async def test_post_read_changes_reject_the_old_source_snapshot(change: str) -> None:
    f = await NativeSourceFixture.create()

    def mutate() -> None:
        if change == "chain":
            f.execution = replace(
                f.execution, runs=(replace(f.execution.runs[0], close_status="failed"),)
            )
        else:
            row = next(t for t in f.rows[Task] if t.id == f.assignment.task_id)
            row.input_manifest = {**row.input_manifest, "changed": True}
            row.input_digest = payload_checksum(row.input_manifest)

    f.after_native = mutate
    with pytest.raises(EvaluationNativeUnavailable):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)


@pytest.mark.parametrize("error", [TimeoutError("private-sdk-error"), asyncio.CancelledError()])
async def test_timeout_is_bounded_and_cancellation_propagates_without_error_content(
    error: BaseException,
) -> None:
    f = await NativeSourceFixture.create()
    f.error = error
    with pytest.raises(
        asyncio.CancelledError
        if isinstance(error, asyncio.CancelledError)
        else EvaluationNativeUnavailable
    ) as rejected:
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)
    assert "private-sdk-error" not in str(rejected.value)


async def test_unknown_case_run_and_boolean_round_never_request_native_history() -> None:
    f = await NativeSourceFixture.create()
    for identity, round_number, case in (
        (f.identity, True, f.assignment.case_id),
        (f.identity, 1, "source_cite-N99"),
    ):
        with pytest.raises(InvalidMutation):
            await f.source_service.read_case(f.subject, identity, round_number, case)
    with pytest.raises(ResourceNotFound):
        await f.source_service.read_case(f.subject, uuid4(), 1, f.assignment.case_id)
    assert not f.targets


@pytest.mark.parametrize("field", ["first_run_id", "started_input_checksum", "memo_checksum"])
async def test_continuation_cannot_change_first_run_carried_input_or_memo(field: str) -> None:
    from gridcrew_contracts.evaluation_native import EvaluationNativeRun, EvaluationNativeTarget

    f = await NativeSourceFixture.create(generations=2)
    original = f.read_run

    async def altered(target: EvaluationNativeTarget, **_: object) -> EvaluationNativeRun:
        result = await original(target)
        if target.run_generation == 2:
            result = result.model_copy(
                update={field: "other-run" if field == "first_run_id" else "d" * 64}
            )
        return result

    f.source_service._native = type(
        "ChangedNativeSource", (), {"read_run": staticmethod(altered)}
    )()
    with pytest.raises(EvaluationNativeUnavailable):
        await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)


async def test_default_factory_installs_and_clears_actual_native_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from typing import cast

    from gridcrew_api import runtime as runtime_module
    from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
    from gridcrew_observability import create_noop_observability
    from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(
        runtime_module, "configure_observability", lambda _: create_noop_observability()
    )
    runtime = runtime_module.InfrastructureRuntime(generated_settings())
    client = cast(Client, SimpleNamespace(namespace="software-connection"))

    async def connect(*_: object, **__: object) -> Client:
        return client

    try:
        initial = runtime.evaluation_case_sources
        assert initial is None
        monkeypatch.setattr(Client, "connect", connect)
        await runtime._connect_temporal()
        source = runtime.evaluation_case_sources
        assert isinstance(source, EvaluationCaseNativeSourceService)
        assert (
            source._queries is runtime.evaluation_run_queries
            and source._executions is runtime.tasks
        )
        assert isinstance(source._native, TemporalEvaluationHistoryReader)
        assert source._native._client is client

        async def fail(*_: object, **__: object) -> Client:
            raise RuntimeError("private-connection-error")

        monkeypatch.setattr(Client, "connect", fail)
        await runtime._connect_temporal()
        assert runtime.evaluation_case_sources is None and runtime.temporal_client is None
    finally:
        await runtime.engine.dispose()
        runtime.observability.shutdown()

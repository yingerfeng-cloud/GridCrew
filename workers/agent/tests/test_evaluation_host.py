"""Native context rejection and default composition with no network or credential resolution."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationService, AuthorizationSubject
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_workflow import (
    EvaluationWorkflowIntent,
    EvaluationWorkflowService,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_OBSERVE,
    EVALUATION_QUEUE,
    EVALUATION_WORKFLOW,
    EVALUATION_WORKFLOW_QUEUE,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_workflow_id,
)
from gridcrew_dispatcher.factory import evaluation_workflow_authority
from gridcrew_domain import ActorType
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_temporal_workflows.evaluation_execution import (
    TemporalEvaluationWorkflowVerifier,
    evaluation_memo,
)
from gridcrew_worker_agent.evaluation import EvaluationActivities, evaluation_activities
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError


def host(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[EvaluationActivities, Any, EvaluationWorkflowReference, AsyncMock]:
    run = uuid4()
    ref = EvaluationWorkflowReference(
        tenant_id=uuid4(), run_id=run, command_id=evaluation_command_id(run), run_checksum="a" * 64
    )
    subject = AuthorizationSubject(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.TRUSTED_SYSTEM,
        ref.tenant_id,
        "fixture",
        "correlation",
        "trace",
    )
    intent = EvaluationWorkflowIntent(ref, subject, datetime.now(UTC) + timedelta(hours=1))
    info = SimpleNamespace(
        is_local=False,
        task_token=b"explicit-test-token",
        activity_type=EVALUATION_OBSERVE,
        activity_id="1",
        task_queue=EVALUATION_QUEUE,
        namespace="test",
        workflow_namespace="test",
        workflow_type=EVALUATION_WORKFLOW,
        workflow_id=evaluation_workflow_id(ref.tenant_id, run),
        workflow_run_id=str(uuid4()),
        attempt=1,
        retry_policy=RetryPolicy(maximum_attempts=3),
        heartbeat_timeout=timedelta(seconds=30),
        start_to_close_timeout=timedelta(seconds=720),
        schedule_to_close_timeout=timedelta(seconds=2400),
    )
    monkeypatch.setattr("gridcrew_worker_agent.evaluation.activity.in_activity", lambda: True)
    monkeypatch.setattr("gridcrew_worker_agent.evaluation.activity.info", lambda: info)
    monkeypatch.setattr("gridcrew_worker_agent.evaluation.activity.heartbeat", lambda *a: None)
    invoke = AsyncMock()
    verifier = cast(
        TemporalEvaluationWorkflowVerifier,
        SimpleNamespace(client=SimpleNamespace(namespace="test"), verify=AsyncMock()),
    )
    result = EvaluationActivities(
        SimpleNamespace(load=AsyncMock(return_value=intent)),
        verifier,
        cast(EvaluationWorkflowService, SimpleNamespace(observe=invoke)),
    )
    return result, info, ref, invoke


@pytest.mark.parametrize(
    "field,value",
    [
        ("is_local", True),
        ("task_token", b""),
        ("namespace", "wrong"),
        ("workflow_namespace", "wrong"),
        ("workflow_type", "wrong"),
        ("workflow_id", "wrong"),
        ("workflow_run_id", None),
        ("task_queue", "wrong"),
        ("attempt", 4),
        ("retry_policy", RetryPolicy(maximum_attempts=0)),
        ("heartbeat_timeout", None),
        ("start_to_close_timeout", timedelta(seconds=721)),
        ("schedule_to_close_timeout", timedelta(seconds=2401)),
    ],
)
async def test_invalid_native_context_fails_before_intent_or_source_access(
    monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    handler, info, ref, invoke = host(monkeypatch)
    setattr(info, field, value)
    with pytest.raises(ApplicationError) as caught:
        await handler.observe(ref)
    assert caught.value.non_retryable
    invoke.assert_not_awaited()
    handler.intents.load.assert_not_awaited()  # type: ignore[attr-defined]


async def test_native_provenance_failure_never_touches_collector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _, ref, invoke = host(monkeypatch)
    handler.verifier.verify.side_effect = ValueError("private native mismatch")  # type: ignore[attr-defined]
    with pytest.raises(ApplicationError) as caught:
        await handler.observe(ref)
    assert caught.value.non_retryable and "private native" not in str(caught.value)
    invoke.assert_not_awaited()


async def test_optional_sdk_info_still_requires_exact_native_history_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_contracts.evaluation_workflow import EvaluationWorkflowProgress

    handler, info, ref, invoke = host(monkeypatch)
    info.retry_policy = info.workflow_namespace = None
    invoke.return_value = EvaluationWorkflowProgress(reference=ref, all_parents_closed=False)
    assert not (await handler.observe(ref)).all_parents_closed
    assert handler.verifier.verify.await_count == 2  # type: ignore[attr-defined]


async def test_closed_native_workflow_cannot_authorize_a_late_activity_source_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, ref, _ = host(monkeypatch)
    description = SimpleNamespace(
        id=evaluation_workflow_id(ref.tenant_id, ref.run_id),
        namespace="test",
        run_id="exact-run",
        workflow_type=EVALUATION_WORKFLOW,
        task_queue=EVALUATION_WORKFLOW_QUEUE,
        memo=AsyncMock(return_value=evaluation_memo(ref)),
        history_length=10,
        status=WorkflowExecutionStatus.COMPLETED,
    )
    handle = SimpleNamespace(
        describe=AsyncMock(return_value=description), fetch_history=AsyncMock()
    )
    verifier = TemporalEvaluationWorkflowVerifier(
        cast(Client, SimpleNamespace(namespace="test", get_workflow_handle=lambda *a, **k: handle))
    )
    with pytest.raises(ValueError, match="persisted source"):
        await verifier.verify(
            ref, run_id="exact-run", activity_id="1", activity_type=EVALUATION_OBSERVE
        )
    handle.fetch_history.assert_not_awaited()


async def test_default_worker_and_dispatcher_share_real_factories_and_installed_code() -> None:
    settings = Settings(  # type: ignore[call-arg]  # BaseSettings supports this runtime-only option.
        _env_file=None,
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
        s3_access_key=SecretStr("fixture"),
        s3_secret_key=SecretStr("fixture"),
    )
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        client = cast(Client, SimpleNamespace(namespace="factory-test"))
        handler = evaluation_activities(settings, engine, client)
        assert isinstance(handler.intents, SqlEvaluationWorkflowIntents)
        assert isinstance(handler.verifier, TemporalEvaluationWorkflowVerifier)
        assert handler.service.authority.current_rules is pinned_evaluation_rules
        assert handler.service.closings._fences is not None
        authority = evaluation_workflow_authority(
            settings, engine, cast(AuthorizationService, object())
        )
        assert (
            authority.current_rules is pinned_evaluation_rules and authority.environment == "test"
        )
    finally:
        await engine.dispose()

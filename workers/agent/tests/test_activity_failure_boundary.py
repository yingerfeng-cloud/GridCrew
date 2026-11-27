"""Actual host methods and locked failure codec with explicit software source ports."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.employee_publications import EmployeePublicationService
from gridcrew_application.evaluation_workflow import EvaluationWorkflowService
from gridcrew_contracts.employee_publications import (
    PUBLICATION_COMMIT,
    PUBLICATION_QUEUE,
    PUBLICATION_WORKFLOW,
    PublicationWorkflowReference,
    publication_command_id,
    publication_workflow_id,
)
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_CLOSE,
    EVALUATION_OBSERVE,
    EVALUATION_QUEUE,
    EVALUATION_SAVE,
    EVALUATION_WORKFLOW,
    EvaluationWorkflowClosing,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_workflow_id,
)
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.employee_publication_execution import (
    TemporalPublicationWorkflowVerifier,
)
from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier
from gridcrew_worker_agent.employee_publication import EmployeePublicationActivities
from gridcrew_worker_agent.evaluation import EvaluationActivities
from temporalio import activity
from temporalio.api.failure.v1 import Failure
from temporalio.common import RetryPolicy
from temporalio.converter import DefaultFailureConverter
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory, CancelledError

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture

MARKER = "synthetic-m3-private-activity-diagnostic"
type Kind = Literal["observe", "close", "save", "publication"]
KINDS: tuple[Kind, ...] = ("observe", "close", "save", "publication")


@dataclass
class Host:
    call: Callable[[], Awaitable[Any]]
    load: AsyncMock
    verify: AsyncMock
    work: AsyncMock
    intent: Any
    component: str


def host(monkeypatch: pytest.MonkeyPatch, kind: Kind) -> Host:
    operation = uuid4()
    is_publication = kind == "publication"
    ref: Any = (
        PublicationWorkflowReference(
            tenant_id=uuid4(),
            operation_id=operation,
            release_id=uuid4(),
            request_checksum="a" * 64,
            command_id=publication_command_id(operation),
        )
        if is_publication
        else EvaluationWorkflowReference(
            tenant_id=uuid4(),
            run_id=operation,
            command_id=evaluation_command_id(operation),
            run_checksum="a" * 64,
        )
    )
    intent = SimpleNamespace(
        reference=ref,
        subject=object(),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        operation=object(),
        first_run_id="first-run",
        acknowledged_run_id="first-run",
    )
    name, short, total = (
        (PUBLICATION_COMMIT, 10800, 32800)
        if is_publication
        else {
            "observe": (EVALUATION_OBSERVE, 720, 2400),
            "close": (EVALUATION_CLOSE, 1560, 4800),
            "save": (EVALUATION_SAVE, 5400, 16400),
        }[kind]
    )
    info = SimpleNamespace(
        is_local=False,
        task_token=b"owned-software-context",
        activity_type=name,
        activity_id="verify-and-publish" if is_publication else "1",
        task_queue=PUBLICATION_QUEUE if is_publication else EVALUATION_QUEUE,
        namespace="test",
        workflow_namespace="test",
        workflow_run_id="current-run",
        workflow_type=PUBLICATION_WORKFLOW if is_publication else EVALUATION_WORKFLOW,
        workflow_id=(publication_workflow_id if is_publication else evaluation_workflow_id)(
            ref.tenant_id, operation
        ),
        attempt=1,
        heartbeat_details=(),
        retry_policy=RetryPolicy(maximum_attempts=3),
        heartbeat_timeout=timedelta(seconds=30),
        start_to_close_timeout=timedelta(seconds=short),
        schedule_to_close_timeout=timedelta(seconds=total),
    )
    monkeypatch.setattr(activity, "in_activity", lambda: True)
    monkeypatch.setattr(activity, "info", lambda: info)
    monkeypatch.setattr(activity, "heartbeat", lambda *args: None)
    load, verify, work = (
        AsyncMock(return_value=intent),
        AsyncMock(),
        AsyncMock(return_value="sentinel"),
    )
    verifier = SimpleNamespace(client=SimpleNamespace(namespace="test"), verify=verify)
    call: Callable[[], Awaitable[Any]]
    if is_publication:
        publication = EmployeePublicationActivities(
            SimpleNamespace(load=load),
            cast(TemporalPublicationWorkflowVerifier, verifier),
            cast(EmployeePublicationService, SimpleNamespace(execute=work)),
        )
        call = partial(publication.publish, ref)
    else:
        evaluation = EvaluationActivities(
            SimpleNamespace(load=load),
            cast(TemporalEvaluationWorkflowVerifier, verifier),
            cast(EvaluationWorkflowService, SimpleNamespace(**{kind: work})),
        )
        if kind == "observe":
            call = partial(evaluation.observe, ref)
        elif kind == "close":
            call = partial(evaluation.close, ref)
        else:
            closing = EvaluationWorkflowClosing(reference=ref, journal_collection_id=uuid4())
            call = partial(evaluation.save, closing)
    return Host(call, load, verify, work, intent, "Publication" if is_publication else "Evaluation")


def failure(error: BaseException) -> Failure:
    result = Failure()
    DATA_CONVERTER.failure_converter.to_failure(error, DATA_CONVERTER.payload_converter, result)
    return result


@pytest.mark.parametrize(("attempt", "read_seconds"), [(5400, 4800), (10800, 10200), (9000, None)])
async def test_only_registered_save_windows_reach_the_source(
    monkeypatch: pytest.MonkeyPatch, attempt: int, read_seconds: int | None
) -> None:
    target = host(monkeypatch, "save")
    monkeypatch.setattr(activity.info(), "start_to_close_timeout", timedelta(seconds=attempt))
    if read_seconds is None:
        with pytest.raises(ApplicationError) as error:
            await target.call()
        assert error.value.non_retryable
        target.work.assert_not_awaited()
    else:
        assert await target.call() == "sentinel"
        assert target.work.await_args is not None
        assert target.work.await_args.kwargs["source_timeout_seconds"] == read_seconds


@pytest.mark.parametrize("change", ["first_attempt", "other_closing", "invalid_bytes"])
async def test_native_round_checkpoint_requires_the_same_retried_activity(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    target = host(monkeypatch, "save")
    info = activity.info()
    previous = {
        "closing": {
            "reference": target.intent.reference.model_dump(mode="json"),
            "journal_collection_id": str(uuid4()),
        },
        "rounds": [
            {
                "artifact": {
                    "artifact_id": str(uuid4()),
                    "artifact_version": 1,
                    "checksum": "a" * 64,
                },
                "upload_evidence_id": str(uuid4()),
                "uploaded_by": str(uuid4()),
                "size_bytes": 1,
            }
        ],
    }
    monkeypatch.setattr(info, "attempt", 1 if change == "first_attempt" else 2)
    monkeypatch.setattr(info, "heartbeat_details", ({} if change == "invalid_bytes" else previous,))
    with pytest.raises(ApplicationError) as stopped:
        await target.call()
    assert stopped.value.type == "EvaluationSourceRejected" and stopped.value.non_retryable
    target.work.assert_not_awaited()


async def test_save_reports_an_expired_source_read_without_exporting_private_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = await JudgmentFixture.create(tmp_path)
    target = host(monkeypatch, "save")
    original_timeout = asyncio.timeout

    async def waiting(*_: object) -> None:
        await asyncio.Event().wait()

    async def read(*_: object, **_options: object) -> None:
        with monkeypatch.context() as source:
            source.setattr(asyncio, "timeout", lambda seconds: original_timeout(0))
            source.setattr(fixture.service, "_permissions", waiting)
            await fixture.service.read_run(
                fixture.f.subject, fixture.f.identity, fixture.journal.closing.collection_id
            )

    target.work.side_effect = read
    with pytest.raises(ApplicationError) as caught:
        await target.call()
    native = failure(caught.value)
    assert native.application_failure_info.type == "EvaluationSourceTimeout"
    assert native.application_failure_info.non_retryable
    assert native.message == "Evaluation verification of original sources timed out"
    assert not native.HasField("cause") and not native.application_failure_info.details.payloads
    assert target.work.await_count == 1


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "phase",
    ["initial_intent", "before_native", "service", "after_intent", "after_native", "heartbeat"],
)
async def test_every_source_fence_returns_a_bounded_failure_without_changing_original(
    monkeypatch: pytest.MonkeyPatch,
    kind: Kind,
    phase: str,
) -> None:
    target = host(monkeypatch, kind)
    original = RuntimeError(MARKER)
    cause = ValueError("private-cause-" + MARKER)
    original.__cause__ = cause
    assert MARKER.encode() in failure(original).SerializeToString()
    if phase == "initial_intent":
        target.load.side_effect = original
    elif phase == "before_native":
        target.verify.side_effect = original
    elif phase == "service":
        target.work.side_effect = original
    elif phase == "after_intent":
        target.load.side_effect = [
            target.intent,
            *([target.intent] if kind == "publication" else []),
            original,
        ]
    elif phase == "after_native":
        target.verify.side_effect = [None, original]
    else:
        monkeypatch.setattr(activity, "heartbeat", lambda: (_ for _ in ()).throw(original))
    before = asyncio.all_tasks()
    with pytest.raises(ApplicationError) as caught:
        await target.call()
    error = caught.value
    assert error.type == f"GridCrew{target.component}ActivityFailed" and not error.non_retryable
    context = error.__context__
    if phase == "heartbeat":
        assert context is not None
        context = context.__context__
    assert context is original and error.__suppress_context__
    assert original.args == (MARKER,) and original.__cause__ is cause
    raw = failure(error)
    assert not raw.HasField("cause") and not raw.application_failure_info.details.payloads
    assert MARKER.encode() not in raw.SerializeToString()
    assert target.work.await_count <= 1 and asyncio.all_tasks() <= before
    assert type(DATA_CONVERTER.failure_converter) is DefaultFailureConverter


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("permanent", [False, True])
@pytest.mark.parametrize("phase", ["service", "heartbeat"])
async def test_sdk_retry_metadata_is_preserved_without_type_details_or_cached_failure(
    monkeypatch: pytest.MonkeyPatch,
    kind: Kind,
    permanent: bool,
    phase: str,
) -> None:
    target = host(monkeypatch, kind)
    original = ApplicationError(
        MARKER,
        {"private": MARKER},
        type=MARKER,
        non_retryable=permanent,
        next_retry_delay=timedelta(milliseconds=250),
        category=ApplicationErrorCategory.BENIGN,
    )
    cached = failure(original)
    original = cast(
        ApplicationError,
        DATA_CONVERTER.failure_converter.from_failure(cached, DATA_CONVERTER.payload_converter),
    )
    original_bytes = cached.SerializeToString()
    if phase == "service":
        target.work.side_effect = original
    else:

        def beat() -> None:
            raise original

        monkeypatch.setattr(activity, "heartbeat", beat)
    with pytest.raises(ApplicationError) as caught:
        await target.call()
    result = failure(caught.value)
    assert result.application_failure_info.non_retryable is permanent
    assert result.application_failure_info.next_retry_delay.ToTimedelta() == timedelta(
        milliseconds=250
    )
    assert caught.value.category == ApplicationErrorCategory.BENIGN
    assert MARKER.encode() not in result.SerializeToString()
    assert original.failure is not None and original.failure.SerializeToString() == original_bytes


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("primary", ["none", "rejected", "async_cancel", "sdk_cancel"])
async def test_background_pulse_failure_cannot_mask_primary_rejection_or_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    kind: Kind,
    primary: str,
) -> None:
    target = host(monkeypatch, kind)
    owner = asyncio.current_task()
    pulse_failed = asyncio.Event()
    pulse_error = RuntimeError(MARKER)

    def beat() -> None:
        if asyncio.current_task() is not owner:
            pulse_failed.set()
            raise pulse_error

    primary_error: BaseException | None = {
        "none": None,
        "rejected": AuthorizationDenied(MARKER),
        "async_cancel": asyncio.CancelledError(MARKER),
        "sdk_cancel": CancelledError(MARKER),
    }[primary]

    async def work(*args: Any, **kwargs: Any) -> str:
        await asyncio.wait_for(pulse_failed.wait(), timeout=2)
        if primary_error is not None:
            raise primary_error
        return "sentinel"

    target.work.side_effect = work
    monkeypatch.setattr(activity, "heartbeat", beat)
    before = asyncio.all_tasks()
    if primary in {"async_cancel", "sdk_cancel"}:
        assert primary_error is not None
        with pytest.raises(type(primary_error)) as canceled:
            await target.call()
        assert canceled.value is primary_error
    else:
        with pytest.raises(ApplicationError) as caught:
            await target.call()
        if primary == "rejected":
            assert caught.value.type == target.component + "SourceRejected"
            assert caught.value.non_retryable and caught.value.__context__ is primary_error
        else:
            assert caught.value.type == f"GridCrew{target.component}ActivityFailed"
            assert not caught.value.non_retryable
        assert MARKER.encode() not in failure(caught.value).SerializeToString()
    assert target.work.await_count == 1 and asyncio.all_tasks() <= before


@pytest.mark.parametrize("kind", KINDS)
async def test_heartbeat_value_error_is_not_misclassified_as_permanent_source_rejection(
    monkeypatch: pytest.MonkeyPatch,
    kind: Kind,
) -> None:
    target = host(monkeypatch, kind)

    def beat() -> None:
        raise ValueError(MARKER)

    monkeypatch.setattr(activity, "heartbeat", beat)
    with pytest.raises(ApplicationError) as caught:
        await target.call()
    assert caught.value.type == f"GridCrew{target.component}ActivityFailed"
    assert not caught.value.non_retryable
    assert MARKER.encode() not in failure(caught.value).SerializeToString()
    target.load.assert_not_awaited()
    target.work.assert_not_awaited()

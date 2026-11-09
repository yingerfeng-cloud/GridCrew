"""SDK interceptor ports and task-local observers only; never connect/start Temporal."""

import asyncio
import copy
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from gridcrew_observability import privacy_temporal as m
from temporalio import activity
from temporalio.worker import ExecuteActivityInput


def native() -> Any:
    return SimpleNamespace(
        namespace="synthetic-namespace",
        workflow_id="original-workflow",
        workflow_run_id="original-physical-run",
        activity_id="original-activity",
        attempt=2,
        activity_type="original-code",
        task_queue="owned-queue",
        task_token=b"secret-task-token-must-not-be-read",
    )


def setup(monkeypatch: Any) -> tuple[Any, list[Any], list[Any], Any]:
    events = []
    observers = []

    @contextmanager
    def observer_factory() -> Any:
        observer = SimpleNamespace(check_count=1, unavailable_codes=(), value=False)
        observer.envelope = lambda: SimpleNamespace(
            model_dump=lambda **_: {
                "checks": [{"allowed": observer.value, "action": "artifact:read"}]
            }
        )
        observers.append(observer)
        yield observer

    channel = SimpleNamespace(
        emit=lambda kind, payload, raw: events.append((kind, copy.deepcopy(payload), raw))
    )
    monkeypatch.setattr(activity, "info", native)
    owner = m.ActivityAuthorizationInterceptor(channel, observer_factory, enabled=True)
    request = ExecuteActivityInput(
        fn=lambda: None,
        args=({"forged_task_id": "caller-metadata-not-read"},),
        executor=None,
        headers={},
    )
    return owner, events, observers, request


def test_default_disabled_before_channel_observer_or_SDK_access() -> None:
    with pytest.raises(ValueError, match="disabled"):
        m.ActivityAuthorizationInterceptor(
            None, lambda: pytest.fail("observer must not be constructed")
        )


async def test_actual_native_identity_and_original_denied_decision_without_input_or_task_token(
    monkeypatch: Any,
) -> None:
    owner, events, observers, request = setup(monkeypatch)
    original = object()

    async def run(value: Any) -> Any:
        assert value is request
        assert m.current_observed_activity_authorization() is observers[0]
        return original

    actual = await owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
        request
    )
    assert actual is original and m.current_observed_activity_authorization() is None
    kind, payload, raw = events[0]
    assert kind == "activity_authorization" and payload["native_activity"]["attempt"] == 2
    assert payload["gaps"] == [] and b'"allowed":false' in raw
    assert "secret-task-token" not in repr(events) and "forged_task_id" not in repr(events)
    assert not payload["scope_completeness_claimed"]


@pytest.mark.parametrize(
    "failure", [RuntimeError("private exception must not be archived"), asyncio.CancelledError()]
)
async def test_exception_or_cancellation_identity_preserved_and_final_original_recorded(
    monkeypatch: Any, failure: BaseException
) -> None:
    owner, events, _, request = setup(monkeypatch)

    async def run(_: Any) -> None:
        raise failure

    with pytest.raises(type(failure)) as actual:
        await owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
            request
        )
    assert actual.value is failure and events[0][1]["outcome"] == "raised"
    assert "private exception must not be archived" not in repr(events)
    assert m.current_observed_activity_authorization() is None


@pytest.mark.parametrize("damage", ["none", "gap", "count", "bound"])
async def test_missing_or_incomplete_observer_is_not_empty_authorization_success(
    monkeypatch: Any, damage: str
) -> None:
    owner, events, observers, request = setup(monkeypatch)

    async def run(_: Any) -> int:
        current = observers[-1]
        if damage == "none":
            current.envelope = lambda: None
        elif damage == "gap":
            current.unavailable_codes = ("original_missing",)
        elif damage == "count":
            current.check_count = 2
        else:
            current.check_count = 8193
        return 42

    assert (
        await owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
            request
        )
        == 42
    )
    assert events[0][1]["gaps"] and owner.unavailable_codes


async def test_sink_or_observer_failure_cannot_replace_business_result(monkeypatch: Any) -> None:
    owner, _, _, request = setup(monkeypatch)
    owner.channel.emit = lambda *_: (_ for _ in ()).throw(OSError("sink"))

    async def run(_: Any) -> int:
        return 42

    assert (
        await owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
            request
        )
        == 42
    )
    assert "activity_authorization_sink_failed" in owner.unavailable_codes


@pytest.mark.parametrize("stage", ["enter", "exit"])
async def test_observer_lifecycle_failure_preserves_business_result_and_task_local_cleanup(
    monkeypatch: Any, stage: str
) -> None:
    owner, events, _, request = setup(monkeypatch)
    observer = SimpleNamespace(
        check_count=0,
        unavailable_codes=(),
        envelope=lambda: SimpleNamespace(model_dump=lambda **_: {"checks": []}),
    )

    class Manager:
        def __enter__(self) -> Any:
            if stage == "enter":
                raise RuntimeError("observer enter failure")
            return observer

        def __exit__(self, *args: Any) -> None:
            if stage == "exit":
                raise RuntimeError("observer exit failure")

    owner.observer_factory = Manager

    async def run(_: Any) -> int:
        return 42

    assert (
        await owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
            request
        )
        == 42
    )
    assert f"activity_authorization_observer_{stage}_failed" in events[0][1]["gaps"]
    assert m.current_observed_activity_authorization() is None


async def test_native_identity_unavailable_remains_unassigned_without_falling_back_to_input(
    monkeypatch: Any,
) -> None:
    owner, events, _, request = setup(monkeypatch)
    monkeypatch.setattr(activity, "info", lambda: (_ for _ in ()).throw(RuntimeError("not native")))

    async def run(_: Any) -> int:
        return 42

    assert (
        await owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
            request
        )
        == 42
    )
    assert events[0][1]["native_activity"] is None
    assert "activity_native_identity_unavailable" in events[0][1]["gaps"]


async def test_concurrent_activities_have_distinct_task_local_observers_and_restore_context(
    monkeypatch: Any,
) -> None:
    owner, events, _, request = setup(monkeypatch)
    seen = []

    async def run(_: Any) -> int:
        observed = m.current_observed_activity_authorization()
        seen.append(observed)
        await asyncio.sleep(0)
        assert m.current_observed_activity_authorization() is observed
        return len(seen)

    await asyncio.gather(
        *(
            owner.intercept_activity(SimpleNamespace(execute_activity=run)).execute_activity(
                request
            )
            for _ in range(2)
        )
    )
    assert len(events) == 2 and seen[0] is not seen[1]
    assert m.current_observed_activity_authorization() is None

"""SQL registration rejection cannot masquerade as an entered preview send."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_temporal_workflows.constants import TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import PUBLICATION_PREVIEW
from gridcrew_worker_tool.publication_preview_activities import TaskPublicationPreviewActivities
from sqlalchemy.exc import IntegrityError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tests.fixtures.m3_publication_previews import PreviewFixture

CANARY = "private-sql-parameters-request-key-customer-data"


@pytest.mark.parametrize("sqlstate", ["23514", "08006", CANARY])
async def test_registration_sql_failure_preserves_safe_source_and_zero_gateway_entry(
    monkeypatch: pytest.MonkeyPatch, sqlstate: str
) -> None:
    fixture = await PreviewFixture.create(monkeypatch)
    driver = RuntimeError(CANARY)
    cast(Any, driver).sqlstate = sqlstate
    failure = IntegrityError(CANARY, {"request": CANARY}, driver)
    prepare, preflight = AsyncMock(side_effect=failure), AsyncMock()
    monkeypatch.setattr(fixture.store, "prepare", prepare)
    monkeypatch.setattr(fixture.evidence, "preflight", preflight)
    gateway = Mock(side_effect=AssertionError("registration cannot enter the Gateway"))
    monkeypatch.setattr(
        "gridcrew_worker_tool.publication_preview_activities.DocumentPublicationGateway", gateway
    )
    monkeypatch.setattr(activity, "in_activity", lambda: True)
    monkeypatch.setattr(
        activity,
        "info",
        lambda: SimpleNamespace(
            is_local=False, task_queue=TASK_TOOL_TASK_QUEUE, activity_type=PUBLICATION_PREVIEW
        ),
    )
    monkeypatch.setattr(activity, "heartbeat", Mock())
    with pytest.raises(ApplicationError) as rejected:
        await TaskPublicationPreviewActivities(fixture.executor).preview(fixture.request)
    error = rejected.value
    assert error.type == "GridCrewInvalidTaskFact" and error.non_retryable
    details = error.details[0]
    assert details["profile"] == "gridcrew.publication.preview-rejection.v1"
    assert details["phase"] == "registration" and details["gateway_dispatch_entered"] is False
    assert details["sqlstate"] == (sqlstate if sqlstate != CANARY else None)
    assert details["source"]["profile"] == "gridcrew.capability.rejection-source.v1"
    assert details["source"]["module"] == "gridcrew_worker_tool.publication_preview_activities"
    assert details["source"]["function"] == "execute"
    assert CANARY not in str(error) + json.dumps(details)
    assert error.__cause__ is None
    prepare.assert_awaited_once_with(fixture.request)
    preflight.assert_not_awaited()
    gateway.assert_not_called()
    assert fixture.credential_calls == 0


async def test_later_failure_retains_existing_durable_outcome_inspection_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await PreviewFixture.create(monkeypatch)
    monkeypatch.setattr(fixture.evidence, "preflight", AsyncMock(side_effect=RuntimeError(CANARY)))
    monkeypatch.setattr(activity, "in_activity", lambda: True)
    monkeypatch.setattr(
        activity,
        "info",
        lambda: SimpleNamespace(
            is_local=False, task_queue=TASK_TOOL_TASK_QUEUE, activity_type=PUBLICATION_PREVIEW
        ),
    )
    monkeypatch.setattr(activity, "heartbeat", Mock())
    with pytest.raises(ApplicationError) as rejected:
        await TaskPublicationPreviewActivities(fixture.executor).preview(fixture.request)
    assert rejected.value.type == "GridCrewToolOutcomeUnresolved"
    assert rejected.value.non_retryable and not rejected.value.details
    assert CANARY not in str(rejected.value)
    assert fixture.credential_calls == 0

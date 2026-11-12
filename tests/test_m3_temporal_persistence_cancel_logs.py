"""Real synthetic-window regression vector; no native completeness is inferred."""

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from gridcrew_observability.privacy_infrastructure_logs import (
    InfrastructureLogReport,
    inspect_infrastructure_logs,
)

from tests.test_m3_infrastructure_log_semantics import context, line

FIXTURE = Path(__file__).parent / "fixtures/m3_temporal_task_queue_cancel.json"


def original() -> dict[str, object]:
    return cast(dict[str, object], json.loads(FIXTURE.read_text()))


def inspect(
    value: dict[str, object], *, queues: tuple[str, ...] = ("gridcrew.artifact.default",)
) -> InfrastructureLogReport:
    return inspect_infrastructure_logs(
        "temporal",
        "stdout",
        line(json.dumps(value)),
        replace(context("temporal"), temporal_task_queues=queues),
    )


def test_actual_public_cancel_stack_is_metadata_only_with_bound_original_queue() -> None:
    result = inspect(original())
    assert result.status == "verified"
    assert not result.unavailable_codes and not result.violation_codes
    assert result.source_completeness_proven is False


@pytest.mark.parametrize("queues", [(), ("other-unrelated-queue",)])
def test_cancel_message_cannot_grant_its_own_queue(queues: tuple[str, ...]) -> None:
    result = inspect(original(), queues=queues)
    assert result.status == "unavailable"
    assert "temporal_queue_identity_not_native_bound" in result.unavailable_codes


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": "ListTaskQueue"},
        {"error-type": "serviceerror.Internal"},
        {
            "logging-call-at": "/home/runner/work/temporal/temporal/"
            "common/persistence/persistence_metric_clients.go:1462"
        },
        {"level": "warn"},
        {"stacktrace": "unclassified stack"},
        {"payload": "unreviewed content"},
        {"stacktrace": "x" * 16385},
    ],
)
def test_unreviewed_metadata_does_not_become_a_public_cancellation(
    changes: dict[str, object],
) -> None:
    assert inspect({**original(), **changes}).status != "verified"


@pytest.mark.parametrize(
    "before,after",
    [
        ("context canceled", "context deadline exceeded"),
        ("context canceled", "context canceled with private text"),
        ("gridcrew.artifact.default", "unregistered-queue"),
        ("/3 of type", "/0 of type"),
        ("/3 of type", "/\uff13 of type"),
        ("of type Activity", "of type Unreviewed"),
    ],
)
def test_only_exact_public_error_parameters_and_native_partitions_are_accepted(
    before: str,
    after: str,
) -> None:
    value = original()
    value["error"] = str(value["error"]).replace(before, after)
    assert inspect(value).status == "unavailable"


@pytest.mark.parametrize("damage", ["reorder", "shorten", "append", "line", "root"])
def test_cancel_stack_is_the_exact_pinned_public_path(damage: str) -> None:
    value = original()
    stack = str(value["stacktrace"])
    rows = stack.splitlines()
    if damage == "reorder":
        rows[:4] = rows[2:4] + rows[:2]
    elif damage == "shorten":
        rows = rows[:-2]
    elif damage == "append":
        rows += rows[:2]
    elif damage == "line":
        rows[1] = rows[1].replace(":158", ":159")
    else:
        rows[1] = rows[1].replace("/home/runner/", "/unknown/build/")
    value["stacktrace"] = "\n".join(rows)
    assert inspect(value).status == "unavailable"

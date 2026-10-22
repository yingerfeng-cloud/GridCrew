"""Formal Schedule contracts and offline migration shape, not PostgreSQL acceptance."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_contracts.formal_schedules import (
    CreateFormalScheduleRequest,
    FormalScheduleOccurrenceOrigin,
    ReviseFormalScheduleRequest,
    formal_schedule_request_checksum,
)
from gridcrew_contracts.schedules import (
    FormalScheduleTaskTemplate,
    ScheduleTaskTemplate,
    ScheduleWorkflowInput,
    parse_schedule_input_template,
)
from gridcrew_persistence.formal_schedule_models import FormalScheduleRevisionBinding
from gridcrew_persistence.formal_schedule_sources import occurrence_identity
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.schema import CreateTable

from tests.test_m3_formal_task_schema import request_body


def body() -> dict[str, object]:
    return {
        "schema_version": 2,
        "service_principal_id": str(uuid4()),
        "spec": {
            "timing": {"kind": "interval", "every_seconds": 300},
            "time_zone": "Asia/Shanghai",
        },
        "task": request_body(),
    }


@pytest.mark.parametrize(
    "change",
    [
        {"passed": True},
        {"tenant_id": str(uuid4())},
        {"native_verified": True},
        {"employee_release_id": str(uuid4())},
        {"execution_principal_id": str(uuid4())},
        {"schema_version": 1},
        {"service_principal_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_schedule_rejects_client_authority_and_ambiguous_service(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreateFormalScheduleRequest.model_validate({**body(), **change})


@pytest.mark.parametrize("version", [True, "1", 0, -1])
def test_revision_requires_a_strict_actual_version(version: object) -> None:
    value = body()
    with pytest.raises(ValidationError):
        ReviseFormalScheduleRequest.model_validate(
            {"expected_version": version, "spec": value["spec"], "task": value["task"]}
        )


def test_projection_preserves_every_original_input_and_cannot_silently_change() -> None:
    request = CreateFormalScheduleRequest.model_validate(body())
    template = FormalScheduleTaskTemplate.from_task(request.task)
    assert parse_schedule_input_template(template.model_dump(mode="json")) == template
    for key, value in {
        "goal": "Changed goal",
        "expected_checksum": "f" * 64,
        "artifact_id": str(uuid4()),
        "require_approval": True,
    }.items():
        with pytest.raises(ValidationError):
            FormalScheduleTaskTemplate.model_validate(
                {**template.model_dump(mode="json"), key: value}
            )
    legacy = ScheduleTaskTemplate.model_validate(
        {
            k: v
            for k, v in template.model_dump(mode="json").items()
            if k not in {"schema_version", "task"}
        }
    )
    assert parse_schedule_input_template(legacy.model_dump()) == legacy
    assert legacy.schema_version == 1


def test_revision_checksum_binds_its_actual_schedule_in_the_existing_key_namespace() -> None:
    create = CreateFormalScheduleRequest.model_validate(body())
    revise = ReviseFormalScheduleRequest(expected_version=1, spec=create.spec, task=create.task)
    a, b = uuid4(), uuid4()
    assert formal_schedule_request_checksum(revise, a) != formal_schedule_request_checksum(
        revise, b
    )
    assert formal_schedule_request_checksum(create, None) != formal_schedule_request_checksum(
        revise, a
    )
    with pytest.raises(ValueError):
        formal_schedule_request_checksum(create, a)
    with pytest.raises(ValueError):
        formal_schedule_request_checksum(revise, None)


def test_occurrence_keys_stay_compatible_but_are_separated_by_tenant_and_schedule() -> None:
    tenant, schedule = uuid4(), uuid4()
    first = occurrence_identity(tenant, schedule, "scheduled:2026-10-21T00:00:00+00:00")
    assert first == occurrence_identity(tenant, schedule, "scheduled:2026-10-21T00:00:00+00:00")
    assert first != occurrence_identity(uuid4(), schedule, "scheduled:2026-10-21T00:00:00+00:00")
    assert first != occurrence_identity(tenant, uuid4(), "scheduled:2026-10-21T00:00:00+00:00")
    assert max(map(len, first)) <= 128


def test_legacy_workflow_input_defaults_to_original_contract() -> None:
    value = {"tenant_id": uuid4(), "schedule_id": uuid4(), "revision": 1}
    assert ScheduleWorkflowInput.model_validate(value).schema_version == 1
    assert ScheduleWorkflowInput.model_validate({**value, "schema_version": 2}).schema_version == 2


@pytest.mark.parametrize(
    "change",
    [
        {"revision": True},
        {"scheduled_at": datetime.now()},
        {"scheduled_at": datetime.now(UTC).replace(microsecond=1)},
        {"occurrence_key": "bad\x00key"},
    ],
)
def test_origin_requires_actual_bounded_event_fields(change: dict[str, object]) -> None:
    value = {
        "tenant_id": uuid4(),
        "schedule_id": uuid4(),
        "revision": 1,
        "scheduled_at": datetime.now(UTC).replace(microsecond=0),
        "occurrence_key": "scheduled:original",
        "trigger_kind": "scheduled",
        "workflow_id": "native-wrapper",
        "run_id": str(uuid4()),
        "native_start_checksum": "a" * 64,
    }
    with pytest.raises(ValidationError):
        FormalScheduleOccurrenceOrigin.model_validate({**value, **change})


def test_offline_binding_extends_one_linear_history_without_new_scheduler_tables() -> None:
    ddl = str(
        CreateTable(
            FormalScheduleRevisionBinding.metadata.tables[
                FormalScheduleRevisionBinding.__tablename__
            ]
        ).compile(dialect=cast(Callable[[], Dialect], PGDialect)())
    )
    for table in (
        "schedule_revisions",
        "employee_release_publications",
        "employee_activation_events",
    ):
        assert f"REFERENCES {table}" in ddl
    script = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    revision = script.get_revision("0050_m3_formal_schedule_pin")
    assert revision is not None and revision.down_revision == "0049_m3_formal_task_binding"
    child = script.get_revision("0051_m3_schedule_occurrence")
    assert child is not None and child.down_revision == revision.revision
    assert len(script.get_heads()) == 1
    lineage = tuple(script.walk_revisions())
    assert all(r.down_revision is None or isinstance(r.down_revision, str) for r in lineage)
    assert child.revision in {r.revision for r in lineage}
    source = Path("migrations/versions/0050_m3_formal_schedule_pin.py").read_text()
    assert "DEFERRABLE INITIALLY DEFERRED" in source
    assert "gridcrew_reject_immutable_row" in source
    assert "native acknowledgement" in source
    assert "formal Schedule history prevents destructive downgrade" in source
    assert source.count("CREATE TABLE ") == 1

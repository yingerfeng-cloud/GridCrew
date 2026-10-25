"""Real field/source checks with explicit Registry/IAM/Artifact doubles; no execution."""

import asyncio
from dataclasses import replace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.task_input_values import TaskInputValidationUnavailable
from gridcrew_domain import ActorType

from tests.fixtures.m3_task_input_values import InputValueFixture


@pytest.mark.parametrize("scan_status", ["clean", "not_scanned"])
@pytest.mark.parametrize("cognition", [False, True])
async def test_exact_requested_fields_and_sources_are_read_and_rechecked_without_execution(
    scan_status: str, cognition: bool
) -> None:
    f = await InputValueFixture().initialize("artifact", "expected_size_bytes")
    f.d.scan_status = scan_status
    values = f.values(artifact=f.artifact.model_dump(mode="json"), expected_size_bytes=7)
    initial_registry_reads = f.d.registry.get_version.await_count
    if cognition:
        result = await f.validator.validate_for_cognition(
            replace(f.subject, actor_type=ActorType.SERVICE), f.target, f.schema, values
        )
    else:
        result = await f.validator.validate(f.subject, f.target, f.schema, values)
    assert result.values == values and result.artifacts == (f.artifact,)
    assert "synthetic-private" not in f.schema.model_dump_json()
    f.d.artifacts.download.assert_awaited_once()
    assert f.d.registry.get_version.await_count - initial_registry_reads == 4
    assert f.d.scan_status == scan_status


@pytest.mark.parametrize("scan_status", ["blocked", "failed", "pending", "unknown"])
@pytest.mark.parametrize("cognition", [False, True])
async def test_input_source_scan_rejection_precedes_download_for_human_and_cognition(
    scan_status: str, cognition: bool
) -> None:
    f = await InputValueFixture().initialize("artifact")
    f.d.scan_status = scan_status
    values = f.values(artifact=f.artifact.model_dump(mode="json"))
    before = f.d.artifacts.download.await_count
    with pytest.raises(InvalidMutation, match="version is unavailable or not readable"):
        if cognition:
            await f.validator.validate_for_cognition(
                replace(f.subject, actor_type=ActorType.SERVICE), f.target, f.schema, values
            )
        else:
            await f.validator.validate(f.subject, f.target, f.schema, values)
    assert f.d.artifacts.download.await_count == before
    assert f.d.scan_status == scan_status


@pytest.mark.parametrize("initial_scan", ["clean", "not_scanned"])
@pytest.mark.parametrize("final_scan", ["blocked", "failed", "unknown"])
async def test_input_source_scan_is_rechecked_after_download(
    initial_scan: str, final_scan: str
) -> None:
    f = await InputValueFixture().initialize("artifact")
    f.d.scan_status = initial_scan

    async def change_scan_during_download(*args: Any) -> object:
        result = await f.d.download(*args)
        f.d.scan_status = final_scan
        return result

    f.d.artifacts.download.side_effect = change_scan_during_download
    with pytest.raises(InvalidMutation, match="version is unavailable or not readable"):
        await f.validator.validate(
            f.subject, f.target, f.schema, f.values(artifact=f.artifact.model_dump(mode="json"))
        )


@pytest.mark.parametrize("value", [True, "7", 0, 65537, None, 7.0, {}, []])
async def test_missing_numeric_field_keeps_actual_handler_strictness(value: object) -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    with pytest.raises(InvalidMutation, match="typed field"):
        await f.validator.validate(
            f.subject, f.target, f.schema, f.values(expected_size_bytes=value)
        )


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "extra",
        "step",
        "task",
        "tenant",
        "workspace",
        "release",
        "baseline",
        "schema",
        "parameter_schema",
        "parameter",
        "actor",
        "actor_tenant",
    ],
)
async def test_descriptor_and_values_cannot_drift_to_another_task_or_field(change: str) -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    schema, values, subject = f.schema, f.values(expected_size_bytes=7), f.subject
    if change == "missing":
        values = f.values(expected_media_type="text/plain")
    elif change == "extra":
        values = f.values(expected_size_bytes=7, expected_media_type="text/plain")
    elif change == "step":
        values = values.model_copy(
            update={"fields": (values.fields[0].model_copy(update={"step_key": "other"}),)}
        )
    elif change in {"task", "release", "baseline"}:
        updates: dict[str, dict[str, Any]] = {
            "task": {"task_id": uuid4()},
            "release": {"release": schema.release.model_copy(update={"object_id": uuid4()})},
            "baseline": {"baseline_input_digest": "f" * 64},
        }
        schema = schema.model_copy(update=updates[change])
    elif change in {"tenant", "workspace"}:
        schema = schema.model_copy(
            update={
                "scope": schema.scope.model_copy(
                    update={"tenant_id" if change == "tenant" else "workspace_id": uuid4()}
                )
            }
        )
    elif change in {"schema", "parameter_schema", "parameter"}:
        field, value = {
            "schema": ("input_schema_checksum", "f" * 64),
            "parameter_schema": ("parameter_schema_checksum", "f" * 64),
            "parameter": ("parameter", "secret"),
        }[change]
        schema = schema.model_copy(
            update={"requirements": (schema.requirements[0].model_copy(update={field: value}),)}
        )
    elif change == "actor":
        subject = replace(subject, actor_type=ActorType.SERVICE)
    else:
        subject = replace(subject, tenant_id=uuid4())
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.validator.validate(subject, f.target, schema, values)


@pytest.mark.parametrize(
    "change",
    [
        "disabled",
        "binding",
        "checksum",
        "version",
        "scope",
        "scan",
        "bytes",
        "source_permission",
        "late_registry_revoke",
        "late_artifact_revoke",
    ],
)
async def test_current_typed_contract_and_source_permissions_remain_required(change: str) -> None:
    f = await InputValueFixture().initialize("artifact")
    values = f.values(artifact=f.artifact.model_dump(mode="json"))
    if change == "disabled":
        f.d.status = "disabled"
    elif change == "binding":
        f.validator._contracts = {}
    elif change in {"checksum", "version"}:
        field, value = ("checksum", "f" * 64) if change == "checksum" else ("artifact_version", 2)
        values = f.values(
            artifact=f.artifact.model_copy(update={field: value}).model_dump(mode="json")
        )
    elif change == "scope":
        original = f.d.get_artifact

        async def other(*a: Any) -> Any:
            artifact = cast(Any, await original(*a))
            artifact.workspace_id = uuid4()
            return artifact

        f.d.artifacts.get_artifact.side_effect = other
    elif change == "scan":
        f.d.scan_status = "pending"
    elif change == "bytes":
        f.d.m.sources = (f.d.m.sources[0], replace(f.d.m.sources[1], content=b"changed"))
    elif change == "source_permission":
        f.d.artifacts.download.side_effect = AuthorizationDenied("synthetic denial")
    else:

        async def revoke(*a: Any) -> object:
            data = await f.d.download(*a)
            if change == "late_registry_revoke":
                f.d.registry.get_version.side_effect = AuthorizationDenied("synthetic late revoke")
            else:
                f.d.artifacts.get_artifact.side_effect = AuthorizationDenied(
                    "synthetic late revoke"
                )
            return data

        f.d.artifacts.download.side_effect = revoke
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.validator.validate(f.subject, f.target, f.schema, values)


async def test_timeout_is_bounded_but_cancellation_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    value = f.values(expected_size_bytes=7)
    validation = AsyncMock(side_effect=TimeoutError("synthetic-private"))
    monkeypatch.setattr(f.validator, "_validate", validation)
    with pytest.raises(TaskInputValidationUnavailable) as caught:
        await f.validator.validate(f.subject, f.target, f.schema, value)
    assert "synthetic-private" not in str(caught.value)
    validation.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await f.validator.validate(f.subject, f.target, f.schema, value)


async def test_large_artifact_is_refused_before_downloading_bytes() -> None:
    f = await InputValueFixture().initialize("artifact")
    f.d.m.sources = (f.d.m.sources[0], replace(f.d.m.sources[1], size_bytes=65537))
    before = f.d.artifacts.download.await_count
    with pytest.raises(InvalidMutation, match="version is unavailable"):
        await f.validator.validate(
            f.subject, f.target, f.schema, f.values(artifact=f.artifact.model_dump(mode="json"))
        )
    assert f.d.artifacts.download.await_count == before

"""Actual ASGI/service/command and protected recovery facts; identity/SQL are ports."""

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.app import _platform_subject
from gridcrew_application.policy import Action

from apps.api.tests.test_app import FakeRuntime, settings
from tests.fixtures.m3_publication_recovery import recovery_fixture


async def test_human_reads_current_frame_and_persists_explicit_disposition_without_applying_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    runtime = FakeRuntime()
    runtime.task_commands = r.commands
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: r.operator
    path = f"/api/v1/tasks/{r.f.base.task.id}"
    with TestClient(app) as client:
        frame = client.get(path + "/publication-recovery")
        assert frame.status_code == 200
        assert frame.headers["cache-control"] == "no-store"
        assert all(
            word not in frame.text
            for word in ("credential_ref", "raw_base64", "base_url", "messages_b64")
        )
        value = frame.json()
        command = client.post(
            path + "/recovery-commands",
            json={
                "command_id": str(uuid4()),
                "action": "resume_compensation",
                "expected_projection_version": r.projection_version,
                "reason": "Retain the recorded external effect",
                "publication_resolution": {
                    "registration_id": value["registration_id"],
                    "frame_checksum": value["frame_checksum"],
                    "disposition": "retain_recorded_effect",
                },
            },
        )
        assert command.status_code == 202 and command.json()["phase"] == "persisted"
    assert not any(
        row.operation_type == "task_publication_resolution"
        for row in r.f.base.subject_operations.values()
    )
    assert transport.phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize(
    "change", ["permission", "stale_frame", "false_reversal", "endpoint", "unbounded_fields"]
)
async def test_recovery_http_rejects_unprivileged_stale_or_client_asserted_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    r, transport = await recovery_fixture(monkeypatch, tmp_path)
    runtime = FakeRuntime()
    runtime.task_commands = r.commands
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: r.operator
    path = f"/api/v1/tasks/{r.f.base.task.id}"
    view = await r.commands.get_publication_recovery(r.operator, r.f.base.task.id)
    selection: dict[str, object] = {
        "registration_id": str(view.registration_id),
        "frame_checksum": view.frame_checksum,
        "disposition": "retain_recorded_effect",
    }
    expected = 422
    if change == "permission":
        r.f.p.iam.denied.add(Action.TASK_RESOLVE_PUBLICATION.value)
        expected = 403
    elif change == "stale_frame":
        selection["frame_checksum"] = "0" * 64
        expected = 409
    elif change == "false_reversal":
        selection["disposition"] = "rolled_back"
    elif change == "endpoint":
        selection["target_url"] = "http://127.0.0.1/private"
    else:
        selection["override_budget"] = True
    before = len(r.f.base.commands)
    with TestClient(app) as client:
        result = client.post(
            path + "/recovery-commands",
            json={
                "command_id": str(uuid4()),
                "action": "resume_compensation",
                "expected_projection_version": r.projection_version,
                "reason": "Synthetic rejected resolution",
                "publication_resolution": selection,
            },
        )
        assert result.status_code == expected
    assert len(r.f.base.commands) == before
    assert transport.phases == ["preview", "lookup", "write"]

"""Real ASGI configuration paths with declared software SQL/IAM/native-source ports."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import (
    _platform_subject,
    _register_exception_handlers,
    _register_middleware,
    _register_routes,
)
from gridcrew_contracts.formal_schedules import ReviseFormalScheduleRequest
from gridcrew_observability import create_noop_observability

from tests.test_m3_formal_schedule_controls import ControlFixture


async def test_api_returns_accepted_original_control_and_location_then_reads_real_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    body = await f.schedule_request()
    app = FastAPI()
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    app.state.runtime = SimpleNamespace(
        schedules=f.management, observability=create_noop_observability()
    )
    _register_middleware(app)
    _register_exception_handlers(app)
    _register_routes(app)
    app.dependency_overrides[_platform_subject] = lambda: f.subject
    monkeypatch.setattr("gridcrew_api.app.formal_schedule_service", lambda request: f.schedules)
    monkeypatch.setattr("gridcrew_api.app.formal_task_service", lambda request: f.formal)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://software"
    ) as client:
        headers = {"Idempotency-Key": "formal-api-schedule"}
        posted = await client.post(
            "/api/v1/schedules", json=body.model_dump(mode="json"), headers=headers
        )
        assert posted.status_code == 201, posted.text
        result = posted.json()
        assert result["operation"] == "create" and result["status"] == "pending"
        assert posted.headers["location"] == "/api/v1/schedules/" + result["schedule_id"]
        assert (
            await client.post(
                "/api/v1/schedules", json=body.model_dump(mode="json"), headers=headers
            )
        ).json() == result
        read = await client.get(posted.headers["location"])
        assert read.status_code == 200 and read.json()["status"] == "paused"
        assert read.json()["current_revision"]["task_template"]["task"] == body.task.model_dump(
            mode="json"
        )
        f.denied_by_actor[f.subject.principal_id] = {"task:create"}
        targets = await client.get(f"/api/v1/workspaces/{f.spaces[0]}/formal-schedule-targets")
        assert targets.status_code == 200 and targets.json()["items"]
        task_targets = await client.get(f"/api/v1/workspaces/{f.spaces[0]}/formal-task-targets")
        assert task_targets.status_code == 200 and not task_targets.json()["items"]
        assert (await f.creates.run_once("api-control-port")).acknowledged == 1
        template = read.json()["current_revision"]["task_template"]
        template.pop("task")
        template["schema_version"] = 1
        revision_url = posted.headers["location"] + "/revisions"
        downgrade = await client.post(
            revision_url,
            json={
                "expected_version": 1,
                "spec": body.spec.model_dump(mode="json"),
                "task_template": template,
                "reason": "合成旧输入格式反例",
            },
            headers={"Idempotency-Key": "formal-api-downgrade"},
        )
        assert downgrade.status_code == 422, downgrade.text
        await f.governance.change(
            f.subject,
            f.employee,
            "rollout",
            await f.activation_request(spaces=(f.spaces[0],), left=False),
            expected_version=2,
            key="api-schedule-gray",
        )
        revised = ReviseFormalScheduleRequest(
            expected_version=1,
            spec=body.spec,
            task=await f.formal_request(key=body.task.business_key),
        )
        changed = await client.post(
            revision_url,
            json=revised.model_dump(mode="json"),
            headers={"Idempotency-Key": "formal-api-revision"},
        )
        assert changed.status_code == 202 and changed.json()["status"] == "pending", changed.text
        pending = await client.get(posted.headers["location"])
        assert pending.json()["current_revision"]["task_template"]["task"] == body.task.model_dump(
            mode="json"
        )
        assert (await f.states.run_once("api-control-port")).acknowledged == 1
        current = await client.get(posted.headers["location"])
        assert current.json()["current_revision"]["task_template"][
            "task"
        ] == revised.task.model_dump(mode="json")
        replay = await client.post(
            "/api/v1/schedules", json=body.model_dump(mode="json"), headers=headers
        )
        assert replay.status_code == 201 and replay.json()["command_id"] == result["command_id"]

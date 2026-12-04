"""Actual SQL/Task service with explicit synthetic native, IAM, clock and byte ports."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from gridcrew_application.formal_schedule_occurrences import FormalScheduleOccurrenceService
from gridcrew_contracts import StartScheduleOccurrenceInput
from gridcrew_contracts.formal_schedules import NativeScheduleStart
from gridcrew_persistence.formal_schedule_occurrences import SqlFormalScheduleOccurrences

from tests.test_m3_formal_schedule_controls import ControlFixture


class NativeStartPort:
    """Software source vector, not a native Schedule RPC or acceptance receipt."""

    def __init__(self, start: NativeScheduleStart, temporal_id: str) -> None:
        self.start, self.temporal_id = start, temporal_id
        self.calls = 0
        self.fail_at: int | None = None

    async def verify(
        self, request: StartScheduleOccurrenceInput, temporal_schedule_id: str, activity_id: str
    ) -> NativeScheduleStart:
        self.calls += 1
        assert temporal_schedule_id == self.temporal_id
        assert activity_id == "start-formal-occurrence"
        assert (
            request.tenant_id,
            request.schedule_id,
            request.revision,
            request.workflow_id,
            request.run_id,
        ) == (
            self.start.tenant_id,
            self.start.schedule_id,
            self.start.revision,
            self.start.workflow_id,
            self.start.run_id,
        )
        if self.calls == self.fail_at:
            raise ValueError("Explicit native-source observation rejection")
        return self.start


class FormalScheduleRuntimeFixture(ControlFixture):
    def __init__(self, monkeypatch: Any) -> None:
        super().__init__(monkeypatch)
        self.occurrences = SqlFormalScheduleOccurrences(self.sessions, self.iam.authorization)

    async def prepare_occurrence(self) -> None:
        await self.activate()
        self.configuration = await self.schedules.create(
            self.subject, await self.schedule_request(), "runtime-software-schedule"
        )
        schedule_id = self.configuration.document.schedule_id
        assert (await self.creates.run_once("runtime-software-create")).acknowledged == 1
        await self.management.request_state_control(
            self.subject,
            schedule_id,
            operation="enable",
            expected_version=1,
            reason="合成自动发生前置启用",
            idempotency_key="runtime-software-enable",
        )
        assert (await self.states.run_once("runtime-software-enable")).acknowledged == 1
        temporal_id = await self.occurrences.temporal_identity(self.subject.tenant_id, schedule_id)
        self.native = NativeStartPort(
            NativeScheduleStart(
                tenant_id=self.subject.tenant_id,
                schedule_id=schedule_id,
                revision=1,
                scheduled_at=datetime(2026, 10, 21, 0, 0, tzinfo=UTC),
                workflow_id="software-schedule-wrapper-" + schedule_id.hex,
                run_id=str(uuid4()),
                native_start_checksum="a" * 64,
            ),
            temporal_id,
        )
        self.runtime = FormalScheduleOccurrenceService(self.formal, self.occurrences, self.native)

    def occurrence_request(self) -> StartScheduleOccurrenceInput:
        n = self.native.start
        return StartScheduleOccurrenceInput(
            schema_version=2,
            tenant_id=n.tenant_id,
            schedule_id=n.schedule_id,
            revision=n.revision,
            workflow_id=n.workflow_id,
            run_id=n.run_id,
        )

    def advance(self) -> None:
        self.native.start = self.native.start.model_copy(
            update={
                "scheduled_at": self.native.start.scheduled_at + timedelta(minutes=5),
                "workflow_id": "software-schedule-wrapper-" + uuid4().hex,
                "run_id": str(uuid4()),
                "native_start_checksum": uuid4().hex + uuid4().hex,
            }
        )

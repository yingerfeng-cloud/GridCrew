"""Idempotent Temporal creation of a paused, fixed-revision Schedule."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from google.protobuf.timestamp_pb2 import Timestamp
from gridcrew_contracts import ScheduleSpecInput, ScheduleWorkflowInput
from gridcrew_temporal_workflows import SCHEDULE_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from temporalio.api.common.v1 import Payload
from temporalio.api.schedule.v1 import SchedulePatch
from temporalio.api.workflowservice.v1 import (
    ListScheduleMatchingTimesRequest,
    PatchScheduleRequest,
    UpdateScheduleRequest,
)
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleDescription,
    ScheduleState,
)
from temporalio.service import RPCError, RPCStatusCode

from gridcrew_dispatcher.schedule_receipts import (
    backfill_patch,
    observe_patch,
    patch_identity,
    trigger_patch,
)
from gridcrew_dispatcher.schedule_spec import temporal_schedule_policy, temporal_schedule_spec


class BackfillLimitExceeded(ValueError):
    """The server-confirmed occurrence count exceeds the immutable plan limit."""


class TemporalScheduleClient:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def create_paused(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        revision: int,
        spec: ScheduleSpecInput,
        payload_hash: str,
        workflow_input_version: Literal[1, 2] = 1,
    ) -> None:
        """Create once; an uncertain retry must verify the existing object."""
        action_input = ScheduleWorkflowInput(
            schema_version=workflow_input_version,
            tenant_id=UUID(tenant_id),
            schedule_id=UUID(schedule_id),
            revision=revision,
        )
        schedule = Schedule(
            action=ScheduleActionStartWorkflow(
                SCHEDULE_WORKFLOW_NAME,
                action_input.model_dump(mode="json"),
                id=f"{temporal_schedule_id}-occurrence",
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            ),
            spec=temporal_schedule_spec(spec),
            policy=temporal_schedule_policy(spec),
            state=ScheduleState(paused=True, note="GridCrew: enable explicitly after creation"),
        )
        try:
            await asyncio.wait_for(
                self._client.create_schedule(
                    temporal_schedule_id,
                    schedule,
                    memo={
                        "gridcrew_tenant_id": tenant_id,
                        "gridcrew_schedule_id": schedule_id,
                        "gridcrew_revision": revision,
                        "gridcrew_payload_hash": payload_hash,
                    },
                ),
                timeout=10,
            )
        except ScheduleAlreadyRunningError:
            pass
        description = await asyncio.wait_for(
            self._client.get_schedule_handle(temporal_schedule_id).describe(), timeout=10
        )
        memo = await description.memo()
        if (
            description.id != temporal_schedule_id
            or memo.get("gridcrew_tenant_id") != tenant_id
            or memo.get("gridcrew_schedule_id") != schedule_id
            or memo.get("gridcrew_revision") != revision
            or memo.get("gridcrew_payload_hash") != payload_hash
        ):
            raise ValueError("Temporal Schedule identity does not match the persisted command")
        existing_action = description.schedule.action
        if (
            not isinstance(existing_action, ScheduleActionStartWorkflow)
            or existing_action.workflow != SCHEDULE_WORKFLOW_NAME
            or existing_action.id != f"{temporal_schedule_id}-occurrence"
            or existing_action.task_queue != TASK_WORKFLOW_TASK_QUEUE
        ):
            raise ValueError("Temporal Schedule action does not match the persisted command")
        _, confirmed_input = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=payload_hash,
            workflow_input_version=workflow_input_version,
        )
        if (
            confirmed_input.revision != revision
            or not description.schedule.state.paused
            or description.schedule.spec._to_proto() != temporal_schedule_spec(spec)._to_proto()
            or description.schedule.policy != temporal_schedule_policy(spec)
        ):
            raise ValueError(
                "Temporal Schedule creation configuration differs from its original request"
            )

    async def apply_state(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        revision: int,
        create_payload_hash: str,
        operation: str,
        request_id: str,
        workflow_input_version: Literal[1, 2] = 1,
        native_receipt_version: Literal[1] | None = None,
        stop_fence: bool = False,
    ) -> None:
        """Patch with one stable request ID and verify Temporal's actual state."""
        handle = self._client.get_schedule_handle(temporal_schedule_id)
        try:
            description = await asyncio.wait_for(handle.describe(), timeout=10)
        except RPCError as error:
            if operation == "delete" and error.status is RPCStatusCode.NOT_FOUND:
                return
            raise
        _, workflow_input = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            workflow_input_version=workflow_input_version,
        )
        if stop_fence and (workflow_input_version != 2 or operation not in {"pause", "delete"}):
            raise ValueError("Only a formal negative control may stop any owned revision")
        if workflow_input.revision != revision and not stop_fence:
            raise ValueError("Temporal Schedule action input has drifted")
        if operation == "delete":
            try:
                await asyncio.wait_for(handle.delete(), timeout=10)
            except RPCError as error:
                if error.status is not RPCStatusCode.NOT_FOUND:
                    raise
            try:
                await asyncio.wait_for(handle.describe(), timeout=10)
            except RPCError as error:
                if error.status is RPCStatusCode.NOT_FOUND:
                    return
                raise
            raise ValueError("Temporal Schedule still exists after delete")
        if operation not in {"enable", "pause", "resume"}:
            raise ValueError("unsupported Schedule state command")
        target_paused = operation == "pause"
        if description.schedule.state.paused != target_paused or native_receipt_version is not None:
            note = f"GridCrew {operation} command {request_id}"
            patch = SchedulePatch(pause=note) if target_paused else SchedulePatch(unpause=note)
            request = PatchScheduleRequest(
                namespace=self._client.namespace,
                schedule_id=temporal_schedule_id,
                patch=patch,
                identity=self._patch_identity(
                    request_id, workflow_input_version, native_receipt_version
                ),
                request_id=request_id,
            )
            await asyncio.wait_for(
                self._client.workflow_service.patch_schedule(request, retry=True), timeout=10
            )
        confirmed = await asyncio.wait_for(handle.describe(), timeout=10)
        if confirmed.schedule.state.paused != target_paused:
            raise ValueError("Temporal Schedule pause state did not match the command")

    async def apply_revision(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        current_revision: int,
        next_revision: int,
        create_payload_hash: str,
        spec: ScheduleSpecInput,
        source_status: str,
        request_id: str,
        workflow_input_version: Literal[1, 2] = 1,
    ) -> None:
        """CAS-replace future action and timing, retaining already started runs."""
        handle = self._client.get_schedule_handle(temporal_schedule_id)
        description = await asyncio.wait_for(handle.describe(), timeout=10)
        _, workflow_input = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            workflow_input_version=workflow_input_version,
        )
        expected_paused = source_status == "paused"
        if (
            source_status not in {"paused", "enabled"}
            or description.schedule.state.paused != expected_paused
        ):
            raise ValueError("Temporal Schedule state drifted before revision")
        if workflow_input.revision == current_revision:
            action_input = ScheduleWorkflowInput(
                schema_version=workflow_input_version,
                tenant_id=UUID(tenant_id),
                schedule_id=UUID(schedule_id),
                revision=next_revision,
            )
            updated_schedule = Schedule(
                action=ScheduleActionStartWorkflow(
                    SCHEDULE_WORKFLOW_NAME,
                    action_input.model_dump(mode="json"),
                    id=f"{temporal_schedule_id}-occurrence",
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                ),
                spec=temporal_schedule_spec(spec),
                policy=temporal_schedule_policy(spec),
                state=description.schedule.state,
            )
            request = UpdateScheduleRequest(
                namespace=self._client.namespace,
                schedule_id=temporal_schedule_id,
                schedule=await updated_schedule._to_proto(self._client),
                conflict_token=description.raw_description.conflict_token,
                identity=self._client.identity,
                request_id=request_id,
            )
            await asyncio.wait_for(
                self._client.workflow_service.update_schedule(request, retry=True), timeout=10
            )
        elif workflow_input.revision != next_revision:
            raise ValueError("Temporal Schedule revision has drifted")
        confirmed = await asyncio.wait_for(handle.describe(), timeout=10)
        _, confirmed_input = await self._verify_owned(
            confirmed,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            workflow_input_version=workflow_input_version,
        )
        mismatches = [
            name
            for name, matched in (
                ("action_revision", confirmed_input.revision == next_revision),
                ("pause_state", confirmed.schedule.state.paused == expected_paused),
                (
                    "spec",
                    confirmed.schedule.spec._to_proto() == temporal_schedule_spec(spec)._to_proto(),
                ),
                ("policy", confirmed.schedule.policy == temporal_schedule_policy(spec)),
            )
            if not matched
        ]
        if mismatches:
            raise ValueError(f"Temporal Schedule revision was not confirmed: {mismatches}")

    async def trigger(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        revision: int,
        create_payload_hash: str,
        source_status: str,
        spec: ScheduleSpecInput,
        nominal_at: datetime,
        request_id: str,
        workflow_input_version: Literal[1, 2] = 1,
        native_receipt_version: Literal[1] | None = None,
    ) -> None:
        """Send one explicitly identified manual action through Temporal Schedule."""
        if nominal_at.tzinfo is None or nominal_at.microsecond != 0:
            raise ValueError("manual Schedule occurrence must have a unique whole-second identity")
        handle = self._client.get_schedule_handle(temporal_schedule_id)
        description = await asyncio.wait_for(handle.describe(), timeout=10)
        _, workflow_input = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            workflow_input_version=workflow_input_version,
        )
        if (
            source_status not in {"paused", "enabled"}
            or description.schedule.state.paused != (source_status == "paused")
            or workflow_input.revision != revision
            or description.schedule.spec._to_proto() != temporal_schedule_spec(spec)._to_proto()
            or description.schedule.policy != temporal_schedule_policy(spec)
        ):
            raise ValueError("Temporal Schedule state or revision drifted before trigger")
        request = PatchScheduleRequest(
            namespace=self._client.namespace,
            schedule_id=temporal_schedule_id,
            patch=trigger_patch(nominal_at),
            identity=self._patch_identity(
                request_id, workflow_input_version, native_receipt_version
            ),
            request_id=request_id,
        )
        await asyncio.wait_for(
            self._client.workflow_service.patch_schedule(request, retry=True), timeout=10
        )

    async def backfill(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        revision: int,
        create_payload_hash: str,
        source_status: str,
        spec: ScheduleSpecInput,
        start_at: datetime,
        end_at: datetime,
        max_occurrences: int,
        request_id: str,
        workflow_input_version: Literal[1, 2] = 1,
        native_receipt_version: Literal[1] | None = None,
    ) -> None:
        if (
            start_at.tzinfo is None
            or end_at.tzinfo is None
            or end_at <= start_at
            or not 1 <= max_occurrences <= 100
        ):
            raise ValueError("backfill window or limit is invalid")
        handle = self._client.get_schedule_handle(temporal_schedule_id)
        description = await asyncio.wait_for(handle.describe(), timeout=10)
        _, workflow_input = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            workflow_input_version=workflow_input_version,
        )
        if (
            source_status not in {"paused", "enabled"}
            or description.schedule.state.paused != (source_status == "paused")
            or workflow_input.revision != revision
            or description.schedule.spec._to_proto() != temporal_schedule_spec(spec)._to_proto()
            or description.schedule.policy != temporal_schedule_policy(spec)
            or max_occurrences != spec.max_backfill_occurrences
        ):
            raise ValueError("Temporal Schedule state or revision drifted before backfill")
        start = Timestamp()
        start.FromDatetime(start_at.astimezone(UTC))
        end = Timestamp()
        end.FromDatetime(end_at.astimezone(UTC))
        matching = await asyncio.wait_for(
            self._client.workflow_service.list_schedule_matching_times(
                ListScheduleMatchingTimesRequest(
                    namespace=self._client.namespace,
                    schedule_id=temporal_schedule_id,
                    start_time=start,
                    end_time=end,
                ),
                retry=True,
            ),
            timeout=10,
        )
        count = len(matching.start_time)
        if count < 1 or count > max_occurrences:
            raise BackfillLimitExceeded("backfill occurrence count is outside configured limit")
        request = PatchScheduleRequest(
            namespace=self._client.namespace,
            schedule_id=temporal_schedule_id,
            patch=backfill_patch(spec, start_at, end_at),
            identity=self._patch_identity(
                request_id, workflow_input_version, native_receipt_version
            ),
            request_id=request_id,
        )
        await asyncio.wait_for(
            self._client.workflow_service.patch_schedule(request, retry=True), timeout=10
        )

    async def observe_create(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        revision: int,
        spec: ScheduleSpecInput,
        payload_hash: str,
        workflow_input_version: Literal[1, 2],
    ) -> bool:
        """Confirm an existing effect without sending any native mutation."""
        try:
            description = await asyncio.wait_for(
                self._client.get_schedule_handle(temporal_schedule_id).describe(), timeout=10
            )
        except RPCError as error:
            if error.status is RPCStatusCode.NOT_FOUND:
                return False
            raise
        memo, current = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=payload_hash,
            workflow_input_version=workflow_input_version,
        )
        if (
            memo.get("gridcrew_revision") != revision
            or current.revision != revision
            or not description.schedule.state.paused
            or description.schedule.spec._to_proto() != temporal_schedule_spec(spec)._to_proto()
            or description.schedule.policy != temporal_schedule_policy(spec)
        ):
            raise ValueError("Native Schedule creation result differs from the original command")
        return True

    async def observe_control(
        self,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        revision: int,
        create_payload_hash: str,
        operation: str,
        source_status: str,
        next_revision: int | None,
        spec: ScheduleSpecInput | None,
        workflow_input_version: Literal[1, 2],
        native_receipt_version: Literal[1] | None = None,
        request_id: str | None = None,
        nominal_at: datetime | None = None,
        backfill_start_at: datetime | None = None,
        backfill_end_at: datetime | None = None,
        superseded: bool = False,
        stop_fence: bool = False,
        was_uncertain: bool = True,
    ) -> bool:
        try:
            description = await asyncio.wait_for(
                self._client.get_schedule_handle(temporal_schedule_id).describe(), timeout=10
            )
        except RPCError as error:
            if error.status is RPCStatusCode.NOT_FOUND:
                return operation == "delete"
            raise
        _, current = await self._verify_owned(
            description,
            temporal_schedule_id=temporal_schedule_id,
            tenant_id=tenant_id,
            schedule_id=schedule_id,
            create_payload_hash=create_payload_hash,
            workflow_input_version=workflow_input_version,
        )
        if operation == "revise":
            if current.revision == revision:
                return False
            if (
                current.revision != next_revision
                or spec is None
                or (
                    not superseded
                    and description.schedule.state.paused != (source_status == "paused")
                )
                or description.schedule.spec._to_proto() != temporal_schedule_spec(spec)._to_proto()
                or description.schedule.policy != temporal_schedule_policy(spec)
            ):
                raise ValueError(
                    "Native Schedule revision result differs from the original command"
                )
            return True
        if current.revision != revision and not (stop_fence and operation in {"pause", "delete"}):
            raise ValueError("Native Schedule observation has another original revision")
        if operation in {"enable", "resume"}:
            if not was_uncertain:
                return False
            if native_receipt_version == 1 and request_id is not None:
                return await observe_patch(
                    self._client,
                    temporal_schedule_id=temporal_schedule_id,
                    tenant_id=tenant_id,
                    schedule_id=schedule_id,
                    create_payload_hash=create_payload_hash,
                    request_id=request_id,
                    expected=SchedulePatch(unpause=f"GridCrew {operation} command {request_id}"),
                )
        if operation in {"enable", "resume", "pause"}:
            return description.schedule.state.paused == (operation == "pause")
        if operation in {"trigger", "backfill"} and native_receipt_version is not None:
            if (
                workflow_input_version != 2
                or type(native_receipt_version) is not int
                or native_receipt_version != 1
                or request_id is None
                or spec is None
                or source_status not in {"paused", "enabled"}
                or (
                    not superseded
                    and description.schedule.state.paused != (source_status == "paused")
                )
                or description.schedule.spec._to_proto() != temporal_schedule_spec(spec)._to_proto()
                or description.schedule.policy != temporal_schedule_policy(spec)
            ):
                raise ValueError(
                    "Native Schedule patch observation differs from its original scope"
                )
            if operation == "trigger" and nominal_at is not None:
                expected = trigger_patch(nominal_at)
            elif (
                operation == "backfill"
                and backfill_start_at is not None
                and backfill_end_at is not None
            ):
                expected = backfill_patch(spec, backfill_start_at, backfill_end_at)
            else:
                raise ValueError("Native Schedule original patch is incomplete")
            return await observe_patch(
                self._client,
                temporal_schedule_id=temporal_schedule_id,
                tenant_id=tenant_id,
                schedule_id=schedule_id,
                create_payload_hash=create_payload_hash,
                request_id=request_id,
                expected=expected,
            )
        # Older unstamped requests cannot acquire proof from Describe or new identities.
        return False

    def _patch_identity(
        self,
        request_id: str,
        workflow_input_version: Literal[1, 2],
        native_receipt_version: Literal[1] | None,
    ) -> str:
        if native_receipt_version is None:
            return self._client.identity
        if (
            workflow_input_version != 2
            or type(native_receipt_version) is not int
            or native_receipt_version != 1
        ):
            raise ValueError("Native Schedule receipt profile is unsupported")
        return patch_identity(request_id)

    async def _verify_owned(
        self,
        description: ScheduleDescription,
        *,
        temporal_schedule_id: str,
        tenant_id: str,
        schedule_id: str,
        create_payload_hash: str,
        workflow_input_version: Literal[1, 2] = 1,
    ) -> tuple[dict[str, object], ScheduleWorkflowInput]:
        memo = dict(await description.memo())
        action = description.schedule.action
        if (
            description.id != temporal_schedule_id
            or memo.get("gridcrew_tenant_id") != tenant_id
            or memo.get("gridcrew_schedule_id") != schedule_id
            or memo.get("gridcrew_payload_hash") != create_payload_hash
            or not isinstance(action, ScheduleActionStartWorkflow)
            or action.workflow != SCHEDULE_WORKFLOW_NAME
            or action.id != f"{temporal_schedule_id}-occurrence"
            or action.task_queue != TASK_WORKFLOW_TASK_QUEUE
            or len(action.args) != 1
        ):
            raise ValueError("Temporal Schedule identity has drifted")
        encoded_input = action.args[0]
        if not isinstance(encoded_input, Payload):
            raise ValueError("Temporal Schedule action input is not encoded")
        try:
            decoded_input = (
                await self._client.data_converter.decode([encoded_input], [ScheduleWorkflowInput])
            )[0]
            workflow_input = ScheduleWorkflowInput.model_validate(decoded_input)
        except (IndexError, ValueError, TypeError) as error:
            raise ValueError("Temporal Schedule action input has drifted") from error
        if (
            workflow_input.schema_version != workflow_input_version
            or workflow_input.tenant_id != UUID(tenant_id)
            or workflow_input.schedule_id != UUID(schedule_id)
        ):
            raise ValueError("Temporal Schedule action identity has drifted")
        return memo, workflow_input

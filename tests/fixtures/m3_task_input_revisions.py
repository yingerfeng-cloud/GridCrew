"""Actual input opening/submission/acceptance/reader with explicit SQL/IAM/export doubles."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import AuthorizationService, AuthorizationSubject, InvalidMutation
from gridcrew_contracts import InputCommandMessage
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_domain import ActorType
from gridcrew_persistence.models import InputRevision
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_task_input_opening import InputOpeningFixture


class InputRevisionFixture(InputOpeningFixture):
    async def initialize(self, *parameters: str) -> "InputRevisionFixture":
        await super().initialize(*(parameters or ("artifact", "expected_size_bytes")))
        await self.opener.open(self.open_request)
        values: dict[str, object] = {}
        if "artifact" in parameters or not parameters:
            values["artifact"] = self.artifact.model_dump(mode="json")
        if "expected_size_bytes" in parameters or not parameters:
            values["expected_size_bytes"] = self.d.m.sources[1].size_bytes
        if "expected_media_type" in parameters:
            values["expected_media_type"] = self.d.m.sources[1].media_type
        identity = uuid4()
        await self.service.submit_input_revision(
            self.subject,
            task_id=self.task.id,
            round=1,
            command_id=identity,
            agent_values=self.values(**values),
            reason="Synthetic input revision",
        )
        accepted = await self.acceptance.accept(
            InputCommandMessage(
                tenant_id=self.task.tenant_id, task_id=self.task.id, command_id=identity, round=1
            ),
            workflow_id=self.binding.workflow_id,
            run_id=self.binding.run_id,
        )
        assert accepted.phase == "completed" and accepted.input_revision is not None
        self.revision: InputRevision = self.rows[InputRevision][0]
        original = self.decision.inputs
        self.inputs = ModelCallInputs.model_validate(
            {
                **original.model_dump(),
                "context": {
                    **original.context.model_dump(),
                    "input_revision": 2,
                    "input_digest": self.revision.input_digest,
                    "logical_step": "input-plan-2",
                    "purpose": "evaluation",
                },
                "deadline": datetime.now(UTC) + timedelta(seconds=60),
            }
        )
        self.execution_subject = replace(
            self.subject,
            principal_id=original.context.actor_principal_id,
            actor_type=ActorType.SERVICE,
        )
        self.exports: list[UUID] = []
        self.export_hook: Callable[[], None] | None = None
        self.reader = SqlTaskInputRevisionReader(
            cast(AuthorizationService, self), self.validator, self
        )
        return self

    async def verify_revision_export(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallInputs | ModelCallRequest,
        revision_id: UUID,
    ) -> None:
        assert session is cast(AsyncSession, self)
        assert subject == self.execution_subject and request == self.inputs
        self.exports.append(revision_id)
        if self.denied_action == "model_input:export":
            raise InvalidMutation("Synthetic export policy refusal")
        if self.export_hook is not None:
            self.export_hook()

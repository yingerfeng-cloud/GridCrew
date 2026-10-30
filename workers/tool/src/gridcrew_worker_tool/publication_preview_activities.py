"""Bounded Tool-queue preview; HTTP stays behind the Gateway and never grants a write."""

import asyncio
from contextlib import suppress

from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.document_publications import PublicationPermit
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence
from gridcrew_persistence.task_publication_previews import (
    BoundPublicationPreviewAuthority,
    SqlTaskPublicationPreviews,
)
from gridcrew_temporal_workflows.constants import TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import PUBLICATION_PREVIEW
from gridcrew_tool_gateway.document_connector import (
    ConnectorCredentialResolver,
    ConnectorReadPermit,
)
from gridcrew_tool_gateway.document_publications import DocumentPublicationGateway
from sqlalchemy.exc import SQLAlchemyError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from gridcrew_worker_tool.capability_activities import _rejection_source


class PublicationPreviewRegistrationRejected(InvalidMutation):
    """The current Activity did not enter Gateway dispatch after a SQL rejection."""

    def __init__(self, error: SQLAlchemyError) -> None:
        super().__init__("Preview registration was rejected before Gateway dispatch")
        # Driver messages, SQL, parameters and exception representations are
        # private. Only a known SQLSTATE and the existing owned-code site enter
        # the durable failure; this says nothing about a previous Activity send.
        state = getattr(getattr(error, "orig", None), "sqlstate", None)
        self.details: dict[str, object] = {
            "profile": "gridcrew.publication.preview-rejection.v1",
            "phase": "registration",
            "gateway_dispatch_entered": False,
            "sqlstate": state
            if state in {"23514", "23503", "23505", "23502", "40001", "40P01", "08006"}
            else None,
            "source": _rejection_source(error),
        }


class PublicationPreviewCredentials:
    def __init__(self, resolver: ConnectorCredentialResolver | None) -> None:
        self.resolver = resolver

    async def resolve(self, permit: PublicationPermit) -> str | None:
        if self.resolver is None:
            return None
        return await self.resolver.resolve(
            ConnectorReadPermit(
                permit.context,
                permit.connector,
                permit.environment,
                permit.target,
                permit.intent_checksum,
            )
        )


class TaskPublicationPreviewExecutor:
    def __init__(
        self,
        store: SqlTaskPublicationPreviews,
        evidence: SqlPublicationPreviewEvidence,
        credentials: PublicationPreviewCredentials,
    ) -> None:
        self.store, self.evidence, self.credentials = store, evidence, credentials

    async def execute(
        self, request: TaskPublicationPreviewRequest
    ) -> TaskAgentApprovalPreviewReference:
        request = TaskPublicationPreviewRequest.model_validate(request.model_dump())
        try:
            checked = await self.store.prepare(request)
        except SQLAlchemyError as error:
            raise PublicationPreviewRegistrationRejected(error) from None
        await self.evidence.preflight(request)
        async with self.store.sessions() as session:
            operation, _ = await self.store._rows(session, request)
            captured = (
                (operation.external_receipt or {}).get("capture") if operation is not None else None
            )
        if captured is None:
            gateway = DocumentPublicationGateway(
                BoundPublicationPreviewAuthority(self.store, request, self.evidence.preflight),
                self.store.checks.artifacts,
                self.credentials,
            )
            physical = await gateway.preview(checked.subject, checked.intent)
            await self.evidence.capture(request, physical)
        # Reading protected facts rechecks the original bytes; no captured caller
        # object or prior success flag can stand in for the independent M1 evidence.
        reference = await self.evidence.require(
            request.opening,
            request.requirement.step_key,
            request.requirement.capability,
            checked.intent.parameters,
            checked.subject,
        )
        await self.store.require(request, checked.subject, checked.intent, "preview")
        return reference


class TaskPublicationPreviewActivities:
    def __init__(self, executor: TaskPublicationPreviewExecutor) -> None:
        self.executor = executor

    @activity.defn(name=PUBLICATION_PREVIEW)
    async def preview(
        self, request: TaskPublicationPreviewRequest
    ) -> TaskAgentApprovalPreviewReference:
        if (
            not activity.in_activity()
            or activity.info().is_local
            or activity.info().task_queue != TASK_TOOL_TASK_QUEUE
            or activity.info().activity_type != PUBLICATION_PREVIEW
        ):
            raise ApplicationError(
                "Preview requires its isolated native Tool Activity",
                type="GridCrewCapabilityContext",
                non_retryable=True,
            )

        async def heartbeat() -> None:
            while True:
                activity.heartbeat({"phase": "publication_preview"})
                await asyncio.sleep(2)

        pulse = asyncio.create_task(heartbeat())
        try:
            return await self.executor.execute(request)
        except asyncio.CancelledError:
            raise
        except AuthorizationDenied:
            raise ApplicationError(
                "Preview is no longer authorized",
                type="GridCrewAuthorizationDenied",
                non_retryable=True,
            ) from None
        except PublicationPreviewRegistrationRejected as error:
            raise ApplicationError(
                "Preview registration was rejected before Gateway dispatch",
                error.details,
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except (InvalidMutation, ValueError, TimeoutError):
            raise ApplicationError(
                "Preview source, native proof or limits were rejected",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except PlatformApplicationError:
            raise ApplicationError(
                "Preview dependency did not complete; inspect durable send facts",
                type="GridCrewCapabilityDependency",
                non_retryable=True,
            ) from None
        except Exception:
            raise ApplicationError(
                "Preview outcome is unavailable; inspect durable send facts",
                type="GridCrewToolOutcomeUnresolved",
                non_retryable=True,
            ) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse

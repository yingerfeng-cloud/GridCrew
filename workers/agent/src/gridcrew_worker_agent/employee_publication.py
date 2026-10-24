"""Remote publication Activity: original command, actual native provenance, current sources."""

from datetime import timedelta
from importlib.resources import files

from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.employee_publication_dispatch import PublicationWorkflowIntents
from gridcrew_application.employee_publications import EmployeePublicationService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings
from gridcrew_contracts.employee_publications import (
    PUBLICATION_COMMIT,
    PUBLICATION_QUEUE,
    PUBLICATION_WORKFLOW,
    EmployeePublicationReceipt,
    PublicationWorkflowReference,
    publication_workflow_id,
)
from gridcrew_persistence.employee_publication_dispatch import SqlPublicationWorkflowIntents
from gridcrew_persistence.employee_publication_factory import (
    PreparedReferencePublicationComposition,
    SqlPublicationComposition,
)
from gridcrew_temporal_workflows.employee_publication_execution import (
    TemporalPublicationWorkflowVerifier,
)
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError, CancelledError

from gridcrew_worker_agent.activity_boundary import (
    activity_heartbeats,
    unconfirmed_activity_failure,
)
from gridcrew_worker_agent.evaluation_results import _evaluation_results


class EmployeePublicationActivities:
    def __init__(
        self,
        intents: PublicationWorkflowIntents,
        verifier: TemporalPublicationWorkflowVerifier,
        service: EmployeePublicationService,
    ) -> None:
        self.intents, self.verifier, self.service = intents, verifier, service

    @activity.defn(name=PUBLICATION_COMMIT)
    async def publish(self, reference: PublicationWorkflowReference) -> EmployeePublicationReceipt:
        if not activity.in_activity():
            raise ApplicationError(
                "Publication requires a native remote Activity", non_retryable=True
            )
        info = activity.info()
        if (
            info.is_local
            or not info.task_token
            or info.activity_type != PUBLICATION_COMMIT
            or info.activity_id != "verify-and-publish"
            or info.task_queue != PUBLICATION_QUEUE
            or info.namespace != self.verifier.client.namespace
            or (
                info.workflow_namespace is not None
                and info.workflow_namespace != self.verifier.client.namespace
            )
            or info.workflow_type != PUBLICATION_WORKFLOW
            or info.workflow_id
            != publication_workflow_id(reference.tenant_id, reference.operation_id)
            or not info.workflow_run_id
            or not 1 <= info.attempt <= 3
            or (info.retry_policy is not None and info.retry_policy.maximum_attempts != 3)
            or info.heartbeat_timeout != timedelta(seconds=30)
            or info.start_to_close_timeout != timedelta(seconds=10800)
            or info.schedule_to_close_timeout != timedelta(seconds=32800)
        ):
            raise ApplicationError("Publication Activity context is invalid", non_retryable=True)

        try:
            async with activity_heartbeats("publication"):
                stored = await self.intents.load(reference)

                async def verify() -> None:
                    current = await self.intents.load(reference)
                    if (current.operation, current.subject, current.expires_at) != (
                        stored.operation,
                        stored.subject,
                        stored.expires_at,
                    ):
                        raise InvalidMutation("Publication command changed during source access")
                    activity.heartbeat()
                    await self.verifier.verify(
                        reference,
                        run_id=info.workflow_run_id,
                        first_run_id=current.first_run_id,
                        activity_id=info.activity_id,
                    )

                await verify()
                result = await self.service.execute(stored, info.workflow_run_id, verify)
                await verify()
                return result
        except (AuthorizationDenied, InvalidMutation, ResourceNotFound, ValueError):
            raise ApplicationError(
                "Publication current authorization or original source rejected",
                type="PublicationSourceRejected",
                non_retryable=True,
            ) from None
        except CancelledError:
            raise
        except Exception as error:
            raise unconfirmed_activity_failure(error, "publication") from None


def employee_publication_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EmployeePublicationActivities:
    return _employee_publication_activities(settings, engine, client, counters=counters)


def _employee_publication_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EmployeePublicationActivities:
    results = _evaluation_results(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    catalog = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    targets = load_connector_targets(settings.connector_target_manifest_path)
    composition = (
        PreparedReferencePublicationComposition(
            engine, results._access.authorization, catalog, targets, enabled=True
        )
        if usage_based
        else SqlPublicationComposition(engine, results._access.authorization, catalog, targets)
    )
    return EmployeePublicationActivities(
        SqlPublicationWorkflowIntents(
            async_sessionmaker(engine, expire_on_commit=False), composition.store
        ),
        TemporalPublicationWorkflowVerifier(client),
        composition.service(results),
    )

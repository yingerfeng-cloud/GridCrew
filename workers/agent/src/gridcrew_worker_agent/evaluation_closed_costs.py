"""Compose original closed-Task test calculations without a model sender.

Construction does not load a target inventory, provider credential, or live
binding. The startup owner supplies the original observation blob reader and
must separately verify the current versioned collector and native closure.
Collection still writes verified test calculations to the original ledger;
missing usage or unknown sends retain their original holds.
"""

from decimal import Decimal

from gridcrew_application import AuthorizationService, AuthorizationSubject, InvalidMutation
from gridcrew_application.tasks import TaskService
from gridcrew_config import Settings
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.model_budget import BudgetGrant, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_cost_collection import SqlClosedTaskTestCosts
from gridcrew_persistence.model_observations import ObservationBlobs, SqlModelTransportObservations
from gridcrew_persistence.model_reference_quotes import SqlModelReferenceQuotes
from gridcrew_persistence.model_test_costs import SqlModelTestCosts
from gridcrew_persistence.model_unsent_release import SqlClosedTaskUnsentReleases
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_persistence.models import ActivityOperation, Evidence
from gridcrew_persistence.tasks import SqlTaskStore
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


class DenyBudgetAdmission:
    """This composition can calculate old sends, never fund or bill a send."""

    async def verify_operation(
        self, session: AsyncSession, operation: ActivityOperation
    ) -> BudgetGrant:
        raise InvalidMutation("Evaluation-only accounting cannot admit a model operation")

    async def verify_charge(
        self,
        session: AsyncSession,
        reservation: ModelBudgetReservation,
        evidence: Evidence,
        amount: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant:
        raise InvalidMutation("Evaluation-only accounting cannot admit an actual model charge")


def evaluation_closed_task_costs(
    settings: Settings,
    engine: AsyncEngine,
    collector: AuthorizationSubject,
    blobs: ObservationBlobs,
) -> SqlClosedTaskTestCosts:
    """Return the bounded original collector; no connection or Worker is started."""
    if settings.runtime_profile != "m3":
        raise InvalidMutation("Evaluation-only accounting requires the explicit M3 profile")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    references = SqlModelReferenceQuotes(
        authorization, collector, FrozenPublicModelPrices(), enabled=True
    )
    observations = SqlModelTransportObservations(
        sessions,
        authorization,
        collector,
        blobs,
        normalize_transport_receipt,
        environment=settings.env.value,
    )
    # The closed path only reads an existing usage proof. Do not install a writer
    # on observations or manufacture missing usage by calling record().
    usage = SqlModelUsageEstimates(
        observations, estimated_inputs_enabled=True, references=references
    )
    test_costs = SqlModelTestCosts(usage, enabled=True)
    tasks = TaskService(
        authorization, SqlTaskStore.from_engine(engine), environment=settings.env.value
    )
    ledger = SqlModelBudgetLedger(
        sessions,
        DenyBudgetAdmission(),
        test_costs=test_costs,
        unsent_releases=SqlClosedTaskUnsentReleases(authorization, tasks, collector),
    )
    return SqlClosedTaskTestCosts(
        sessions, authorization, tasks, ledger, enabled=True, release_unsent=True
    )

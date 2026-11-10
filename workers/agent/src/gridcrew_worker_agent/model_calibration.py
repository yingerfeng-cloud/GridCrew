"""Explicit diagnostic composition. Merely importing or constructing the switch does no I/O."""

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from gridcrew_application import AuthorizationService, AuthorizationSubject, InvalidMutation
from gridcrew_application.model_calibration import CalibrationSender
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import (
    CALIBRATION_ACTIVITY,
    CALIBRATION_BUILD,
    CALIBRATION_PROJECT,
    CALIBRATION_QUEUE,
    CALIBRATION_WORKFLOW,
    CalibrationObservation,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationProjection,
    CalibrationTaskRequest,
)
from gridcrew_model_gateway.calibration import (
    CalibrationHttpTransport,
    encode_calibration_payload,
    observe_calibration,
)
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.calibration_test_costs import SqlCalibrationTestCosts
from gridcrew_persistence.model_calibration import SqlCalibrationStore
from gridcrew_persistence.model_calibration_admission import CalibrationAuthority
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_temporal_workflows.calibration_execution import TemporalCalibrationVerifier
from gridcrew_temporal_workflows.model_calibration import (
    ModelCalibrationTaskWorkflow,
    ModelCalibrationWorkflow,
)
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.worker import Worker


@dataclass(frozen=True, slots=True, repr=False)
class CalibrationCredentials:
    inventory: ModelTargetInventory
    switch: CalibrationSwitch = field(default_factory=CalibrationSwitch)

    def resolve(self, plan: CalibrationPlan, target_key: str) -> SecretStr:
        self.switch.require(plan.run_id, plan.checksum, plan.created_at, plan.expires_at)
        tasks = [t for t in plan.tasks if t.target.target_key == target_key]
        if len(tasks) != 1:
            raise ValueError("calibration.exact_credential_snapshot_required")
        target = tasks[0].target
        if (
            target.credential_binding_id != self.inventory.binding_id
            or plan.tenant_id != self.inventory.tenant_id
        ):
            raise ValueError("calibration.exact_credential_snapshot_required")
        expected = self.inventory.descriptor_data(target_key)
        if any(target.model_dump()[key] != value for key, value in expected.items()):
            raise ValueError("calibration.exact_configured_target_required")
        return self.inventory.resolve_calibration_credential(
            plan.tenant_id,
            target_key,
            target.credential_binding_id,
            run_id=plan.run_id,
            plan_checksum=plan.checksum,
            created_at=plan.created_at,
            expires_at=plan.expires_at,
            switch=self.switch,
        )


def verify_calibration_reference(path: Path, plan: CalibrationPlan) -> None:
    """Read only the public frozen source. Estimates remain separate from account quotes."""
    if (
        path.name
        not in {
            "M3_MODEL_PRICE_REFERENCE.json",
            "m3_model_price_reference_20261025.json",
            "m3_model_price_reference_20261029.json",
            "m3_model_price_reference_20261106.json",
            "m3_model_price_reference_20261110.json",
        }
        or path.is_symlink()
        or path.stat().st_size > 131072
    ):
        raise ValueError("calibration.frozen_reference_original_required")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != plan.reference_price_checksum:
        raise ValueError("calibration.frozen_reference_original_required")
    from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices

    prices = FrozenPublicModelPrices()
    # Budget basis is a hypothetical diagnostic stop threshold, never a token-count result.
    for task in plan.tasks:
        quote = prices.quote(task.target, "0" * 64, plan.created_at, plan.expires_at)
        rates = quote.input_cny_per_million, quote.output_cny_per_million
        estimate = 4 * (Decimal(8000) * rates[0] + Decimal(64) * rates[1]) / Decimal(1_000_000)
        if estimate > Decimal("1"):
            raise ValueError("calibration.reference_estimate_exceeds_task_hold")


class CalibrationActivities:
    def __init__(
        self, request_plan: CalibrationPlan, store: SqlCalibrationStore, sender: CalibrationSender
    ) -> None:
        self.plan, self.store, self.sender = request_plan, store, sender

    @activity.defn(name=CALIBRATION_PROJECT)
    async def project(self, value: CalibrationProjection) -> None:
        if value.request.plan != self.plan:
            raise InvalidMutation("calibration.original_process_plan_required")
        await self.store.project(value)

    @activity.defn(name=CALIBRATION_ACTIVITY)
    async def probe(self, probe: CalibrationProbe) -> CalibrationObservation:
        entries = [t for t in self.plan.tasks if t.task_id == probe.task_id]
        if len(entries) != 1:
            raise InvalidMutation("calibration.original_process_task_required")
        request = CalibrationTaskRequest(plan=self.plan, task=entries[0])
        finished = asyncio.Event()

        async def heartbeat() -> None:
            while not finished.is_set():
                activity.heartbeat("bounded-calibration")
                try:
                    await asyncio.wait_for(finished.wait(), timeout=2)
                except TimeoutError:
                    pass

        pulse = asyncio.create_task(heartbeat())
        try:
            observation = await self.sender.send(
                request, probe, encode_calibration_payload(self.plan, probe)
            )
            if observation is None:
                raise InvalidMutation("calibration.original_send_outcome_unknown")
            return observation
        finally:
            finished.set()
            await pulse


@dataclass(frozen=True, slots=True)
class CalibrationRuntime:
    plan: CalibrationPlan
    switch: CalibrationSwitch
    store: SqlCalibrationStore = field(repr=False)
    activities: CalibrationActivities = field(repr=False)
    inventory: ModelTargetInventory = field(repr=False)

    def worker(self, client: Client) -> Worker:
        self.switch.require(
            self.plan.run_id, self.plan.checksum, self.plan.created_at, self.plan.expires_at
        )
        return Worker(
            client,
            task_queue=CALIBRATION_QUEUE,
            workflows=[ModelCalibrationWorkflow, ModelCalibrationTaskWorkflow],
            activities=[self.activities.project, self.activities.probe],
            build_id=CALIBRATION_BUILD,
            max_concurrent_activities=1,
        )

    async def launch(self, client: Client) -> str:
        from gridcrew_contracts.model_calibration import calibration_workflow_id

        self.switch.require(
            self.plan.run_id, self.plan.checksum, self.plan.created_at, self.plan.expires_at
        )
        await self.store.register_plan(self.plan)
        handle = await client.start_workflow(
            CALIBRATION_WORKFLOW,
            self.plan,
            id=calibration_workflow_id(self.plan.tenant_id, self.plan.run_id),
            task_queue=CALIBRATION_QUEUE,
            execution_timeout=timedelta(seconds=660),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        # A repeated launcher only addresses the original stable native workflow; it never
        # resets the run, changes the plan, creates fresh Tasks or refunds an unknown send.
        return handle.id


def calibration_runtime(
    *,
    client: Client,
    plan: CalibrationPlan,
    inventory: ModelTargetInventory,
    authorization: AuthorizationService,
    executor: AuthorizationSubject,
    collector: AuthorizationSubject,
    sessions: async_sessionmaker[AsyncSession],
    blobs: ObservationBlobs,
    reference_path: Path,
    environment: str,
    switch: CalibrationSwitch | None = None,
    test_costs_enabled: bool = False,
) -> CalibrationRuntime:
    # A normal Worker/profile cannot accidentally opt in. No environment/file/key read here.
    switch = switch or CalibrationSwitch()
    switch.require(plan.run_id, plan.checksum, plan.created_at, plan.expires_at)
    verify_calibration_reference(reference_path, plan)
    credentials = CalibrationCredentials(inventory, switch)
    for task in plan.tasks:
        # Validate the whole configured pair before allocating either hold.
        credentials.resolve(plan, task.target.target_key)
        encode_calibration_payload(
            plan,
            CalibrationProbe(
                plan_checksum=plan.checksum,
                run_id=plan.run_id,
                tenant_id=plan.tenant_id,
                task_id=task.task_id,
                target_key=task.target.target_key,
                number=1,
                deadline=plan.expires_at,
            ),
        )
    authority = CalibrationAuthority(
        authorization, switch, executor, collector, environment=environment
    )
    store = SqlCalibrationStore(
        sessions,
        authority,
        TemporalCalibrationVerifier(client),
        blobs,
        encode_calibration_payload,
        observe_calibration,
        test_costs=SqlCalibrationTestCosts(
            authority,
            blobs,
            encode_calibration_payload,
            observe_calibration,
            FrozenPublicModelPrices(),
            enabled=True,
        )
        if test_costs_enabled is True
        else None,
    )
    proxy_url = inventory.openai_proxy_url
    transport = (
        CalibrationHttpTransport(openai_proxy_url=proxy_url)
        if proxy_url is not None
        else CalibrationHttpTransport()
    )
    sender = CalibrationSender(store, transport, credentials)
    return CalibrationRuntime(
        plan, switch, store, CalibrationActivities(plan, store, sender), inventory
    )

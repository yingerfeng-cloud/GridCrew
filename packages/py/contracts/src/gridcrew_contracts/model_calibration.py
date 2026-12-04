"""Bounded diagnostic references; never normal token counts or execution qualification."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.model_reference_prices import (
    OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT,
    OPENAI_REFERENCE_PRICE_SNAPSHOT,
    OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT,
    QWEN38_REFERENCE_PRICE_SNAPSHOT,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor, TargetKey

CALIBRATION_WORKFLOW = "GridCrewBoundedModelCalibrationWorkflow"
CALIBRATION_TASK_WORKFLOW = "GridCrewBoundedModelCalibrationTaskWorkflow"
CALIBRATION_QUEUE = "gridcrew.execution.model-calibration.v1"
CALIBRATION_ACTIVITY = "gridcrew.model-gateway.calibration.probe.v1"
CALIBRATION_PROJECT = "gridcrew.model-gateway.calibration.project.v1"
CALIBRATION_QUERY = "calibration_admission_v1"
CALIBRATION_PACK_QUERY = "calibration_pack_admission_v1"
CALIBRATION_BUILD = "gridcrew.m3.model-calibration.v1"
CALIBRATION_OPERATION = "model_calibration"
CATALOG_VERSION = "gridcrew.calibration.synthetic.v1"
CALIBRATION_REFERENCE_PRICE_SHA256 = (
    "6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d"
)
_NS = uuid5(NAMESPACE_URL, CATALOG_VERSION)
ProbeNumber = Annotated[int, Field(strict=True, ge=1, le=4)]


def calibration_messages(number: int) -> bytes:
    """Only this compiled catalog can reach the diagnostic encoder. No caller text."""
    if type(number) is not int or not 1 <= number <= 4:
        raise ValueError("calibration.fixed_probe_required")
    samples = (
        [{"role": "user", "content": 'Return JSON {"ok":true}.'}],
        [{"role": "user", "content": 'Return JSON {"sample":"A1"}.'}],
        [{"role": "user", "content": '合成校准文本。请返回 JSON {"ok":true}。'}],
        [
            {"role": "user", "content": 'Return JSON {"ok":true}.'},
            {"role": "assistant", "content": '{"ok":true}'},
            {"role": "user", "content": 'Return JSON {"ok":true} again.'},
        ],
    )
    value = [{"role": "system", "content": "Synthetic metering probe. Output only JSON."}]
    value.extend(samples[number - 1])
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 512:
        raise ValueError("calibration.catalog_exceeds_byte_limit")
    return raw


CATALOG_CHECKSUM = hashlib.sha256(
    b"\n".join(calibration_messages(n) for n in range(1, 5))
).hexdigest()


def calibration_identity(run_id: UUID, name: str) -> UUID:
    return uuid5(_NS, f"{run_id}/{name}")


def calibration_workflow_id(tenant_id: UUID, run_id: UUID) -> str:
    return f"gridcrew-calibration-{tenant_id.hex}-{run_id.hex}"


class CalibrationTask(FrozenContract):
    task_id: UUID
    # An existing, scoped Release is an association, never evaluation/publish qualification.
    employee_release_id: UUID
    target: ModelTargetDescriptor

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        non_nil_uuid(self.employee_release_id, "employee_release_id")
        return self


class CalibrationPlan(FrozenContract):
    profile: Literal["gridcrew.model.calibration.plan.v1"] = "gridcrew.model.calibration.plan.v1"
    run_id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    requester_principal_id: UUID
    executor_principal_id: UUID
    collector_principal_id: UUID
    tasks: tuple[CalibrationTask, ...] = Field(min_length=1, max_length=2)
    created_at: AwareDatetime
    expires_at: AwareDatetime
    catalog_checksum: Checksum = CATALOG_CHECKSUM
    reference_price_checksum: Checksum
    # A diagnostic stop threshold and reference estimate, NOT an input token count.
    input_stop_threshold: Literal[8000] = 8000
    output_token_budget: Literal[64] = 64
    request_limit: Literal[8] = 8
    task_request_limit: Literal[4] = 4
    task_hold_cny: Literal["1.00000000"] = "1.00000000"
    run_hold_limit_cny: Literal["2.00000000"] = "2.00000000"
    metering_status: Literal["unverified"] = "unverified"
    price_status: Literal["public_reference_only"] = "public_reference_only"

    @model_validator(mode="after")
    def bounded(self) -> Self:
        for name in (
            "run_id",
            "tenant_id",
            "organization_id",
            "workspace_id",
            "requester_principal_id",
            "executor_principal_id",
            "collector_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if (
            len(
                {
                    self.requester_principal_id,
                    self.executor_principal_id,
                    self.collector_principal_id,
                }
            )
            != 3
        ):
            raise ValueError("calibration.independent_principals_required")
        if not timedelta(0) < self.expires_at - self.created_at <= timedelta(hours=1):
            raise ValueError("calibration.bounded_plan_window_required")
        if self.catalog_checksum != CATALOG_CHECKSUM:
            raise ValueError("calibration.fixed_catalog_required")
        if self.reference_price_checksum not in {
            CALIBRATION_REFERENCE_PRICE_SHA256,
            QWEN38_REFERENCE_PRICE_SNAPSHOT,
            OPENAI_REFERENCE_PRICE_SNAPSHOT,
            OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT,
            OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT,
        }:
            raise ValueError("calibration.frozen_reference_price_required")
        keys = [task.target.target_key for task in self.tasks]
        added = {"openai.global.luna6.v1", "openai.global.sol61.v1"}
        pair = added | {"openai.global.terra61.v1"}
        terra_none = "openai.global.terra61.none.v1" in keys
        none_pair = {"openai.global.terra61.none.v1", "openai.global.luna6.v1"}
        if (
            self.reference_price_checksum == OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT
            and (not terra_none or not set(keys) <= none_pair)
        ) or (
            terra_none
            and (
                self.reference_price_checksum != OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT
                or not set(keys) <= none_pair
            )
        ):
            raise ValueError("calibration.fixed_model_reference_pair_required")
        if self.reference_price_checksum == OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT and (
            not set(keys) <= pair or not set(keys) & added
        ):
            raise ValueError("calibration.fixed_model_reference_pair_required")
        if (
            not terra_none
            and set(keys) & added
            and (
                not set(keys) <= pair
                or self.reference_price_checksum != OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT
            )
        ):
            raise ValueError("calibration.fixed_model_reference_pair_required")
        if (
            (
                "bailian.cn.qwen38flash.v1" in keys
                and self.reference_price_checksum != QWEN38_REFERENCE_PRICE_SNAPSHOT
            )
            or (
                "bailian.cn.flash.20260715" in keys
                and self.reference_price_checksum != CALIBRATION_REFERENCE_PRICE_SHA256
            )
            or (
                "openai.global.terra61.v1" in keys
                and (
                    self.reference_price_checksum
                    not in {OPENAI_REFERENCE_PRICE_SNAPSHOT, OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT}
                    or any(k.startswith("bailian.") for k in keys)
                )
            )
            or {"bailian.cn.flash.20260715", "bailian.cn.qwen38flash.v1"}.issubset(keys)
        ):
            raise ValueError("calibration.fixed_model_reference_pair_required")
        if len(set(keys)) != len(keys) or len({t.task_id for t in self.tasks}) != len(keys):
            raise ValueError("calibration.unique_task_and_target_required")
        for task in self.tasks:
            if task.task_id != calibration_identity(self.run_id, task.target.target_key):
                raise ValueError("calibration.stable_task_identity_required")
        return self

    @property
    def checksum(self) -> str:
        from gridcrew_contracts.employee_assembly import assembly_bytes

        return hashlib.sha256(assembly_bytes(self.model_dump(mode="json"))).hexdigest()

    @property
    def hold_cny(self) -> Decimal:
        return Decimal(len(self.tasks))


class CalibrationProbe(FrozenContract):
    plan_checksum: Checksum
    run_id: UUID
    tenant_id: UUID
    task_id: UUID
    target_key: TargetKey
    number: ProbeNumber
    deadline: AwareDatetime

    @property
    def call_id(self) -> UUID:
        return calibration_identity(self.run_id, f"{self.task_id}/probe/{self.number}")


CalibrationStop = Literal[
    "none",
    "authorization",
    "expired",
    "unknown_send",
    "usage_missing",
    "model_mismatch",
    "token_limit",
    "response_invalid",
    "source_missing",
    "framing_unverified",
    "cancelled",
]


class CalibrationObservation(FrozenContract):
    probe: CalibrationProbe
    input_evidence_id: UUID
    output_evidence_id: UUID
    response_checksum: Checksum
    observed_at: AwareDatetime
    usage: TokenUsage = Field(default_factory=TokenUsage)
    actual_model: Annotated[str | None, Field(max_length=256)] = Field(default=None, repr=False)
    completion_id: Annotated[str | None, Field(max_length=256)] = Field(default=None, repr=False)
    provider_request_id: Annotated[str | None, Field(max_length=256)] = Field(
        default=None, repr=False
    )
    stop_reason: CalibrationStop
    metering_status: Literal["unverified"] = "unverified"
    actual_cost_status: Literal["unknown"] = "unknown"


class CalibrationTaskRequest(FrozenContract):
    plan: CalibrationPlan
    task: CalibrationTask

    @model_validator(mode="after")
    def bound(self) -> Self:
        if self.task not in self.plan.tasks:
            raise ValueError("calibration.original_task_required")
        return self


class CalibrationAdmission(FrozenContract):
    request: CalibrationTaskRequest
    probe: CalibrationProbe | None = None
    activity_id: str | None = None
    phase: Literal["starting", "probe", "stopping", "closed"]


class CalibrationTaskResult(FrozenContract):
    task_id: UUID
    observations: tuple[CalibrationObservation, ...] = Field(default=(), max_length=4)
    stop_reason: CalibrationStop


class CalibrationProjection(FrozenContract):
    request: CalibrationTaskRequest
    state: Literal["started", "completed", "failed", "cancelled"]


class CalibrationPackAdmission(FrozenContract):
    plan_checksum: Checksum
    task_id: UUID | None


class CalibrationRunResult(FrozenContract):
    run_id: UUID
    results: tuple[CalibrationTaskResult, ...] = Field(max_length=2)
    metering_status: Literal["unverified"] = "unverified"


class CalibrationInputDocument(FrozenContract):
    profile: Literal["gridcrew.model.calibration.input.v1"]
    probe: CalibrationProbe
    target: ModelTargetDescriptor = Field(repr=False)
    object_key: Annotated[str, Field(min_length=1, max_length=1024)] = Field(repr=False)
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=8192)]
    messages_checksum: Checksum
    messages_bytes: Annotated[int, Field(strict=True, ge=1, le=512)]
    metering_status: Literal["unverified"] = "unverified"
    price_status: Literal["public_reference_only"] = "public_reference_only"
    actual_cost_status: Literal["unknown"] = "unknown"


class CalibrationOutputDocument(FrozenContract):
    profile: Literal["gridcrew.model.calibration.output.v1"]
    observation: CalibrationObservation = Field(repr=False)
    object_key: Annotated[str, Field(min_length=1, max_length=1024)] = Field(repr=False)
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=0, le=262144)]
    http_status: Annotated[int | None, Field(strict=True, ge=200, le=599)]
    transport_error: Literal["timeout", "connection_lost", "response_rejected", "cancelled"] | None
    expected_target: ModelTargetDescriptor = Field(repr=False)
    sent_at: AwareDatetime
    workflow_id: Annotated[str, Field(min_length=1, max_length=256)]
    run_id: Annotated[str, Field(min_length=1, max_length=64)]
    first_output_evidence_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class CalibrationNativeContext:
    namespace: str
    workflow_id: str
    run_id: str
    parent_workflow_id: str


@dataclass(frozen=True, slots=True)
class CalibrationSend:
    probe: CalibrationProbe
    payload_checksum: str
    input_evidence_id: str
    sent_at: datetime
    native: CalibrationNativeContext


@dataclass(frozen=True, slots=True)
class CalibrationWire:
    observed_at: datetime
    body: bytes = field(repr=False)
    http_status: int | None = None
    provider_request_id: str | None = field(default=None, repr=False)
    transport_error: (
        Literal["timeout", "connection_lost", "response_rejected", "cancelled"] | None
    ) = None

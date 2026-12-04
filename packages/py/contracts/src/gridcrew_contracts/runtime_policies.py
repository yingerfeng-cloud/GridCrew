"""Five independent versioned configuration policies, without executable/credential flags."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.model_targets import TargetKey
from gridcrew_contracts.registry import (
    CreateRegistryObjectRequest,
    Name,
    Reason,
)

PolicyKind = Literal[
    "model_policy", "autonomy_policy", "memory_policy", "data_scope_policy", "prompt"
]
ModelPriceVersion = Literal[
    "bailian-cn-flash-reference-20261012-v1",
    "bailian-cn-qwen38flash-reference-20261025-v1",
    "ark-cn-lite-standard-reference-20261012-v1",
    "openai-terra61-usd-budget-20261029-v1",
    "openai-terra61-none-usd-budget-20261110-v1",
    "openai-luna6-usd-budget-20261106-v1",
    "openai-sol61-usd-budget-20261106-v1",
]
APPROVED_MODEL_TARGET_PAIRS: tuple[tuple[TargetKey, TargetKey], ...] = (
    ("bailian.cn.flash.20260715", "ark.cn.lite.260915"),
    ("bailian.cn.qwen38flash.v1", "ark.cn.lite.260915"),
    ("ark.cn.lite.260915", "bailian.cn.qwen38flash.v1"),
    ("openai.global.terra61.v1", "ark.cn.lite.260915"),
    ("ark.cn.lite.260915", "openai.global.terra61.v1"),
    ("openai.global.luna6.v1", "openai.global.sol61.v1"),
    ("openai.global.sol61.v1", "openai.global.luna6.v1"),
    ("openai.global.luna6.v1", "openai.global.terra61.v1"),
    ("openai.global.terra61.v1", "openai.global.luna6.v1"),
    ("openai.global.terra61.none.v1", "openai.global.luna6.v1"),
    ("openai.global.luna6.v1", "openai.global.terra61.none.v1"),
)


class PolicyDefinition(FrozenContract):
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    name: Name

    @model_validator(mode="after")
    def trimmed_name(self) -> Self:
        if self.name != self.name.strip() or not self.name:
            raise ValueError("policy name must be trimmed")
        return self


class BudgetLimits(FrozenContract):
    currency: Literal["CNY"] = "CNY"
    scale: Literal[1000000] = 1000000

    @field_validator("scale", mode="before")
    @classmethod
    def integer_scale(cls, value: object) -> int:
        if type(value) is not int or value != 1000000:
            raise ValueError("budget scale must be the exact integer unit")
        return value

    total: Annotated[int, Field(strict=True, ge=1, le=500000000)] = 500000000
    daily: Annotated[int, Field(strict=True, ge=1, le=100000000)] = 100000000
    round: Annotated[int, Field(strict=True, ge=1, le=30000000)] = 30000000
    task: Annotated[int, Field(strict=True, ge=1, le=1000000)] = 1000000

    @model_validator(mode="after")
    def nested_limits(self) -> Self:
        if not self.task <= self.round <= self.daily <= self.total:
            raise ValueError("budget limits must be ordered task, round, daily, total")
        return self


class ModelPolicyDefinition(PolicyDefinition):
    kind: Literal["model_policy"] = "model_policy"
    # Omitted legacy values keep their original serialized definition and checksum.
    input_verification: Literal["complete_chat_count_v1", "observed_usage_reference_v2"] | None = (
        Field(default=None, exclude_if=lambda value: value is None)
    )
    # Immutable logical targets resolve through approved server configuration, never arbitrary URLs.
    primary_target: TargetKey = "bailian.cn.flash.20260715"
    fallback_target: TargetKey = "ark.cn.lite.260915"
    primary_price_version: ModelPriceVersion = "bailian-cn-flash-reference-20261012-v1"
    fallback_price_version: ModelPriceVersion = "ark-cn-lite-standard-reference-20261012-v1"
    egress_scope: Literal["synthetic_non_sensitive_acceptance"] = (
        "synthetic_non_sensitive_acceptance"
    )
    max_input_tokens: Annotated[int, Field(strict=True, ge=1, le=8000)] = 8000
    max_output_tokens: Annotated[int, Field(strict=True, ge=1, le=4096)] = 2000
    max_case_tokens: Annotated[int, Field(strict=True, ge=1, le=60000)] = 60000
    max_model_calls: Annotated[int, Field(strict=True, ge=1, le=6)] = 6
    request_timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=60)] = 60
    connect_timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=5)] = 5
    max_repairs: Annotated[int, Field(strict=True, ge=0, le=1)] = 1
    budgets: BudgetLimits = Field(default_factory=BudgetLimits)

    @property
    def uses_observed_usage(self) -> bool:
        return self.input_verification == "observed_usage_reference_v2"

    @model_validator(mode="after")
    def bounded_connection_deadline(self) -> Self:
        if self.connect_timeout_seconds > self.request_timeout_seconds:
            raise ValueError("connect timeout exceeds request deadline")
        prices = {
            "bailian.cn.flash.20260715": "bailian-cn-flash-reference-20261012-v1",
            "bailian.cn.qwen38flash.v1": "bailian-cn-qwen38flash-reference-20261025-v1",
            "ark.cn.lite.260915": "ark-cn-lite-standard-reference-20261012-v1",
            "openai.global.terra61.v1": "openai-terra61-usd-budget-20261029-v1",
            "openai.global.terra61.none.v1": "openai-terra61-none-usd-budget-20261110-v1",
            "openai.global.luna6.v1": "openai-luna6-usd-budget-20261106-v1",
            "openai.global.sol61.v1": "openai-sol61-usd-budget-20261106-v1",
        }
        if (self.primary_target, self.fallback_target) not in APPROVED_MODEL_TARGET_PAIRS:
            raise ValueError("model target pair differs from the approved ordered targets")
        if (
            self.primary_price_version != prices[self.primary_target]
            or self.fallback_price_version != prices[self.fallback_target]
        ):
            raise ValueError("model target and reference price versions differ")
        if (
            self.primary_target
            in {
                "bailian.cn.qwen38flash.v1",
                "ark.cn.lite.260915",
                "openai.global.terra61.v1",
                "openai.global.terra61.none.v1",
                "openai.global.luna6.v1",
                "openai.global.sol61.v1",
            }
            and not self.uses_observed_usage
        ):
            raise ValueError("new primary requires the approved observed usage policy")
        if (
            self.primary_target in {"openai.global.luna6.v1", "openai.global.sol61.v1"}
            or "openai.global.terra61.none.v1" in (self.primary_target, self.fallback_target)
        ) and self.max_model_calls > 2:
            raise ValueError("all-OpenAI candidate requires at most two actual calls")
        if (
            "openai.global.terra61.v1" in (self.primary_target, self.fallback_target)
            and self.max_model_calls > 3
        ):
            raise ValueError(
                "OpenAI candidate requires at most three calls within original round budget"
            )
        return self


class AutonomyPolicyDefinition(PolicyDefinition):
    kind: Literal["autonomy_policy"] = "autonomy_policy"
    maximum_level: Literal["L0", "L1", "L2", "L3"] = "L1"
    high_risk_requires_approval: Literal[True] = True
    max_steps: Annotated[int, Field(strict=True, ge=1, le=8)] = 8
    max_model_calls: Annotated[int, Field(strict=True, ge=1, le=6)] = 6
    max_tool_operations: Annotated[int, Field(strict=True, ge=1, le=4)] = 4
    max_automatic_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 300

    @field_validator("high_risk_requires_approval", mode="before")
    @classmethod
    def mandatory_boolean_approval(cls, value: object) -> bool:
        if type(value) is not bool or value is not True:
            raise ValueError("high risk approval must be the true boolean")
        return value


class MemoryPolicyDefinition(PolicyDefinition):
    kind: Literal["memory_policy"] = "memory_policy"
    scope_mode: Literal["task", "task_and_explicit_session"] = "task"
    long_term_write: Literal[False] = False
    reads_require_current_authorization: Literal[True] = True
    invalidate_task_context_on_terminal: Literal[True] = True

    @field_validator(
        "long_term_write",
        "reads_require_current_authorization",
        "invalidate_task_context_on_terminal",
        mode="before",
    )
    @classmethod
    def boolean_memory_rule(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("memory rules require boolean values")
        return value


class DataScopePolicyDefinition(PolicyDefinition):
    kind: Literal["data_scope_policy"] = "data_scope_policy"
    classification: Literal["synthetic_non_sensitive"] = "synthetic_non_sensitive"
    workspace_ids: tuple[UUID, ...] = Field(default=(), max_length=32)
    permission_policies: tuple[AssetVersionContract, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def valid_references(self) -> Self:
        for value in self.workspace_ids:
            non_nil_uuid(value, "workspace_id")
        identities = [(ref.object_id, ref.version) for ref in self.permission_policies]
        if len(set(self.workspace_ids)) != len(self.workspace_ids) or len(set(identities)) != len(
            identities
        ):
            raise ValueError("duplicate data scope reference")
        if any(ref.kind != "permission_policy" for ref in self.permission_policies):
            raise ValueError("data scope requires permission policy versions")
        return self


class PromptTemplateDefinition(PolicyDefinition):
    kind: Literal["prompt"] = "prompt"
    instructions: Annotated[str, Field(min_length=1, max_length=16000)]
    input_variables: tuple[LogicalKey, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def valid_prompt(self) -> Self:
        if not self.instructions.strip() or len(set(self.input_variables)) != len(
            self.input_variables
        ):
            raise ValueError("prompt must be nonblank with unique variables")
        return self


PolicyDocument = Annotated[
    ModelPolicyDefinition
    | AutonomyPolicyDefinition
    | MemoryPolicyDefinition
    | DataScopePolicyDefinition
    | PromptTemplateDefinition,
    Field(discriminator="kind"),
]


class CreateRuntimePolicyObjectRequest(CreateRegistryObjectRequest):
    """Metadata shares the scoped authoring contract, without capability bindings."""


class CreateRuntimePolicyVersionRequest(FrozenContract):
    expected_current_version: Annotated[int, Field(strict=True, ge=0, le=2147483646)]
    definition: PolicyDocument
    reason: Reason


class RuntimePolicySnapshot(FrozenContract):
    kind: PolicyKind
    scope: AssetScopeContract
    object_id: UUID
    version: PositiveInteger
    definition: PolicyDocument

    @model_validator(mode="after")
    def consistent_identity(self) -> Self:
        non_nil_uuid(self.object_id, "object_id")
        if self.kind != self.definition.kind:
            raise ValueError("definition kind differs from policy kind")
        return self


class RuntimePolicyObjectView(ContractModel):
    kind: PolicyKind
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    owner_principal_id: UUID
    business_key: str
    name: str
    status: Literal["active", "disabled"]
    revision: PositiveInteger
    current_version: PositiveInteger | None


class RuntimePolicyObjectList(ContractModel):
    items: list[RuntimePolicyObjectView]
    total: Annotated[int, Field(strict=True, ge=0)]
    next_cursor: str | None


class RuntimePolicyVersionView(ContractModel):
    snapshot: RuntimePolicySnapshot
    checksum: Checksum


class RuntimePolicyVersionList(ContractModel):
    items: list[RuntimePolicyVersionView]
    total: Annotated[int, Field(strict=True, ge=0)]

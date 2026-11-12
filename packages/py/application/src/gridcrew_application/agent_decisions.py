"""Check model proposals against current authorized sources and packaged typed handlers.

The result is a checked candidate, not an execution permit or a Task transition.
Temporal and each Gateway must independently recheck permissions, budget and approval.
"""

from __future__ import annotations

import hashlib
import json
from copy import copy
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV2
from gridcrew_contracts.agent_decisions import (
    AgentDecision,
    AgentDecisionIdentity,
    AgentPlanStep,
    AgentSourceInput,
    AgentStepInput,
)
from gridcrew_contracts.assembly import (
    AssetVersionContract,
    DependencyContract,
    FrozenContract,
    OutputContractReference,
    PayloadReference,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition
from gridcrew_contracts.source_observations import SourceObservationRequirements
from gridcrew_domain.assembly import (
    REGISTRY_KINDS,
    AssetKind,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.registry import DeploymentBinding
from pydantic import TypeAdapter, ValidationError

from gridcrew_application.acceptance_decisions import (
    NativeArgumentDecisionValidator,
    acceptance_decision_validator,
    acceptance_semantic_catalog_checksum,
    native_argument_decision_validator,
)
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.gateways import StructuredOutputValidator
from gridcrew_application.model_execution import NativeModelExecutionVerifier
from gridcrew_application.platform import AuthorizationSubject
from gridcrew_application.position_blueprints import PUBLISH, match_platform_position_template
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog, ResolvedDependency
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_observations import (
    ObservationCoverageError,
    observation_release,
    require_planned_observations,
)


class AgentDecisionError(ValueError):
    """Stable bounded reason only; never retain raw model/source/validation input."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


def decision_identity(request: ModelCallInputs | ModelCallRequest) -> AgentDecisionIdentity:
    context = request.context
    return AgentDecisionIdentity(
        context_checksum=payload_checksum(context.model_dump(mode="json")),
        release_checksum=context.release.checksum,
        input_digest=context.input_digest,
        input_revision=context.input_revision,
        run_generation=context.run_generation,
    )


def agent_decision_validator() -> StructuredOutputValidator[AgentDecision]:
    return StructuredOutputValidator(AgentDecision, schema_key="gridcrew.agent.decision.v1")


def installed_decision_validator(
    reference: OutputContractReference,
) -> (
    StructuredOutputValidator[AgentDecision]
    | StructuredOutputValidator[AcceptanceAgentDecisionV2]
    | NativeArgumentDecisionValidator
):
    for validator in (
        agent_decision_validator(),
        acceptance_decision_validator(),
        native_argument_decision_validator(),
    ):
        if reference == validator.contract:
            return validator
    raise AgentDecisionError("agent.context_mismatch")


@dataclass(frozen=True, slots=True)
class AgentCapabilityContract:
    """Deployed handler metadata, constructed by the server, never parsed from model JSON."""

    binding: DeploymentBinding
    input_type: type[FrozenContract] = field(repr=False)
    output_type: type[FrozenContract] = field(repr=False)
    effect: Literal["read", "draft", "write"]
    tool_operations: int

    def __post_init__(self) -> None:
        if self.binding.kind not in {AssetKind.SKILL, AssetKind.TOOL} or self.effect not in {
            "read",
            "draft",
            "write",
        }:
            raise ValueError("agent contract requires a skill/tool and a known effect")
        if type(self.tool_operations) is not int or not 0 <= self.tool_operations <= 4:
            raise ValueError("handler tool count must be bounded")
        for name in ("input", "output"):
            model = getattr(self, f"{name}_type")
            if (
                not issubclass(model, FrozenContract)
                or model.model_config.get("extra") != "forbid"
                or not model.model_config.get("frozen")
                or payload_checksum(model.model_json_schema())
                != getattr(self.binding, f"{name}_schema_checksum")
            ):
                raise ValueError("typed handler schema differs from its deployed binding")


@dataclass(frozen=True, slots=True)
class CheckedAgentStep:
    proposal: AgentPlanStep = field(repr=False)
    contract: AgentCapabilityContract
    # Includes resolved authorized source fields, excludes deferred output/missing inputs.
    arguments_json: str = field(repr=False)
    missing_parameters: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CheckedAgentDecision:
    proposal: AgentDecision = field(repr=False)
    response_checksum: str
    steps: tuple[CheckedAgentStep, ...]
    requires_approval: bool
    planned_tool_operations: int
    requirements: SourceObservationRequirements | None = field(default=None, repr=False)

    def materialize(
        self, step_key: str, prior_outputs: dict[str, FrozenContract]
    ) -> FrozenContract:
        """Pure typed assembly only. prior_outputs must come from governed real receipts.

        This method does not validate those receipts and never authorizes a tool call.
        Missing user input requires a new input revision and a fresh decision.
        """
        return materialize_checked_step(self.steps, step_key, prior_outputs)


def materialize_checked_step(
    checked_steps: tuple[CheckedAgentStep, ...],
    step_key: str,
    prior_outputs: dict[str, FrozenContract],
) -> FrozenContract:
    """Pure argument reconstruction shared by execution and historical content checks.

    Callers must independently prove prior outputs. This function grants no permit.
    """
    steps = {step.proposal.step_key: step for step in checked_steps}
    step = steps.get(step_key)
    if step is None or step.missing_parameters:
        raise AgentDecisionError("agent.parameters_incomplete")
    arguments = _object(step.arguments_json)
    for ref in step.proposal.input_references:
        if not isinstance(ref.value, AgentStepInput):
            continue
        producer = steps[ref.value.step_key]
        output = prior_outputs.get(ref.value.step_key)
        if type(output) is not producer.contract.output_type:
            raise AgentDecisionError("agent.output_contract_mismatch")
        # Revalidate even an internal model_construct/model_copy value before use.
        assert output is not None
        try:
            checked = producer.contract.output_type.model_validate_json(
                output.model_dump_json(), strict=True
            )
        except ValidationError:
            raise AgentDecisionError("agent.output_contract_mismatch") from None
        arguments[ref.parameter] = _path(checked.model_dump(mode="json"), ref.value.path)
    try:
        return step.contract.input_type.model_validate_json(_encode(arguments), strict=True)
    except ValidationError:
        raise AgentDecisionError("agent.parameters_invalid") from None


@dataclass(frozen=True, slots=True)
class HistoricalAgentDecisionCheck:
    """Read-only semantic recheck; intentionally has no step materialization method."""

    proposal: AgentDecision = field(repr=False)
    response_checksum: str
    requires_approval: bool
    planned_tool_operations: int
    steps: tuple[CheckedAgentStep, ...] = field(repr=False)


def _encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _object(raw: str) -> dict[str, object]:
    value = decode_json(raw, max_bytes=16384)
    if not isinstance(value, dict):
        raise AgentDecisionError("agent.parameters_invalid")
    return {key: item for key, item in value.items()}


def _path(value: object, path: tuple[str, ...]) -> object:
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise AgentDecisionError("agent.source_field_missing")
        value = value[key]
    return value


def _field_schema(model: type[FrozenContract], path: tuple[str, ...]) -> object:
    for index, name in enumerate(path):
        item = model.model_fields.get(name)
        if item is None:
            raise AgentDecisionError("agent.output_field_invalid")
        if index == len(path) - 1:
            return TypeAdapter(item.rebuild_annotation()).json_schema()
        nested = item.annotation
        if not isinstance(nested, type) or not issubclass(nested, FrozenContract):
            raise AgentDecisionError("agent.output_field_invalid")
        model = nested
    raise AgentDecisionError("agent.output_field_invalid")


def _payload_references(value: object) -> set[PayloadReference]:
    if isinstance(value, PayloadReference):
        return {value}
    if isinstance(value, FrozenContract):
        return set().union(
            *(_payload_references(getattr(value, name)) for name in type(value).model_fields)
        )
    if isinstance(value, (tuple, list)):
        return set().union(*(_payload_references(item) for item in value))
    if isinstance(value, dict):
        return set().union(*(_payload_references(item) for item in value.values()))
    return set()


class AgentDecisionChecker:
    def __init__(
        self,
        registry: RegistryService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        native: NativeModelExecutionVerifier,
        capabilities: tuple[AgentCapabilityContract, ...],
        deployment: DeploymentCatalog,
    ) -> None:
        self._registry, self._policies, self._artifacts, self._native = (
            registry,
            policies,
            artifacts,
            native,
        )
        entries = {(item.binding.kind, item.binding.binding_id): item for item in capabilities}
        self._contracts = MappingProxyType(entries)
        if len(self._contracts) != len(capabilities):
            raise ValueError("ambiguous typed agent capability catalog")
        self._deployment = deployment
        if any(
            deployment.lookup(item.binding.kind, item.binding.binding_id) != item.binding
            for item in capabilities
        ):
            raise ValueError("agent capability differs from the server deployment catalog")
        self.validator = agent_decision_validator()
        self.semantic_validator = acceptance_decision_validator()
        self.native_argument_validator = native_argument_decision_validator()

    def validator_for(
        self, reference: OutputContractReference
    ) -> (
        StructuredOutputValidator[AgentDecision]
        | StructuredOutputValidator[AcceptanceAgentDecisionV2]
        | NativeArgumentDecisionValidator
    ):
        if reference == self.validator.contract:
            return self.validator
        if reference == self.semantic_validator.contract:
            return self.semantic_validator
        if reference == self.native_argument_validator.contract:
            return self.native_argument_validator
        raise AgentDecisionError("agent.context_mismatch")

    def with_native(self, native: NativeModelExecutionVerifier) -> AgentDecisionChecker:
        """Isolate native proof while retaining this runtime's compiled contracts.

        Validators and the packaged catalog contain no authorization or source-read
        results. Every check still reads current sources and invokes the new verifier.
        """
        capabilities = tuple(self._contracts.values())
        entries = {(item.binding.kind, item.binding.binding_id): item for item in capabilities}
        if len(entries) != len(capabilities):
            raise ValueError("ambiguous typed agent capability catalog")
        if any(
            self._deployment.lookup(item.binding.kind, item.binding.binding_id) != item.binding
            for item in capabilities
        ):
            raise ValueError("agent capability differs from the server deployment catalog")
        result = copy(self)
        result._contracts = MappingProxyType(entries)
        result._native = native
        return result

    @property
    def capabilities_checksum(self) -> str:
        """Bind effect/count declarations as well as types and implementation identities."""
        return payload_checksum(
            [
                {
                    "kind": item.binding.kind.value,
                    "binding_id": item.binding.binding_id,
                    "implementation_digest": item.binding.implementation_digest,
                    "input_schema_checksum": item.binding.input_schema_checksum,
                    "output_schema_checksum": item.binding.output_schema_checksum,
                    "effect": item.effect,
                    "tool_operations": item.tool_operations,
                }
                for _key, item in sorted(self._contracts.items())
            ]
        )

    async def check(
        self,
        *,
        subject: AuthorizationSubject,
        binding: ModelExecutionBinding,
        request: ModelCallRequest,
        release: AssembledReleaseSnapshot,
        response: bytes,
        requirements: SourceObservationRequirements | None = None,
    ) -> CheckedAgentDecision:
        # A JSON field such as approved/active/authorization_allowed cannot satisfy this check.
        await self._native.verify(binding, request)
        result = await self._check_sources(
            subject=subject,
            request=request,
            release=release,
            response=response,
            historical=False,
            requirements=requirements,
        )
        await self._native.verify(binding, request)
        return result

    async def recheck_for_evaluation(
        self,
        *,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
        release: AssembledReleaseSnapshot,
        response: bytes,
        requirements: SourceObservationRequirements | None = None,
    ) -> HistoricalAgentDecisionCheck:
        """Use the current reader's rights and original immutable versions, not a live lease.

        The caller must prove the closed native chain, original request and response bytes.
        Re-read every source after I/O; a historical executor is never impersonated.
        Current object activation is execution eligibility, not historical content identity.
        """
        result = await self._check_sources(
            subject=subject,
            request=request,
            release=release,
            response=response,
            historical=True,
            requirements=requirements,
        )
        current = await self._check_sources(
            subject=subject,
            request=request,
            release=release,
            response=response,
            historical=True,
            requirements=requirements,
        )
        if current != result:
            raise AgentDecisionError("agent.sources_changed")
        return HistoricalAgentDecisionCheck(
            result.proposal,
            result.response_checksum,
            result.requires_approval,
            result.planned_tool_operations,
            result.steps,
        )

    async def _check_sources(
        self,
        *,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
        release: AssembledReleaseSnapshot,
        response: bytes,
        historical: bool,
        requirements: SourceObservationRequirements | None = None,
    ) -> CheckedAgentDecision:
        parsed = self.validator_for(request.output_contract).validate(response)
        proposal = parsed.value
        role = match_platform_position_template(
            release.content.responsibilities,
            release.content.prohibited_goals,
            release.content.escalation_rules,
        )
        if isinstance(proposal, AcceptanceAgentDecisionV2) and (
            role is None
            or proposal.semantics.catalog_checksum
            != acceptance_semantic_catalog_checksum(version=role.version)
        ):
            raise AgentDecisionError("agent.semantic_catalog_mismatch")
        c, pin = request.context, request.context.release
        if (
            request.output_contract != parsed.contract
            or proposal.identity != decision_identity(request)
            or subject.tenant_id != c.scope.tenant_id
            or (not historical and subject.principal_id != c.actor_principal_id)
            or payload_checksum(release.model_dump(mode="json")) != pin.checksum
            or (release.scope, release.release_version) != (pin.scope, pin.version)
            or (release.scope.tenant_id, release.scope.organization_id)
            != (c.scope.tenant_id, c.scope.organization_id)
            or proposal.position_reference != release.content.position
            or release.content.model_policy != request.policy
        ):
            raise AgentDecisionError("agent.context_mismatch")
        policy_ref = release.content.autonomy_policy
        assert policy_ref is not None  # Guaranteed by the frozen assembled-release contract.
        policy = await self._policies.get_version(
            subject, AssetKind.AUTONOMY_POLICY, policy_ref.object_id, policy_ref.version
        )
        p = policy.snapshot
        if (p.scope, p.object_id, p.version, policy.checksum) != (
            policy_ref.scope,
            policy_ref.object_id,
            policy_ref.version,
            policy_ref.checksum,
        ) or not isinstance(p.definition, AutonomyPolicyDefinition):
            raise AgentDecisionError("agent.policy_mismatch")
        autonomy = p.definition
        steps = {step.step_key: step for step in proposal.plan}
        if len(steps) != len(proposal.plan) or len(steps) > autonomy.max_steps:
            raise AgentDecisionError("agent.step_limit_or_duplicate")
        ancestors: dict[str, set[str]] = {}

        def visit(key: str, active: frozenset[str] = frozenset()) -> set[str]:
            if key not in steps or key in active:
                raise AgentDecisionError("agent.plan_cycle_or_missing_dependency")
            if key not in ancestors:
                values = set(steps[key].depends_on)
                for parent in steps[key].depends_on:
                    values |= visit(parent, active | {key})
                ancestors[key] = values
            return ancestors[key]

        for key in steps:
            visit(key)
        if len({a.step_key for a in proposal.proposed_actions}) != len(
            proposal.proposed_actions
        ) or any(a.step_key not in steps for a in proposal.proposed_actions):
            raise AgentDecisionError("agent.action_not_in_plan")
        allowed = {node.descriptor.reference: node for node in release.dependency_manifest.nodes}
        if proposal.selected_skill is not None and proposal.selected_skill not in {
            dep.reference for dep in release.content.skills
        }:
            raise AgentDecisionError("agent.skill_not_in_release")
        if proposal.plan and (
            proposal.selected_skill is None
            or not any(step.capability == proposal.selected_skill for step in proposal.plan)
        ):
            raise AgentDecisionError("agent.selected_skill_not_planned")
        contracts: dict[str, AgentCapabilityContract] = {}
        governance: dict[str, tuple[tuple[RegistryGovernance, str], ...]] = {}
        loaded: dict[AssetVersionContract, tuple[tuple[RegistryGovernance, str], ...]] = {}
        direct = {d.reference for d in (*release.content.skills, *release.content.tools)}
        for key, step in steps.items():
            if (
                role is not None
                and role.version in (2, 3, 4, 5, 6)
                and step.capability not in direct
            ):
                raise AgentDecisionError("agent.capability_not_directly_assembled")
            node = allowed.get(step.capability)
            if node is None:
                raise AgentDecisionError("agent.capability_not_in_release")
            kind = AssetKind(step.capability.kind)
            contract = self._contracts.get((kind, node.descriptor.binding_id or ""))
            if contract is None:
                raise AgentDecisionError("agent.handler_not_deployed")
            if historical:
                from gridcrew_application.historical_descriptors import historical_contract

                contract = historical_contract(node.descriptor, self._contracts) or contract
            contracts[key] = contract

        def descriptor(value: DependencyContract) -> DependencyDescriptor:
            return DependencyDescriptor(
                asset_reference_from_contract(value.reference),
                value.binding_id,
                value.implementation_digest,
                value.input_schema_checksum,
                value.output_schema_checksum,
            )

        graph = await self._registry.read_graph(
            subject,
            roots=tuple(asset_reference_from_contract(step.capability) for step in steps.values()),
            manifest={
                asset_reference_from_contract(ref): ResolvedDependency(
                    descriptor(node.descriptor),
                    tuple(descriptor(child) for child in node.dependencies),
                )
                for ref, node in allowed.items()
                if AssetKind(ref.kind) in REGISTRY_KINDS
            },
        )

        async def load_capability(
            ref: AssetVersionContract,
        ) -> tuple[tuple[RegistryGovernance, str], ...]:
            if ref in loaded:
                return loaded[ref]
            node = allowed.get(ref)
            if node is None:
                raise AgentDecisionError("agent.capability_not_in_release")
            kind = AssetKind(ref.kind)
            record, version = graph[asset_reference_from_contract(ref)]
            if (
                (not historical and record.status != "active")
                or version.descriptor().to_payload() != node.descriptor.model_dump(mode="json")
                or {d.reference for d in version.definition.dependencies}
                != {asset_reference_from_contract(d.reference) for d in node.dependencies}
            ):
                raise AgentDecisionError("agent.capability_drift_or_disabled")
            archived = None
            if historical:
                from gridcrew_application.historical_descriptors import historical_contract

                archived = historical_contract(node.descriptor, self._contracts)
            if archived is None:
                self._deployment.verify(version.descriptor())
            self._deployment.verify_registration(
                version.definition.binding, version.definition.dependencies
            )
            typed = self._contracts.get((kind, node.descriptor.binding_id or ""))
            if typed is None and kind in {AssetKind.SKILL, AssetKind.TOOL}:
                raise AgentDecisionError("agent.handler_not_deployed")
            # The connector is invoked by its typed governed tool, never directly by Agent.
            required = {"read": "L0", "draft": "L1", "write": "L3"}[
                typed.effect if typed is not None else "read"
            ]
            rules = [
                (RegistryGovernance.model_validate_json(version.definition.details_json), required)
            ]
            for child in node.dependencies:
                rules.extend(await load_capability(child.reference))
            loaded[ref] = tuple(rules)
            return loaded[ref]

        for key, step in steps.items():
            governance[key] = await load_capability(step.capability)
        sources: dict[PayloadReference, ArtifactDownload] = {}

        async def source(ref: PayloadReference) -> ArtifactDownload:
            if ref not in request.input_references:
                raise AgentDecisionError("agent.source_not_in_context")
            if ref not in sources:
                artifact = await self._artifacts.get_artifact(subject, ref.artifact_id)
                if artifact.status != "active" or (
                    artifact.tenant_id,
                    artifact.organization_id,
                    artifact.workspace_id,
                ) != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id):
                    raise AgentDecisionError("agent.source_scope_mismatch")
                versions = await self._artifacts.list_versions(subject, ref.artifact_id)
                if not any(
                    v.version == ref.artifact_version
                    and v.checksum == ref.checksum
                    and v.storage_status == "available"
                    and v.scan_status in {"not_scanned", "clean"}
                    for v in versions
                ):
                    raise AgentDecisionError("agent.source_version_unavailable")
                value = await self._artifacts.download(
                    subject, ref.artifact_id, ref.artifact_version
                )
                if (
                    value.checksum != ref.checksum
                    or len(value.content) != value.size_bytes
                    or value.size_bytes > 65536
                    or hashlib.sha256(value.content).hexdigest() != ref.checksum
                ):
                    raise AgentDecisionError("agent.source_checksum_mismatch")
                sources[ref] = value
            return sources[ref]

        missing: dict[str, set[str]] = {key: set() for key in steps}
        for item in proposal.missing_inputs:
            contract = contracts.get(item.step_key)
            if (
                contract is None
                or item.parameter not in contract.input_type.model_fields
                or item.input_schema_checksum != contract.binding.input_schema_checksum
                or item.parameter in missing[item.step_key]
            ):
                raise AgentDecisionError("agent.missing_input_invalid")
            missing[item.step_key].add(item.parameter)
        checked_steps = []
        approval = False
        operations = 0
        for key, step in steps.items():
            contract, rules = contracts[key], governance[key]
            if any(
                required > min(autonomy.maximum_level, rule.maximum_autonomy)
                for rule, required in rules
            ):
                raise AgentDecisionError("agent.autonomy_exceeded")
            approval |= any(
                required == "L3" or rule.risk_level in {"high", "critical"}
                for rule, required in rules
            )
            operations += contract.tool_operations
            arguments = _object(step.arguments_json)
            deferred = set()
            for ref in step.input_references:
                if ref.parameter in arguments or ref.parameter in missing[key]:
                    raise AgentDecisionError("agent.argument_sources_conflict")
                if isinstance(ref.value, AgentSourceInput):
                    value = await source(ref.value.source)
                    if value.media_type != "application/json":
                        raise AgentDecisionError("agent.source_field_requires_json")
                    arguments[ref.parameter] = _path(decode_json(value.content), ref.value.path)
                else:
                    producer = contracts.get(ref.value.step_key)
                    if producer is None or ref.value.step_key not in ancestors[key]:
                        raise AgentDecisionError("agent.output_not_from_ancestor")
                    if _field_schema(producer.output_type, ref.value.path) != _field_schema(
                        contract.input_type, (ref.parameter,)
                    ):
                        raise AgentDecisionError("agent.output_schema_incompatible")
                    deferred.add(ref.parameter)
            fields = contract.input_type.model_fields
            if set(arguments) - fields.keys() or set(arguments) & missing[key]:
                raise AgentDecisionError("agent.parameters_incomplete_or_extra")
            if any(
                f.is_required()
                and name not in arguments
                and name not in deferred
                and name not in missing[key]
                for name, f in fields.items()
            ):
                # Missing required capability fields are a Schema-shape failure,
                # just like missing required fields in the outer decision. This
                # remains invalid and may use the existing single bounded repair.
                # Unknown fields and conflicting sources above stay non-repairable.
                raise AgentDecisionError("agent.structure.schema_validation")
            referenced_payloads: set[PayloadReference] = set()
            try:
                for name, argument_value in arguments.items():
                    try:
                        typed_value = TypeAdapter(fields[name].rebuild_annotation()).validate_json(
                            _encode(argument_value), strict=True
                        )
                    except ValidationError as error:
                        # UUID syntax in a model literal is a Schema-format
                        # failure. Never repair a value read from a source, and
                        # never turn a valid but unauthorized reference into a
                        # format failure. The model must supply the corrected
                        # literal through the existing one-repair boundary.
                        errors = error.errors()
                        if (
                            name not in {ref.parameter for ref in step.input_references}
                            and errors
                            and all(item["type"] == "uuid_parsing" for item in errors)
                        ):
                            raise AgentDecisionError("agent.structure.schema_validation") from None
                        raise
                    referenced_payloads |= _payload_references(typed_value)
                if not deferred and not missing[key]:
                    contract.input_type.model_validate_json(_encode(arguments), strict=True)
            except ValidationError:
                raise AgentDecisionError("agent.parameters_invalid") from None
            if (
                role is not None
                and role.version in (2, 3, 4, 5, 6)
                and contract.binding.binding_id == PUBLISH
                and (
                    arguments.get("publication_key") != "task." + c.owner_id.hex
                    or type(arguments.get("expected_version")) is not int
                    or arguments["expected_version"] != 0
                )
            ):
                raise AgentDecisionError("agent.publication_proposal_mismatch")
            for reference in referenced_payloads:
                await source(reference)
            checked_steps.append(
                CheckedAgentStep(step, contract, _encode(arguments), tuple(sorted(missing[key])))
            )
        if operations > autonomy.max_tool_operations:
            raise AgentDecisionError("agent.tool_limit")
        if approval and proposal.disposition == "execute":
            raise AgentDecisionError("agent.approval_required")
        evidence_keys = set()
        try:
            for citation in proposal.evidence_references:
                if citation.evidence_key in evidence_keys:
                    raise AgentDecisionError("agent.duplicate_evidence")
                evidence_keys.add(citation.evidence_key)
                value = await source(citation.source)
                if citation.kind == "text_lines":
                    lines = value.content.decode("utf-8", errors="strict").splitlines()
                    if (
                        citation.end_line < citation.start_line
                        or citation.end_line - citation.start_line >= 64
                        or citation.end_line > len(lines)
                        or "\n".join(lines[citation.start_line - 1 : citation.end_line])
                        != citation.quote
                    ):
                        raise AgentDecisionError("agent.quote_mismatch")
                elif value.media_type != "application/json" or _encode(
                    _path(decode_json(value.content), citation.path)
                ) != _encode(decode_json(citation.value_json, max_bytes=4096)):
                    raise AgentDecisionError("agent.claim_value_mismatch")
        except (UnicodeError, JsonShapeError):
            raise AgentDecisionError("agent.source_invalid") from None
        if len({claim.claim_key for claim in proposal.claims}) != len(proposal.claims) or any(
            claim.evidence_key not in evidence_keys for claim in proposal.claims
        ):
            raise AgentDecisionError("agent.claim_without_evidence")
        checked = CheckedAgentDecision(
            proposal,
            parsed.response_checksum,
            tuple(checked_steps),
            approval,
            operations,
            requirements,
        )
        if observation_release(release):
            if requirements is None:
                raise AgentDecisionError("agent.request_observations_unbound")
            try:
                require_planned_observations(requirements, request, checked)
            except ObservationCoverageError:
                raise AgentDecisionError("agent.request_observations_uncovered") from None
        elif requirements is not None:
            raise AgentDecisionError("agent.context_mismatch")
        return checked

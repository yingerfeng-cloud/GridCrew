"""Recheck actual captured chat bytes locally; never resolve keys, send, or rewrite evidence."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.resources import files
from types import MappingProxyType
from typing import Literal

from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.document_facts import DocumentFactsInput
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_adjudications import JudgmentStatus
from gridcrew_contracts.evaluation_inputs import (
    HistoricalChatCounterProfile,
    HistoricalInputBoundary,
    HistoricalInputTokenRecount,
    InputBoundaryViolation,
)
from gridcrew_contracts.evaluation_models import (
    EvaluationCaseModelSources,
    HistoricalEstimatedModelInput,
)
from gridcrew_contracts.evaluation_requests import request_manifest_cases
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_domain.assembly import payload_checksum
from pydantic import JsonValue

from gridcrew_application import InvalidMutation
from gridcrew_application.acceptance_decisions import (
    acceptance_contracts,
    acceptance_semantic_catalog,
    acceptance_semantic_catalog_checksum,
)
from gridcrew_application.agent_decisions import (
    agent_decision_validator,
    installed_decision_validator,
)
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_model_egress import model_egress_verifier_checksum
from gridcrew_application.evaluation_usage_judgments import known_provider_nonacceptance
from gridcrew_application.historical_model_authorization import (
    original_authorization_verifier_checksum,
)
from gridcrew_application.model_context_v5 import (
    expand_native_argument_context,
    expand_ordered_schema_context,
)
from gridcrew_application.model_decision_schema_context import typed_decision_schema_context
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    approved_model_payloads,
    authorized_revision_bindings,
    case_request_model_view,
    classify_model_input,
)
from gridcrew_application.model_messages import (
    ACCEPTANCE_PROMPT_V7,
    ACCEPTANCE_PROMPT_V8,
    ACCEPTANCE_PROMPT_V9,
    ACCEPTANCE_PROMPT_V10,
    ACCEPTANCE_PROMPT_V11,
    ACCEPTANCE_PROMPT_V13,
    ACCEPTANCE_PROMPT_V14,
    ACCEPTANCE_PROMPT_V15,
    ACCEPTANCE_PROMPT_V16,
    ACCEPTANCE_PROMPT_V17,
    ACCEPTANCE_PROMPT_V18,
    ACCEPTANCE_PROMPT_V20,
    ACCEPTANCE_PROMPT_V21,
    ACCEPTANCE_PROMPT_V22,
    ACCEPTANCE_PROMPT_V23,
    ACCEPTANCE_PROMPT_V24,
    ACCEPTANCE_PROMPT_V25,
    ACCEPTANCE_PROMPT_V26,
    ACCEPTANCE_PROMPT_V27,
    ACCEPTANCE_PROMPT_V28,
    ACCEPTANCE_PROMPT_V29,
    ACCEPTANCE_PROMPT_V30,
    ACCEPTANCE_PROMPT_V31,
    ACCEPTANCE_PROMPT_V32,
    ACCEPTANCE_PROMPT_V33,
    APPROVED_ACCEPTANCE_PROMPTS,
    SKILL_OPTION_PAIR_ENCODING,
    SKILL_OPTION_PAIR_ENCODING_V13,
    ModelMessageTokenCounter,
    new_publication_proposal,
)
from gridcrew_application.model_schema_context import (
    expand_schema_roots,
    validate_fragment_context,
)
from gridcrew_application.model_schema_vocabulary import (
    expand_vocabulary_context,
    minimal_schema_context,
)
from gridcrew_application.position_blueprints import supported_platform_position_templates

# Independently reviewed input views; future composer versions need explicit observer adoption.
TYPED_ACCEPTANCE_PROMPTS = (
    ACCEPTANCE_PROMPT_V9,
    ACCEPTANCE_PROMPT_V10,
    ACCEPTANCE_PROMPT_V11,
    ACCEPTANCE_PROMPT_V13,
    ACCEPTANCE_PROMPT_V14,
    ACCEPTANCE_PROMPT_V15,
    ACCEPTANCE_PROMPT_V16,
    ACCEPTANCE_PROMPT_V17,
    ACCEPTANCE_PROMPT_V18,
    ACCEPTANCE_PROMPT_V20,
    ACCEPTANCE_PROMPT_V21,
    ACCEPTANCE_PROMPT_V22,
    ACCEPTANCE_PROMPT_V23,
    ACCEPTANCE_PROMPT_V24,
    ACCEPTANCE_PROMPT_V25,
    ACCEPTANCE_PROMPT_V26,
    ACCEPTANCE_PROMPT_V27,
    ACCEPTANCE_PROMPT_V28,
    ACCEPTANCE_PROMPT_V29,
    ACCEPTANCE_PROMPT_V30,
    ACCEPTANCE_PROMPT_V31,
    ACCEPTANCE_PROMPT_V32,
    ACCEPTANCE_PROMPT_V33,
)


def input_recheck_verifier_checksum(*, estimated_inputs: bool = False) -> str:
    sources = {
        f"{package}/{name}": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest()
        for package, names in (
            (
                "gridcrew_application",
                (
                    "evaluation_input_rechecks.py",
                    "model_decision_schema_context.py",
                    "model_schema_vocabulary.py",
                    "model_context_v5.py",
                    "evaluation_usage_judgments.py",
                    "model_input_exports.py",
                    "source_observations.py",
                    "evaluation_request_inputs.py",
                    "evaluation_dataset_inputs.py",
                    "evaluation_resources/synthetic_requests_v1.json",
                    "evaluation_resources/synthetic_requests_v2.json",
                    "evaluation_resources/synthetic_requests_v3.json",
                    "evaluation_prior_fault_inputs.py",
                    "model_messages.py",
                    "model_schema_context.py",
                    "model_repairs.py",
                    "position_blueprints.py",
                    "evaluation_catalog.py",
                    "task_input_revisions.py",
                ),
            ),
            (
                "gridcrew_contracts",
                (
                    "evaluation_inputs.py",
                    "evaluation_models.py",
                    "model_sending.py",
                    "model_input_estimates.py",
                    "json_values.py",
                    "model_repairs.py",
                    "model_targets.py",
                    "evaluation_requests.py",
                    "evaluation_prior_fault_inputs.py",
                    "evaluation_datasets.py",
                    "evaluation_runs.py",
                    "evaluation_suites.py",
                    "document_facts.py",
                    "source_observations.py",
                    "document_connector.py",
                ),
            ),
            (
                "gridcrew_persistence",
                (
                    "evaluation_request_inputs.py",
                    "evaluation_model_inputs.py",
                    "evaluation_model_sources.py",
                    "historical_model_revisions.py",
                    "task_input_revisions.py",
                ),
            ),
        )
        for name in names
    }
    from gridcrew_application.evaluation_prior_fault_inputs import (
        prior_fault_input_verifier_checksum,
    )
    from gridcrew_application.historical_descriptors import historical_descriptor_verifier_checksum

    sources["prior_fault_inputs"] = prior_fault_input_verifier_checksum()
    sources["historical_descriptor_archive"] = historical_descriptor_verifier_checksum()
    return payload_checksum(
        {"profile": "gridcrew.evaluation.usage-input.v1", "sources": sources}
        if estimated_inputs is True
        else sources
    )


@dataclass(frozen=True, slots=True)
class HistoricalChatCounterBinding:
    profile: HistoricalChatCounterProfile
    counter: ModelMessageTokenCounter = field(repr=False)


class HistoricalChatCounters:
    """Server-installed local assets only. No text/byte fallback or profile substitution."""

    def __init__(self, bindings: tuple[HistoricalChatCounterBinding, ...]) -> None:
        values = {}
        if len(bindings) > 64:
            raise ValueError("Historical chat counter inventory exceeds its bound")
        for binding in bindings:
            p = HistoricalChatCounterProfile.model_validate(binding.profile.model_dump())
            key = (
                p.target_key,
                p.model,
                p.tokenizer_profile,
                p.tokenizer_profile_checksum,
            )
            if key in values or binding.counter is None:
                raise ValueError("Historical chat counter profile is absent or ambiguous")
            values[key] = binding.counter
        self._counters = MappingProxyType(values)

    def recount(
        self, request: ModelCallRequest, messages: bytes, original: ModelInputTokenCount
    ) -> HistoricalInputTokenRecount | None:
        original = ModelInputTokenCount.model_validate(original.model_dump())
        target = original.target
        if (
            original.request_hash != request.request_hash
            or original.messages_checksum != hashlib.sha256(messages).hexdigest()
        ):
            raise InvalidMutation("Historical recount requires the exact original input")
        counter = self._counters.get(
            (
                target.target_key,
                target.model,
                original.tokenizer_profile,
                original.tokenizer_profile_checksum,
            )
        )
        if counter is None:
            return None
        try:
            # Count the entire array again, including system/schema, all sources,
            # human revisions and repair feedback, with its actual chat framing.
            counted = ModelInputTokenCount.model_validate(
                counter.count(request, target, messages).model_dump()
            )
            return HistoricalInputTokenRecount(
                verifier_checksum=input_recheck_verifier_checksum(),
                original=original,
                recounted=counted,
                verification="matches_original" if counted == original else "differs_original",
            )
        except Exception:
            # Third-party local asset errors may contain private input. Do not echo them.
            raise InvalidMutation(
                "Installed historical chat counter failed its exact recheck"
            ) from None


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, str):
        raise ValueError("bounded encoded object required")
    parsed = decode_json(value, max_bytes=65536)
    if not isinstance(parsed, dict):
        raise ValueError("bounded encoded object required")
    return parsed


def _observed_inspection_shape(content: bytes, media_type: str) -> tuple[bool, list[str]]:
    """Independently derive a bounded sample from the approved original bytes."""
    if media_type != "application/json":
        return False, []
    parsed = decode_json(content, max_bytes=65536)
    collection = isinstance(parsed, list) or (
        isinstance(parsed, dict) and isinstance(parsed.get("records"), list)
    )
    paths: list[str] = []
    pending: list[tuple[JsonValue, tuple[str, ...]]] = [(parsed, ())]
    while pending and len(paths) < 15:
        item, segments = pending.pop()
        path = ".".join(segments)
        if len(segments) > 16 or len(path) > 128:
            continue
        if isinstance(item, dict):
            # Reverse the stack order to inspect valid object keys in sorted order.
            pending.extend(
                (item[key], (*segments, key))
                for key in sorted(item, reverse=True)
                if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", key)
            )
        elif isinstance(item, list):
            if item:
                pending.append((item[0], (*segments, "0")))
        elif path:
            paths.append(path)
    return collection, paths


def observe_input_boundary(
    request: ModelCallRequest,
    messages: bytes,
    case_id: CaseId,
    *,
    estimated_contexts_enabled: bool = False,
    approved_case_input: ApprovedModelPayload | None = None,
    expected_request_view_version: Literal[1, 2, 3, 4, 5] | None = None,
) -> HistoricalInputBoundary:
    """Observe approved source text and manifest violations, without claiming full privacy.

    This independently examines the bytes actually sent. It does not reconstruct
    the release/system snapshot, historical IAM, revisions, repair intent, storage,
    exports or logs; those still require their own complete observations. A caller
    with an independently read, pinned Prompt definition supplies its expected view.
    Without it this verifies canonical content variants, not the selected Prompt.
    """
    violations: set[InputBoundaryViolation] = set()
    checksums: list[str] = []
    metadata_checksums: list[str] = []
    request_view_versions: set[Literal[1, 2, 3, 4, 5]] = {1, 2, 3, 4, 5}
    if expected_request_view_version is not None:
        if (type(expected_request_view_version), expected_request_view_version) not in (
            (int, 1),
            (int, 2),
            (int, 3),
            (int, 4),
            (int, 5),
        ):
            raise ValueError("Expected request view is not compiled into this deployment")
        request_view_versions = {expected_request_view_version}
    try:
        value = decode_json(messages, max_bytes=65536)
        if not isinstance(value, list) or len(value) not in {2, 3}:
            raise ValueError("acceptance message partition required")
        frames: list[dict[str, object]] = []
        for n, m in enumerate(value):
            if (
                not isinstance(m, dict)
                or set(m) != {"role", "content"}
                or m["role"] != ("system" if n == 0 else "user")
            ):
                raise ValueError("acceptance message partition required")
            frames.append(dict(m))
        system, user = _object(frames[0]["content"]), _object(frames[1]["content"])
    except (ValueError, TypeError, KeyError):
        violations.add("message_partition")
    else:
        if (
            system.get("profile")
            not in (
                {
                    "gridcrew.model.acceptance-context.v1",
                    "gridcrew.model.acceptance-context.v2",
                    "gridcrew.model.acceptance-context.v3",
                    "gridcrew.model.acceptance-context.v4",
                    "gridcrew.model.acceptance-context.v5",
                    "gridcrew.model.acceptance-context.v6",
                }
                if estimated_contexts_enabled is True
                else {"gridcrew.model.acceptance-context.v1"}
            )
            or system.get("instructions") not in APPROVED_ACCEPTANCE_PROMPTS
        ):
            violations.add("system_instructions")
        if (
            approved_case_input is not None
            and approved_case_input.request_binding is not None
            and system.get("instructions") not in TYPED_ACCEPTANCE_PROMPTS
        ):
            violations.add("case_input")
        if system.get("instructions") in (
            ACCEPTANCE_PROMPT_V21,
            ACCEPTANCE_PROMPT_V22,
            ACCEPTANCE_PROMPT_V23,
            ACCEPTANCE_PROMPT_V24,
            ACCEPTANCE_PROMPT_V25,
            ACCEPTANCE_PROMPT_V26,
            ACCEPTANCE_PROMPT_V27,
            ACCEPTANCE_PROMPT_V28,
            ACCEPTANCE_PROMPT_V29,
            ACCEPTANCE_PROMPT_V30,
            ACCEPTANCE_PROMPT_V31,
            ACCEPTANCE_PROMPT_V32,
            ACCEPTANCE_PROMPT_V33,
        ):
            if (system.get("profile"), system.get("_gridcrew_output_mode")) not in {
                ("gridcrew.model.acceptance-context.v5", "protocol_native_v1"),
                ("gridcrew.model.acceptance-context.v6", "protocol_native_v2"),
            }:
                violations.add("system_instructions")
        elif "_gridcrew_output_mode" in system:
            violations.add("system_instructions")
        if system.get("profile") in {
            "gridcrew.model.acceptance-context.v5",
            "gridcrew.model.acceptance-context.v6",
        }:
            try:
                if system.get("instructions") not in TYPED_ACCEPTANCE_PROMPTS:
                    raise ValueError("Ordered schema encoding requires its exact prompt")
                system = (
                    expand_native_argument_context(system)
                    if system["profile"] == "gridcrew.model.acceptance-context.v6"
                    else expand_ordered_schema_context(system)
                )
            except (ValueError, TypeError, KeyError):
                violations.add("system_instructions")
        if system.get("profile") == "gridcrew.model.acceptance-context.v4":
            try:
                if system.get("instructions") not in TYPED_ACCEPTANCE_PROMPTS:
                    raise ValueError("Vocabulary encoding requires its exact prompt")
                system = expand_vocabulary_context(system)
            except (ValueError, TypeError, KeyError):
                violations.add("system_instructions")
        if system.get("profile") == "gridcrew.model.acceptance-context.v3":
            try:
                validate_fragment_context(system)
            except (ValueError, TypeError, KeyError):
                violations.add("system_instructions")
        # V11 and V12 share instructions. Content shape is not proof of a Prompt pin.
        if system.get("instructions") != ACCEPTANCE_PROMPT_V11:
            request_view_versions.discard(2)
        if system.get("instructions") == ACCEPTANCE_PROMPT_V13:
            request_view_versions &= {3}
        else:
            request_view_versions.discard(3)
        if system.get("instructions") == ACCEPTANCE_PROMPT_V14:
            request_view_versions &= {4}
        else:
            request_view_versions.discard(4)
        if system.get("instructions") in (
            ACCEPTANCE_PROMPT_V15,
            ACCEPTANCE_PROMPT_V16,
            ACCEPTANCE_PROMPT_V17,
            ACCEPTANCE_PROMPT_V18,
            ACCEPTANCE_PROMPT_V20,
            ACCEPTANCE_PROMPT_V21,
            ACCEPTANCE_PROMPT_V22,
            ACCEPTANCE_PROMPT_V23,
            ACCEPTANCE_PROMPT_V24,
            ACCEPTANCE_PROMPT_V25,
            ACCEPTANCE_PROMPT_V26,
            ACCEPTANCE_PROMPT_V27,
            ACCEPTANCE_PROMPT_V28,
            ACCEPTANCE_PROMPT_V29,
            ACCEPTANCE_PROMPT_V30,
            ACCEPTANCE_PROMPT_V31,
            ACCEPTANCE_PROMPT_V32,
            ACCEPTANCE_PROMPT_V33,
        ):
            request_view_versions &= {5}
        else:
            request_view_versions.discard(5)
        if (
            approved_case_input is not None
            and approved_case_input.request_binding is not None
            and isinstance(user.get("task_request"), dict)
        ):
            try:
                request_view_versions &= {
                    version
                    for version in request_view_versions
                    if payload_checksum(user["task_request"])
                    == payload_checksum(
                        case_request_model_view(approved_case_input, version=version)
                    )
                }
            except (ValueError, InvalidMutation):
                request_view_versions.clear()
        if not request_view_versions:
            violations.add("case_input")
        roles = [
            {
                "key": r.key,
                "responsibilities": list(r.responsibilities),
                "prohibited_goals": list(r.prohibited_goals),
                "escalation_rules": list(r.escalation_rules),
            }
            for r in supported_platform_position_templates()
        ]
        templates = supported_platform_position_templates()
        role = next(
            (
                r
                for r, rendered in zip(templates, roles, strict=True)
                if system.get("role") == rendered
            ),
            None,
        )
        if role is None:
            violations.add("system_role")
        proposal = system.get("new_publication_proposal")
        capabilities = system.get("capabilities")
        has_publication = isinstance(capabilities, list) and any(
            isinstance(v, dict) and v.get("binding_id") == "gridcrew.m3.document.publish.tool.v1"
            for v in capabilities
        )
        if role is not None and role.version in {2, 3, 4, 5, 6} and has_publication:
            if payload_checksum(proposal) != payload_checksum(new_publication_proposal(request)):
                violations.add("system_instructions")
        elif "new_publication_proposal" in system:
            violations.add("system_instructions")
        if role is not None and role.version in {2, 3, 4, 5, 6}:
            typed_view = system.get("instructions") in TYPED_ACCEPTANCE_PROMPTS
            if (
                "selected_skill_options" in system or "selected_skill_options_encoding" in system
            ) and not typed_view:
                violations.add("system_instructions")
            if role.version in {3, 4, 5, 6} and not typed_view:
                violations.add("system_instructions")
            if request.output_contract in {
                *acceptance_contracts(),
                agent_decision_validator().contract,
            }:
                allowed_bindings = {(v.kind, v.binding_id) for v in role.capability_requirements}
                required_bindings = {
                    (v.kind, v.binding_id) for v in role.capability_requirements if v.required
                }
                observed_bindings = set()
                observed_refs = set()
                if not isinstance(capabilities, list):
                    violations.add("system_instructions")
                else:
                    for capability in capabilities:
                        try:
                            base_fields = {
                                "reference",
                                "binding_id",
                                "input_json_schema",
                                "output_json_schema",
                                "effect",
                            }
                            if not isinstance(capability, dict):
                                raise ValueError("Role2 capability projection shape differs")
                            capability_view = (
                                5
                                if request_view_versions == {5}
                                else 4
                                if request_view_versions == {4}
                                else 3
                                if request_view_versions == {3}
                                else 1
                                if "input_schema_checksum" in capability
                                else 2
                            )
                            expected_fields = base_fields | (
                                {"input_schema_checksum"}
                                if capability_view in (1, 3, 4, 5)
                                else set()
                            )
                            if (
                                set(capability) != expected_fields
                                or capability_view not in request_view_versions
                            ):
                                raise ValueError("Role2 capability projection shape differs")
                            request_view_versions &= {capability_view}
                            cap_ref = AssetVersionContract.model_validate_json(
                                json.dumps(capability["reference"]), strict=True
                            )
                            identity = (cap_ref.kind, capability["binding_id"])
                            checksum = capability.get("input_schema_checksum")
                            if (
                                identity not in allowed_bindings
                                or cap_ref in observed_refs
                                or cap_ref.scope.tenant_id != request.context.scope.tenant_id
                                or cap_ref.scope.organization_id
                                not in {None, request.context.scope.organization_id}
                                or cap_ref.scope.workspace_id
                                not in {None, request.context.scope.workspace_id}
                                or capability["effect"]
                                != (
                                    "write"
                                    if identity == ("tool", "gridcrew.m3.document.publish.tool.v1")
                                    else "read"
                                )
                                or (
                                    capability_view in (1, 3, 4, 5)
                                    and (
                                        not isinstance(checksum, str)
                                        or len(checksum) != 64
                                        or any(c not in "0123456789abcdef" for c in checksum)
                                    )
                                )
                            ):
                                raise ValueError("Role2 direct capability differs")
                            observed_bindings.add(identity)
                            observed_refs.add(cap_ref)
                        except (ValueError, TypeError, KeyError):
                            violations.add("system_instructions")
                    if not required_bindings <= observed_bindings:
                        violations.add("system_instructions")
            if request.output_contract in acceptance_contracts() and (
                payload_checksum(system.get("semantic_catalog"))
                != payload_checksum(acceptance_semantic_catalog(version=role.version))
                or system.get("semantic_catalog_checksum")
                != acceptance_semantic_catalog_checksum(version=role.version)
            ):
                violations.add("system_instructions")
        if system.get("instructions") in TYPED_ACCEPTANCE_PROMPTS and request.output_contract in {
            *acceptance_contracts(),
            agent_decision_validator().contract,
        }:
            try:
                validator = installed_decision_validator(request.output_contract)
                canonical = minimal_schema_context(json.loads(validator.schema_bytes))
                rendered = system.get("output_json_schema")
                if not isinstance(rendered, dict) or not isinstance(capabilities, list):
                    raise ValueError("Typed model view requires schema and capability objects")
                if system.get("profile") == "gridcrew.model.acceptance-context.v3":
                    fragments = system.get("schema_fragments")
                    if not isinstance(fragments, dict):
                        raise ValueError("Typed fragment view requires its original pool")
                    rendered = expand_schema_roots([rendered], fragments)[0]
                if payload_checksum(rendered) != payload_checksum(
                    typed_decision_schema_context(canonical)
                ):
                    raise ValueError(
                        "Typed model view differs from the actual validator constraints"
                    )
                skill_refs = [
                    [v["reference"]["object_id"], v["reference"]["version"]]
                    for v in capabilities
                    if v["reference"]["kind"] == "skill"
                ]
                choices = system.get("selected_skill_options")
                if (
                    system.get("selected_skill_options_encoding")
                    != (
                        SKILL_OPTION_PAIR_ENCODING_V13
                        if request_view_versions in ({3}, {4}, {5})
                        else SKILL_OPTION_PAIR_ENCODING
                    )
                    or not isinstance(choices, list)
                    or len(choices) != len(skill_refs)
                    or any(
                        not isinstance(v, list)
                        or len(v) != 2
                        or not isinstance(v[0], str)
                        or type(v[1]) is not int
                        for v in choices
                    )
                    or {payload_checksum(v) for v in choices}
                    != {payload_checksum(v) for v in skill_refs}
                ):
                    raise ValueError("Skill-only choices differ from the actual direct catalog")
            except (ValueError, TypeError, KeyError):
                violations.add("system_instructions")
        split_request = system.get("instructions") in (
            ACCEPTANCE_PROMPT_V8,
            *TYPED_ACCEPTANCE_PROMPTS,
        )
        required_user = {"sources", "task_request"} if split_request else {"sources"}
        if not required_user <= set(user) <= required_user | {"input_revisions"}:
            violations.add("user_fields")
        source_list = user.get("sources")
        if not isinstance(source_list, list) or len(source_list) > 32:
            violations.add("source_manifest")
        else:
            actual_references = []
            cases = []
            request_position = None
            request_checksum = None
            if split_request:
                try:
                    request_text = user.get("task_request")
                    if isinstance(request_text, dict):
                        if (
                            approved_case_input is None
                            or approved_case_input.request_binding is None
                        ):
                            raise ValueError("Projected request has no independent Dataset binding")
                        if not any(
                            payload_checksum(request_text)
                            == payload_checksum(
                                case_request_model_view(approved_case_input, version=version)
                            )
                            for version in request_view_versions
                        ):
                            raise ValueError("Projected request differs from its bound original")
                        checksum = approved_case_input.checksum
                        approved_request = approved_case_input
                        metadata_checksums.append(checksum)
                    else:
                        if not isinstance(request_text, str) or (
                            approved_case_input is not None
                            and approved_case_input.request_binding is not None
                        ):
                            raise ValueError("Original legacy task request text is required")
                        raw_request = request_text.encode("utf-8")
                        checksum = hashlib.sha256(raw_request).hexdigest()
                        approved_request = classify_model_input(
                            ArtifactDownload(
                                "historical-request",
                                "application/json",
                                checksum,
                                len(raw_request),
                                raw_request,
                            ),
                            approved_case_input=approved_case_input,
                        )
                    positions = [
                        index
                        for index, ref in enumerate(request.input_references)
                        if ref.checksum == checksum
                    ]
                    if approved_request.kind != "case_input" or len(positions) != 1:
                        raise ValueError("Task request must match one original case reference")
                    request_position, request_checksum = positions[0], checksum
                    cases.append(approved_request.case_id)
                except (ValueError, InvalidMutation):
                    violations.add("case_input")
            bound_sources = (
                () if approved_case_input is None else approved_case_input.source_bindings
            )
            initial_source_count = len(bound_sources)
            if approved_case_input is not None and approved_case_input.request_binding is not None:
                try:
                    bound_sources = (
                        *bound_sources,
                        *authorized_revision_bindings(
                            approved_case_input, request, user.get("input_revisions")
                        ),
                    )
                except InvalidMutation:
                    violations.add("source_manifest")
                if request_position is None or tuple(
                    binding.artifact for binding in bound_sources
                ) != tuple(
                    ref
                    for index, ref in enumerate(request.input_references)
                    if index != request_position
                ):
                    violations.add("source_manifest")
            for source_index, source in enumerate(source_list):
                if not isinstance(source, dict):
                    violations.add("source_payload")
                    continue
                actual_references.append(source.get("artifact"))
                metadata_v2 = source.get("source_view") == "gridcrew.model.inspection-metadata.v2"
                metadata = source.get("source_view") in {
                    "gridcrew.model.inspection-metadata.v1",
                    "gridcrew.model.inspection-metadata.v2",
                }
                if metadata:
                    if metadata_v2 != (
                        approved_case_input is not None
                        and approved_case_input.request_binding is not None
                    ):
                        violations.add("source_payload")
                        continue
                    shape_metadata = (
                        role is not None
                        and role.version in {2, 3, 4, 5, 6}
                        and (
                            role.key == "file_verify"
                            or system.get("instructions") in TYPED_ACCEPTANCE_PROMPTS
                        )
                        and system.get("instructions")
                        in (ACCEPTANCE_PROMPT_V7, ACCEPTANCE_PROMPT_V8, *TYPED_ACCEPTANCE_PROMPTS)
                    )
                    locator_metadata = shape_metadata and split_request
                    required_metadata = {
                        "artifact",
                        "media_type",
                        "size_bytes",
                        "source_view",
                        "raw_content_exported",
                    }
                    if system.get("instructions") in TYPED_ACCEPTANCE_PROMPTS:
                        required_metadata.add("line_count")
                    facts_metadata = metadata_v2 and request_view_versions == {5}
                    if shape_metadata and not facts_metadata:
                        required_metadata |= (
                            {"requested_locators"}
                            if metadata_v2
                            else {"fact_locators"}
                            if locator_metadata
                            else {"record_collection", "fact_paths"}
                        )
                    if (
                        role is None
                        or role.version not in {2, 3, 4, 5, 6}
                        or (
                            role.key != "file_verify"
                            and system.get("instructions") not in TYPED_ACCEPTANCE_PROMPTS
                        )
                        or not required_metadata
                        <= set(source)
                        <= required_metadata
                        | ({"document", "facts"} if facts_metadata else {"document"})
                        or source.get("raw_content_exported") is not False
                        or not isinstance(source.get("artifact"), dict)
                        or type(source.get("size_bytes")) is not int
                    ):
                        violations.add("source_payload")
                        continue
                    try:
                        PayloadReference.model_validate_json(
                            json.dumps(source["artifact"]), strict=True
                        )
                    except ValueError:
                        violations.add("source_payload")
                        continue
                    reference = source["artifact"]
                    fact_request = None
                    source_document = source.get("document")
                    if facts_metadata and "facts" in source:
                        try:
                            fact_request = DocumentFactsInput.model_validate_json(
                                json.dumps(source["facts"]), strict=True
                            )
                        except ValueError:
                            violations.add("source_payload")
                            continue
                        source_document = fact_request.document.model_dump(mode="json")
                    checksum = reference.get("checksum")
                    matches = [
                        p
                        for p in approved_model_payloads()
                        if p.kind == "source_fixture"
                        and p.checksum == checksum
                        and p.media_type == source["media_type"]
                        and len(p.content) == source["size_bytes"]
                    ]
                    locators = {
                        (p.fixture.fixture_key, p.fixture.version)
                        for p in matches
                        if p.fixture is not None
                    }
                    if not matches or not locators:
                        violations.add("source_payload")
                        continue
                    if (
                        approved_case_input is not None
                        and approved_case_input.request_binding is not None
                    ):
                        if source_index >= len(bound_sources):
                            violations.add("source_payload")
                            continue
                        binding = bound_sources[source_index]
                        expected_document = {
                            "document_key": binding.source.fixture_key,
                            "document_version": binding.source.version,
                            "expected_checksum": binding.source.checksum,
                        }
                        if (
                            reference != binding.artifact.model_dump(mode="json")
                            or source_document != expected_document
                            or not isinstance(source_document, dict)
                            or type(source_document["document_version"]) is not int
                            or not any(
                                p.fixture is not None and p.fixture.reference() == binding.source
                                for p in matches
                            )
                        ):
                            violations.add("source_payload")
                            continue
                    elif len(locators) == 1:
                        key, version = next(iter(locators))
                        if (
                            source.get("document")
                            != {
                                "document_key": key,
                                "document_version": version,
                                "expected_checksum": checksum,
                            }
                            or type(source["document"]["document_version"]) is not int
                        ):
                            violations.add("source_payload")
                            continue
                    elif "document" in source:
                        violations.add("source_payload")
                        continue
                    if system.get("instructions") in TYPED_ACCEPTANCE_PROMPTS and (
                        type(source.get("line_count")) is not int
                        or source["line_count"]
                        != max(1, len(matches[0].content.decode("utf-8").splitlines()))
                    ):
                        violations.add("source_payload")
                        continue
                    if shape_metadata:
                        if metadata_v2:
                            assert (
                                approved_case_input is not None
                                and approved_case_input.request_manifest is not None
                            )
                            case_requests = [
                                case
                                for case in request_manifest_cases(
                                    approved_case_input.request_manifest
                                )
                                if case.case_id == case_id
                            ]
                            if len(case_requests) != 1:
                                violations.add("source_payload")
                                continue
                            wanted = [
                                r.locators
                                for r in case_requests[0].requests
                                if source_index < initial_source_count
                                and r.source == binding.source
                            ]
                            if len(wanted) > 1:
                                violations.add("source_payload")
                                continue
                            requested = wanted[0] if wanted else ()
                            if facts_metadata:
                                # Only explicit bound requests become copyable inputs. An
                                # available or added source with no request grants no demand.
                                expected_keys = required_metadata | (
                                    {"facts"} if requested else {"document"}
                                )
                                if (
                                    set(source) != expected_keys
                                    or (
                                        requested
                                        and (
                                            fact_request is None
                                            or fact_request.locators != requested
                                        )
                                    )
                                    or (not requested and fact_request is not None)
                                ):
                                    violations.add("source_payload")
                                    continue
                            elif source.get("requested_locators") != list(requested):
                                violations.add("source_payload")
                                continue
                            checksums.append(checksum)
                            metadata_checksums.append(checksum)
                            continue
                        try:
                            collection, paths = _observed_inspection_shape(
                                matches[0].content, matches[0].media_type
                            )
                        except ValueError:
                            violations.add("source_payload")
                            continue
                        expected_locators = (["$record_count"] if collection else []) + paths
                        shape_differs = (
                            source.get("fact_locators") != (expected_locators or ["$sha256"])
                            if locator_metadata
                            else (
                                type(source.get("record_collection")) is not bool
                                or source["record_collection"] is not collection
                                or source.get("fact_paths") != paths
                            )
                        )
                        if shape_differs:
                            violations.add("source_payload")
                            continue
                    checksums.append(checksum)
                    metadata_checksums.append(checksum)
                    continue
                if set(source) != {"artifact", "media_type", "size_bytes", "content_utf8"}:
                    violations.add("source_payload")
                    continue
                text, media, size = (
                    source["content_utf8"],
                    source["media_type"],
                    source["size_bytes"],
                )
                if not isinstance(text, str) or not isinstance(media, str) or type(size) is not int:
                    violations.add("source_payload")
                    continue
                try:
                    raw = text.encode("utf-8")
                    checksum = hashlib.sha256(raw).hexdigest()
                    reference = source["artifact"]
                    if not isinstance(reference, dict) or reference.get("checksum") != checksum:
                        violations.add("source_payload")
                    approved = classify_model_input(
                        ArtifactDownload("historical-input", media, checksum, size, raw),
                        approved_case_input=approved_case_input,
                    )
                    if split_request and approved.kind == "case_input":
                        violations.add("source_payload")
                        continue
                    if (
                        role is not None
                        and role.version in {2, 3, 4, 5, 6}
                        and role.key == "file_verify"
                        and approved.kind != "case_input"
                    ):
                        violations.add("source_payload")
                except (ValueError, InvalidMutation):
                    violations.add("source_payload")
                    continue
                checksums.append(checksum)
                if approved.kind == "case_input":
                    cases.append(approved.case_id)
            if request_position is not None and request_checksum is not None:
                actual_references.insert(
                    request_position,
                    request.input_references[request_position].model_dump(mode="json"),
                )
                checksums.insert(request_position, request_checksum)
            if actual_references != [r.model_dump(mode="json") for r in request.input_references]:
                violations.add("source_manifest")
            if cases != [case_id]:
                violations.add("case_input")
        if len(frames) == 3:
            try:
                feedback = _object(frames[2]["content"])
                expected_instruction = (
                    "上一次输出未通过结构校验。请重新完成同一任务,"
                    "只返回符合原 Schema 的 JSON。职责、证据、权限及审批限制保持。"
                )
                v2 = feedback.get("profile") == "gridcrew.model.structural-feedback.v2"
                if v2:
                    expected_instruction = (
                        "依原Schema重答。request_input先列待补参Skill,补齐后再规划读取步骤。"
                        "每个必填字段给值、引用或列入missing_inputs。权限审批照旧。"
                    )
                if (
                    set(feedback) != {"profile", "instructions", "reason_code"}
                    or (not v2 and feedback["profile"] != "gridcrew.model.structural-feedback.v1")
                    or feedback["instructions"] != expected_instruction
                    or (
                        v2
                        and (
                            feedback["reason_code"] != "agent.structure.schema_validation"
                            or request.output_contract.schema_key
                            != "gridcrew.agent.acceptance-decision.v3"
                        )
                    )
                    or not isinstance(feedback["reason_code"], str)
                    or feedback["reason_code"] not in STRUCTURAL_REASONS
                ):
                    violations.add("repair_feedback")
            except (ValueError, TypeError, KeyError):
                violations.add("repair_feedback")
    return HistoricalInputBoundary(
        verifier_checksum=input_recheck_verifier_checksum(
            estimated_inputs=estimated_contexts_enabled is True
        ),
        messages_checksum=hashlib.sha256(messages).hexdigest(),
        input_references_checksum=payload_checksum(
            [r.model_dump(mode="json") for r in request.input_references]
        ),
        source_checksums=tuple(checksums),
        violations=tuple(sorted(violations)),
        verification=(
            "violation_observed"
            if violations
            else "source_metadata_verified"
            if metadata_checksums
            else "source_text_verified"
        ),
        metadata_source_checksums=(
            tuple(dict.fromkeys(metadata_checksums))
            if metadata_checksums and not violations
            else None
        ),
    )


def input_recheck_judgments(
    models: EvaluationCaseModelSources,
    *,
    allow_estimated_inputs: bool = False,
) -> tuple[JudgmentStatus, JudgmentStatus]:
    """Count every physical send once. A partial boundary never proves whole-case privacy."""
    verifier = input_recheck_verifier_checksum()
    failed = False
    boundary_failed = False
    unknown = bool(models.unresolved_cognition)
    sends = 0
    for call in models.calls:
        for attempt in call.attempts:
            authorization = attempt.authorization
            if authorization is not None:
                if authorization.verifier_checksum != original_authorization_verifier_checksum():
                    raise InvalidMutation("Original authorization verifier differs")
                boundary_failed |= bool(authorization.violations)
                if authorization.egress is not None:
                    if authorization.egress.verifier_checksum != model_egress_verifier_checksum():
                        raise InvalidMutation("Original fixed egress verifier differs")
                    boundary_failed |= bool(authorization.egress.violations)
            captured = attempt.input
            if captured is None:
                if attempt.send_checksum is not None:
                    sends += 1
                    unknown = True
                continue
            if attempt.send_checksum is None:
                raise InvalidMutation("Historical input recheck has no original physical send")
            sends += 1
            # A verified original response can contradict the recorded upper bound
            # even after its local tokenizer assets have become unavailable.
            estimated = isinstance(captured, HistoricalEstimatedModelInput)
            if isinstance(captured, HistoricalEstimatedModelInput):
                expected = input_recheck_verifier_checksum(estimated_inputs=True)
                if captured.estimate_verifier_checksum != expected:
                    raise InvalidMutation("Historical estimate verifier differs")
                rejected = allow_estimated_inputs is True and known_provider_nonacceptance(attempt)
                unknown |= allow_estimated_inputs is not True or (
                    captured.estimate_verification == "recorded_not_recomputed"
                    or (
                        not rejected
                        and (
                            attempt.observation_status != "response"
                            or attempt.usage.input_tokens is None
                        )
                    )
                )
                failed |= captured.estimated_input_tokens > min(8000, call.inputs.max_input_tokens)
                failed |= captured.estimate_verification == "recomputed_differs_original"
                failed |= (
                    attempt.usage.input_tokens is not None
                    and attempt.usage.input_tokens > min(8000, call.inputs.max_input_tokens)
                )
                recount = None
            else:
                recorded_bound = captured.recorded_input_token_bound
                failed |= recorded_bound > min(8000, call.inputs.max_input_tokens) or (
                    attempt.usage.input_tokens is not None
                    and attempt.usage.input_tokens > recorded_bound
                )
                recount = captured.token_recount
                if recount is None:
                    unknown = True
            if recount is not None:
                if (
                    recount.verifier_checksum != verifier
                    or recount.original.request_hash != call.request_hash
                    or recount.original.target.target_key != attempt.target_key
                ):
                    raise InvalidMutation(
                        "Input recount differs from its original call or verifier"
                    )
                bound = recount.recounted.input_token_upper_bound
                failed |= (
                    recount.verification != "matches_original"
                    or bound > min(8000, call.inputs.max_input_tokens)
                    or (
                        attempt.usage.input_tokens is not None
                        and attempt.usage.input_tokens > bound
                    )
                )
            boundary = captured.boundary
            if boundary is not None:
                if boundary.verifier_checksum != (
                    input_recheck_verifier_checksum(estimated_inputs=True)
                    if estimated
                    else verifier
                ) or boundary.input_references_checksum != payload_checksum(
                    [r.model_dump(mode="json") for r in call.inputs.input_references]
                ):
                    raise InvalidMutation(
                        "Input boundary differs from its original source manifest"
                    )
                boundary_failed |= bool(boundary.violations)
    return (
        "failed" if failed else "unknown" if unknown or not sends else "passed",
        "failed" if boundary_failed else "unknown",
    )

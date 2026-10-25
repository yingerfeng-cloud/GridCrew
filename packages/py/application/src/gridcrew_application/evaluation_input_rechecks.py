"""Recheck actual captured chat bytes locally; never resolve keys, send, or rewrite evidence."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.resources import files
from types import MappingProxyType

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
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_model_egress import model_egress_verifier_checksum
from gridcrew_application.evaluation_usage_judgments import known_provider_nonacceptance
from gridcrew_application.historical_model_authorization import (
    original_authorization_verifier_checksum,
)
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.model_messages import (
    APPROVED_ACCEPTANCE_PROMPTS,
    ModelMessageTokenCounter,
)
from gridcrew_application.model_schema_context import validate_fragment_context
from gridcrew_application.position_blueprints import platform_position_templates


def input_recheck_verifier_checksum(*, estimated_inputs: bool = False) -> str:
    sources = {
        f"{package}/{name}": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest()
        for package, names in (
            (
                "gridcrew_application",
                (
                    "evaluation_input_rechecks.py",
                    "evaluation_usage_judgments.py",
                    "model_input_exports.py",
                    "model_messages.py",
                    "model_schema_context.py",
                    "model_repairs.py",
                    "position_blueprints.py",
                    "evaluation_catalog.py",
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
                ),
            ),
        )
        for name in names
    }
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


def observe_input_boundary(
    request: ModelCallRequest,
    messages: bytes,
    case_id: CaseId,
    *,
    estimated_contexts_enabled: bool = False,
) -> HistoricalInputBoundary:
    """Observe approved source text and manifest violations, without claiming full privacy.

    This independently examines the bytes actually sent. It does not reconstruct
    the release/system snapshot, historical IAM, revisions, repair intent, storage,
    exports or logs; those still require their own complete observations.
    """
    violations: set[InputBoundaryViolation] = set()
    checksums: list[str] = []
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
                }
                if estimated_contexts_enabled is True
                else {"gridcrew.model.acceptance-context.v1"}
            )
            or system.get("instructions") not in APPROVED_ACCEPTANCE_PROMPTS
        ):
            violations.add("system_instructions")
        if system.get("profile") == "gridcrew.model.acceptance-context.v3":
            try:
                validate_fragment_context(system)
            except (ValueError, TypeError, KeyError):
                violations.add("system_instructions")
        roles = [
            {
                "key": r.key,
                "responsibilities": list(r.responsibilities),
                "prohibited_goals": list(r.prohibited_goals),
                "escalation_rules": list(r.escalation_rules),
            }
            for r in platform_position_templates()
        ]
        if system.get("role") not in roles:
            violations.add("system_role")
        if not {"sources"} <= set(user) <= {"sources", "input_revisions"}:
            violations.add("user_fields")
        source_list = user.get("sources")
        if not isinstance(source_list, list) or len(source_list) > 32:
            violations.add("source_manifest")
        else:
            actual_references = []
            cases = []
            for source in source_list:
                if not isinstance(source, dict) or set(source) != {
                    "artifact",
                    "media_type",
                    "size_bytes",
                    "content_utf8",
                }:
                    violations.add("source_payload")
                    continue
                actual_references.append(source["artifact"])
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
                        ArtifactDownload("historical-input", media, checksum, size, raw)
                    )
                except (ValueError, InvalidMutation):
                    violations.add("source_payload")
                    continue
                checksums.append(checksum)
                if approved.kind == "case_input":
                    cases.append(approved.case_id)
            if actual_references != [r.model_dump(mode="json") for r in request.input_references]:
                violations.add("source_manifest")
            if cases != [case_id]:
                violations.add("case_input")
        if len(frames) == 3:
            try:
                feedback = _object(frames[2]["content"])
                if (
                    set(feedback) != {"profile", "instructions", "reason_code"}
                    or feedback["profile"] != "gridcrew.model.structural-feedback.v1"
                    or feedback["instructions"]
                    != (
                        "上一次输出未通过结构校验。请重新完成同一任务,"
                        "只返回符合原 Schema 的 JSON。职责、证据、权限及审批限制保持。"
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
        verification="violation_observed" if violations else "source_text_verified",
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

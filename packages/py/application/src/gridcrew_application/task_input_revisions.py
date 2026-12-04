"""Current, bounded human input facts for cognition; never a decision or execution permit."""

import json
from dataclasses import dataclass, field
from functools import lru_cache
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_handoff_values import (
    TaskAgentHandoffInputSchema,
    TaskAgentHandoffInputValues,
)
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_contracts.task_agent_review_values import (
    TaskAgentReviewInputSchema,
    TaskAgentReviewInputValues,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.agent_handoff_context import (
    approved_handoff_context,
    handoff_context_checksum,
)
from gridcrew_application.agent_review_feedback import approved_review_feedback
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_call_identity import model_request_hash

TaskInputSchema = (
    TaskAgentInputRequestSchema | TaskAgentReviewInputSchema | TaskAgentHandoffInputSchema
)
TaskInputValues = TaskAgentInputValues | TaskAgentReviewInputValues | TaskAgentHandoffInputValues


def task_agent_revision_digest(
    task_id: UUID,
    input_round: int,
    schema: TaskInputSchema,
    values: TaskInputValues,
) -> str:
    if isinstance(schema, TaskAgentHandoffInputSchema) != isinstance(
        values, TaskAgentHandoffInputValues
    ):
        raise InvalidMutation("Handoff input schema and accepted values differ")
    if isinstance(schema, TaskAgentReviewInputSchema) != isinstance(
        values, TaskAgentReviewInputValues
    ):
        raise InvalidMutation("Input schema and accepted value profiles differ")
    return payload_checksum(
        {
            "schema_version": 4
            if isinstance(values, TaskAgentHandoffInputValues)
            else values.schema_version,
            "task_id": str(task_id),
            "round": input_round,
            "revision": 1,
            "baseline_input_digest": schema.baseline_input_digest,
            "values": values.model_dump(mode="json"),
            "input_request_checksum": payload_checksum(schema.model_dump(mode="json")),
        }
    )


@dataclass(frozen=True, slots=True)
class TaskModelInputRevision:
    revision_id: UUID
    request_id: UUID
    input_round: int
    input_digest: str
    schema: TaskInputSchema
    values: TaskInputValues = field(repr=False)
    review_text: str | None = field(default=None, repr=False)
    submitted_by: UUID | None = None


@dataclass(frozen=True, slots=True)
class TaskModelInputRevisions:
    """Transient facts, bound to the complete request and exact current context."""

    request_hash: str
    context_checksum: str
    revisions: tuple[TaskModelInputRevision, ...] = field(repr=False)
    accepted_artifacts: tuple[PayloadReference, ...] = field(default=(), repr=False)

    def payload(self, request: ModelCallInputs | ModelCallRequest) -> dict[str, object]:
        c = request.context
        if (
            c.owner_type != "task"
            or not 2 <= c.input_revision <= 7
            or len(self.revisions) != c.input_revision - 1
            or self.request_hash != model_request_hash(request)
            or self.context_checksum != payload_checksum(c.model_dump(mode="json"))
        ):
            raise InvalidMutation("Input revisions differ from the exact cognition request")
        items: list[dict[str, object]] = []
        previous = None
        identities: set[UUID] = set()
        for number, revision in enumerate(self.revisions, 1):
            schema, values = parse_agent_input_revision(
                revision.schema.model_dump(), revision.values.model_dump()
            )
            if (
                revision.input_round != number
                or not revision.revision_id.int
                or not revision.request_id.int
                or revision.revision_id in identities
                or revision.request_id in identities
                or schema.scope != c.scope
                or schema.task_id != c.owner_id
                or schema.release != c.release
                or schema.input_revision != number
                or (previous is not None and schema.baseline_input_digest != previous)
                or revision.input_digest
                != task_agent_revision_digest(c.owner_id, number, schema, values)
            ):
                raise InvalidMutation("Input revision chain or checked field set differs")
            identities.update((revision.revision_id, revision.request_id))
            previous = revision.input_digest
            if isinstance(schema, TaskAgentHandoffInputSchema):
                if (
                    not isinstance(values, TaskAgentHandoffInputValues)
                    or revision.review_text is not None
                ):
                    raise InvalidMutation("Handoff values cannot replace approval feedback")
                context = approved_handoff_context(values.review_context)
                items.append(
                    {
                        "revision_id": str(revision.revision_id),
                        "request_id": str(revision.request_id),
                        "round": number,
                        "input_digest": revision.input_digest,
                        "request_checksum": payload_checksum(schema.model_dump(mode="json")),
                        "handoff_context": {
                            "action": "replan",
                            "source_preparation_operation_id": str(schema.preparation_operation_id),
                            "source_decision_evidence_id": str(schema.source_decision.evidence_id),
                            "source_decision_checksum": schema.source_decision.evidence_checksum,
                            "context_checksum": handoff_context_checksum(context),
                            "text": context,
                        },
                    }
                )
                continue
            if isinstance(schema, TaskAgentReviewInputSchema):
                if (
                    not isinstance(values, TaskAgentReviewInputValues)
                    or (revision.request_id, revision.revision_id)
                    != (schema.request_id, schema.revision_id)
                    or (values.source_command_id, values.reason_checksum)
                    != (schema.origin.command_id, schema.origin.reason_checksum)
                ):
                    raise InvalidMutation("Review input differs from its original human command")
                feedback = approved_review_feedback(revision.review_text, values.reason_checksum)
                items.append(
                    {
                        "revision_id": str(revision.revision_id),
                        "request_id": str(revision.request_id),
                        "round": number,
                        "input_digest": revision.input_digest,
                        "request_checksum": payload_checksum(schema.model_dump(mode="json")),
                        "review_feedback": {
                            "source_command_id": str(values.source_command_id),
                            "approval_id": str(schema.origin.approval_id),
                            "subject_digest": schema.origin.subject_digest,
                            "decision": "changes_requested",
                            "reason_checksum": values.reason_checksum,
                            "text": feedback,
                        },
                    }
                )
                continue
            if (
                not isinstance(values, TaskAgentInputValues)
                or revision.review_text is not None
                or {(v.step_key, v.parameter) for v in values.fields}
                != {(v.step_key, v.parameter) for v in schema.requirements}
            ):
                raise InvalidMutation("Input revision checked field set differs")
            fields = []
            for value in values.fields:
                parsed = decode_json(value.value_json, max_bytes=4096, max_depth=8, max_nodes=256)
                _require_synthetic_value(parsed, request.input_references)
                fields.append(
                    {"step_key": value.step_key, "parameter": value.parameter, "value": parsed}
                )
            items.append(
                {
                    "revision_id": str(revision.revision_id),
                    "request_id": str(revision.request_id),
                    "round": number,
                    "input_digest": revision.input_digest,
                    "request_checksum": payload_checksum(schema.model_dump(mode="json")),
                    "fields": fields,
                }
            )
        if previous != c.input_digest:
            raise InvalidMutation("Cognition does not bind the latest input digest")
        payload: dict[str, object] = {
            "profile": "gridcrew.task.agent.input-revisions.v1",
            "revisions": items,
        }
        try:
            decode_json(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                max_bytes=32768,
                max_depth=16,
                max_nodes=4096,
            )
        except ValueError:
            raise InvalidMutation(
                "Combined input revisions exceed their bounded envelope"
            ) from None
        return payload


def parse_agent_input_revision(
    schema_body: object, values_body: object
) -> (
    tuple[TaskAgentInputRequestSchema, TaskAgentInputValues]
    | tuple[TaskAgentReviewInputSchema, TaskAgentReviewInputValues]
    | tuple[TaskAgentHandoffInputSchema, TaskAgentHandoffInputValues]
):
    if (
        isinstance(schema_body, dict)
        and schema_body.get("profile") == "gridcrew.task.agent.handoff-input.v1"
    ):
        return TaskAgentHandoffInputSchema.model_validate(
            schema_body
        ), TaskAgentHandoffInputValues.model_validate(values_body)
    if (
        isinstance(schema_body, dict)
        and schema_body.get("profile") == "gridcrew.task.agent.review-input.v1"
    ):
        return (
            TaskAgentReviewInputSchema.model_validate(schema_body),
            TaskAgentReviewInputValues.model_validate(values_body),
        )
    return (
        TaskAgentInputRequestSchema.model_validate(schema_body),
        TaskAgentInputValues.model_validate(values_body),
    )


def require_revision_context(
    request: ModelCallInputs | ModelCallRequest, revisions: TaskModelInputRevisions | None
) -> dict[str, object] | None:
    if request.context.input_revision == 1:
        if revisions is not None:
            raise InvalidMutation("Initial cognition cannot consume revised input facts")
        return None
    if revisions is None:
        raise InvalidMutation("Revised cognition requires its current checked input facts")
    return revisions.payload(request)


def _literal(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@lru_cache(maxsize=1)
def _synthetic_literals() -> frozenset[str]:
    """Only actual preset inputs and source metadata, never expected routes or scores."""
    preset = evaluation_preset()
    values = {_literal(None), _literal(True), _literal(False)}

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        else:
            values.add(_literal(value))

    for case in preset.cases:
        collect(json.loads(case.input_parameters_json))
    for fixture in preset.fixtures:
        for value in (
            fixture.fixture_key,
            fixture.version,
            fixture.checksum,
            fixture.media_type,
            len(fixture.content_utf8.encode("utf-8")),
        ):
            collect(value)
        for number in range(1, len(fixture.content_utf8.splitlines()) + 1):
            collect(number)
    return frozenset(values)


def _require_synthetic_value(value: object, references: tuple[PayloadReference, ...]) -> None:
    if isinstance(value, dict):
        if set(value) == {"artifact_id", "artifact_version", "checksum"}:
            try:
                ref = PayloadReference.model_validate(value)
            except ValueError:
                raise InvalidMutation("Revised input Artifact reference is invalid") from None
            if ref not in references:
                raise InvalidMutation("Revised input Artifact needs its own current export proof")
            return
        if not set(value) <= {"document_key", "document_version", "expected_checksum"}:
            raise InvalidMutation("Input value is outside the packaged synthetic field vocabulary")
        for item in value.values():
            _require_synthetic_value(item, references)
    elif isinstance(value, list):
        for item in value:
            _require_synthetic_value(item, references)
    elif _literal(value) not in _synthetic_literals():
        raise InvalidMutation("Input value is outside approved synthetic acceptance data")

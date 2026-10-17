"""Current, bounded human input facts for cognition; never a decision or execution permit."""

import json
from dataclasses import dataclass, field
from functools import lru_cache
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_call_identity import model_request_hash


def task_agent_revision_digest(
    task_id: UUID,
    input_round: int,
    schema: TaskAgentInputRequestSchema,
    values: TaskAgentInputValues,
) -> str:
    return payload_checksum(
        {
            "schema_version": 2,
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
    schema: TaskAgentInputRequestSchema
    values: TaskAgentInputValues = field(repr=False)


@dataclass(frozen=True, slots=True)
class TaskModelInputRevisions:
    """Transient facts, bound to the complete request and exact current context."""

    request_hash: str
    context_checksum: str
    revisions: tuple[TaskModelInputRevision, ...] = field(repr=False)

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
            schema = TaskAgentInputRequestSchema.model_validate(revision.schema.model_dump())
            values = TaskAgentInputValues.model_validate(revision.values.model_dump())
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
                or {(v.step_key, v.parameter) for v in values.fields}
                != {(v.step_key, v.parameter) for v in schema.requirements}
                or revision.input_digest
                != task_agent_revision_digest(c.owner_id, number, schema, values)
            ):
                raise InvalidMutation("Input revision chain or checked field set differs")
            identities.update((revision.revision_id, revision.request_id))
            previous = revision.input_digest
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

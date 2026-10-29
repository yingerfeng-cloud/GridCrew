"""Private Document Tool send witnesses; historical observations never grant permission."""

import json
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract
from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationCheck,
    CapturedAuthorizationSnapshot,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot

TOOL_AUTHORIZATION_KIND = "tool_send_authorization_v1"
Text = Annotated[str, Field(min_length=1, max_length=256)]


class CapturedToolResource(FrozenContract):
    reference: AssetVersionContract
    owner_principal_id: UUID | None
    status: Text


class ToolAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.document-tool.authorization-envelope.v1"] = (
        "gridcrew.document-tool.authorization-envelope.v1"
    )
    iam: ModelAuthorizationEnvelope = Field(repr=False)
    release: AssembledReleaseSnapshot = Field(repr=False)
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    environment: StoredConnectorEnvironmentSnapshot = Field(repr=False)
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    workspace_status: Text
    release_status: Text
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: Text
    resources: tuple[CapturedToolResource, ...] = Field(min_length=1, max_length=128, repr=False)

    @model_validator(mode="after")
    def bounded_document_sources(self) -> Self:
        if self.iam.egress is not None:
            raise ValueError("Document Tool authorization cannot assert model egress")
        if self.data_scope_policy.kind != "data_scope_policy":
            raise ValueError("Document Tool authorization requires its data scope policy")
        if len(_bounded_bytes(self.iam)) > 524288:
            raise ValueError("Document Tool original IAM exceeds its capture bound")
        raw = _bounded_bytes(self)
        if len(raw) > 1048576:
            raise ValueError("Document Tool authorization exceeds the private witness bound")
        decode_json(raw, max_bytes=1048576, max_depth=40, max_nodes=131072)
        return self


def _bounded_bytes(value: FrozenContract) -> bytes:
    # Assembly's separate 256 KiB decoder limit is intentionally unchanged.
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class DocumentToolIAMV2(FrozenContract):
    """Lossless ordered check positions; the 512 KiB bound is canonical encoded bytes."""

    profile: Literal["gridcrew.document-tool.required-checks.dictionary.v2"] = (
        "gridcrew.document-tool.required-checks.dictionary.v2"
    )
    evaluator_checksum: Checksum
    snapshots: dict[str, CapturedAuthorizationSnapshot] = Field(
        min_length=1, max_length=256, repr=False
    )
    check_table: tuple[CapturedAuthorizationCheck, ...] = Field(
        min_length=1, max_length=2048, repr=False
    )
    check_order: tuple[Annotated[int, Field(strict=True, ge=0, le=2047)], ...] = Field(
        min_length=1, max_length=2048, repr=False
    )

    @model_validator(mode="after")
    def exact_dictionary(self) -> Self:
        rows = [_bounded_bytes(check) for check in self.check_table]
        if len(set(rows)) != len(rows):
            raise ValueError("Tool IAM dictionary entries must be unique")
        seen: set[int] = set()
        for index in self.check_order:
            if index >= len(rows) or (index not in seen and index != len(seen)):
                raise ValueError("Tool IAM positions must use canonical first occurrence order")
            seen.add(index)
        if len(seen) != len(rows):
            raise ValueError("Tool IAM dictionary must be exactly referenced")
        if set(self.snapshots) != {c.snapshot_checksum for c in self.check_table}:
            raise ValueError("Tool IAM snapshots must be exactly referenced")
        if len(_bounded_bytes(self)) > 524288:
            raise ValueError("Tool IAM encoded bytes exceed 512 KiB")
        return self

    def logical(self) -> ModelAuthorizationEnvelope:
        # At most 2048 references to already validated immutable checks. Never dump
        # the expanded JSON: a small encoded witness can have very large repetition.
        return ModelAuthorizationEnvelope(
            evaluator_checksum=self.evaluator_checksum,
            snapshots=dict(self.snapshots),
            checks=tuple(self.check_table[index] for index in self.check_order),
        )


class ToolAuthorizationEnvelopeV2(FrozenContract):
    profile: Literal["gridcrew.document-tool.authorization-envelope.v2"] = (
        "gridcrew.document-tool.authorization-envelope.v2"
    )
    iam: DocumentToolIAMV2 = Field(repr=False)
    release: AssembledReleaseSnapshot = Field(repr=False)
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    environment: StoredConnectorEnvironmentSnapshot = Field(repr=False)
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    workspace_status: Text
    release_status: Text
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: Text
    resources: tuple[CapturedToolResource, ...] = Field(min_length=1, max_length=128, repr=False)

    @model_validator(mode="after")
    def bounded_document_sources(self) -> Self:
        if self.data_scope_policy.kind != "data_scope_policy":
            raise ValueError("Document Tool authorization requires its data scope policy")
        decode_json(_bounded_bytes(self), max_bytes=1048576, max_depth=40, max_nodes=131072)
        return self


DocumentToolEnvelope = ToolAuthorizationEnvelope | ToolAuthorizationEnvelopeV2


def document_tool_iam(envelope: DocumentToolEnvelope) -> ModelAuthorizationEnvelope:
    return (
        envelope.iam.logical()
        if isinstance(envelope, ToolAuthorizationEnvelopeV2)
        else envelope.iam
    )


def pack_document_tool_iam(
    iam: ModelAuthorizationEnvelope,
) -> ModelAuthorizationEnvelope | DocumentToolIAMV2:
    if iam.egress is not None:
        raise ValueError("Document Tool authorization cannot assert model egress")
    header = {
        "profile": iam.profile,
        "evaluator_checksum": iam.evaluator_checksum,
        "snapshots": {key: value.model_dump(mode="json") for key, value in iam.snapshots.items()},
        "checks": [],
    }
    header_size = len(
        json.dumps(
            header, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    )
    table: list[CapturedAuthorizationCheck] = []
    order: list[int] = []
    intern: dict[bytes, int] = {}
    lengths: list[int] = []
    unique_bytes = header_size
    for check in iam.checks:
        row = _bounded_bytes(check)
        if row not in intern:
            unique_bytes += len(row)
            if unique_bytes > 524288:
                raise ValueError("Tool IAM unique inputs exceed its byte bound")
            intern[row] = len(table)
            table.append(check)
            lengths.append(len(row))
        order.append(intern[row])
    expanded_size = header_size + sum(lengths[index] for index in order) + len(order) - 1
    # Only serialize V1 after its bounded size calculation. Shared File/Model
    # capture helpers and their V1 byte limits are deliberately unchanged.
    if expanded_size <= 524288 and len(iam.model_dump_json().encode()) <= 524288:
        return iam
    return DocumentToolIAMV2(
        evaluator_checksum=iam.evaluator_checksum,
        snapshots=dict(iam.snapshots),
        check_table=tuple(table),
        check_order=tuple(order),
    )


def encode_document_tool_envelope(envelope: DocumentToolEnvelope) -> bytes:
    return (
        _bounded_bytes(envelope)
        if isinstance(envelope, ToolAuthorizationEnvelopeV2)
        else envelope.model_dump_json().encode()
    )


def decode_document_tool_envelope(raw: bytes) -> DocumentToolEnvelope:
    value = decode_json(raw, max_bytes=1048576, max_depth=40, max_nodes=131072)
    if not isinstance(value, dict):
        raise ValueError("Tool witness must be an object")
    if (
        value.get("profile", "gridcrew.document-tool.authorization-envelope.v1")
        == "gridcrew.document-tool.authorization-envelope.v1"
    ):
        return ToolAuthorizationEnvelope.model_validate(value)
    if value.get("profile") == "gridcrew.document-tool.authorization-envelope.v2":
        result = ToolAuthorizationEnvelopeV2.model_validate(value)
        if raw != _bounded_bytes(result):
            raise ValueError("Tool V2 witness must use canonical encoded bytes")
        return result
    raise ValueError("Unknown Document Tool witness profile")


class ToolAuthorizationBinding(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum


class DocumentToolAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.document-tool.send-authorization.v1"] = (
        "gridcrew.document-tool.send-authorization.v1"
    )
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    task_id: UUID
    dispatch_id: UUID
    dispatch_checksum: Checksum
    request_checksum: Checksum
    attempt_id: UUID
    actor_principal_id: UUID
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=2048)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=1048576)]


ToolAuthorizationViolation = Literal[
    "original_decision_differs",
    "original_action_denied",
    "required_action_missing",
    "original_actor_or_scope_differs",
    "original_source_differs",
]


class HistoricalToolAuthorization(FrozenContract):
    dispatch_id: UUID
    document_checksum: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    verifier_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=2048)]
    replayed_check_count: Annotated[int, Field(strict=True, ge=0, le=2048)]
    verification: Literal["original_checks_replayed", "unavailable_evaluator"]
    violations: tuple[ToolAuthorizationViolation, ...] = Field(max_length=5)
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def exact_replay_counts(self) -> Self:
        if (
            len(set(self.violations)) != len(self.violations)
            or (
                self.verification == "original_checks_replayed"
                and self.replayed_check_count != self.check_count
            )
            or (
                self.verification == "unavailable_evaluator"
                and (self.replayed_check_count or set(self.violations) - {"original_action_denied"})
            )
        ):
            raise ValueError("Historical Tool authorization must preserve unknowns and counts")
        return self


def tool_authorization_identity(dispatch_id: UUID) -> UUID:
    return uuid5(dispatch_id, "send-authorization")


def tool_authorization_key(environment: str, doc: DocumentToolAuthorizationDocument) -> str:
    if not environment or any(
        c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in environment
    ):
        raise ValueError("Invalid private Tool authorization environment")
    return (
        f"{environment}/tenants/{doc.tenant_id}/tool-authorizations/"
        f"{doc.dispatch_id}/{doc.body_checksum}.bin"
    )

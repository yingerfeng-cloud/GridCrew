"""Capture actual model policy/export and accepted-prefix facts inside send preflight only."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.model_egress import (
    CapturedModelExport,
    CapturedModelRevision,
    ModelEgressQualification,
)
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputSchema
from gridcrew_contracts.task_agent_review_values import TaskAgentReviewInputSchema
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.authorization_capture import AuthorizationCapture, capture_authorizations
from gridcrew_application.platform import InvalidMutation

if TYPE_CHECKING:
    from gridcrew_application.task_input_revisions import TaskModelInputRevisions


def revision_authorization_prefix(
    revisions: "TaskModelInputRevisions | None",
) -> tuple[CapturedModelRevision, ...]:
    if revisions is None:
        return ()
    result = []
    for f in revisions.revisions:
        if f.submitted_by is None:
            raise InvalidMutation("Original revision submitter is unavailable")
        schema = f.schema
        result.append(
            CapturedModelRevision(
                round=f.input_round,
                request_id=f.request_id,
                revision_id=f.revision_id,
                submitted_by=f.submitted_by,
                kind="review"
                if isinstance(schema, TaskAgentReviewInputSchema)
                else "handoff"
                if isinstance(schema, TaskAgentHandoffInputSchema)
                else "parameter",
                approval_id=schema.origin.approval_id
                if isinstance(schema, TaskAgentReviewInputSchema)
                else None,
                baseline_input_digest=schema.baseline_input_digest,
                input_digest=f.input_digest,
                schema_checksum=payload_checksum(schema.model_dump(mode="json")),
                values_checksum=payload_checksum(f.values.model_dump(mode="json")),
            )
        )
    return tuple(result)


@dataclass(slots=True, repr=False)
class SendAuthorizationCapture:
    request: ModelCallRequest
    iam: AuthorizationCapture
    model_policy: tuple[RuntimePolicySnapshot, str] | None = None
    export_policy: (
        tuple[AssembledReleaseSnapshot, str, RuntimePolicySnapshot, str, str, UUID] | None
    ) = None
    prefix: tuple[str, tuple[CapturedModelRevision, ...]] | None = None
    exports: list[CapturedModelExport] = field(default_factory=list)

    def envelope(self) -> ModelAuthorizationEnvelope:
        base = self.iam.envelope()
        if self.model_policy is None and self.export_policy is None and self.prefix is None:
            return base
        if self.model_policy is None or self.export_policy is None or self.prefix is None:
            raise InvalidMutation("Original fixed egress qualification is incomplete")
        release, status, data, data_status, workspace_status, owner = self.export_policy
        qualification = ModelEgressQualification(
            request_hash=self.request.request_hash,
            release=release,
            release_status=status,
            model_policy=self.model_policy[0],
            model_policy_status=self.model_policy[1],
            data_scope_policy=data,
            data_scope_policy_status=data_status,
            workspace_status=workspace_status,
            task_owner_principal_id=owner,
            original_input_digest=self.prefix[0],
            revision_prefix=self.prefix[1],
            exports=tuple(self.exports),
        )
        result = ModelAuthorizationEnvelope.model_validate(
            base.model_copy(update={"egress": qualification}).model_dump()
        )
        if len(result.model_dump_json().encode()) > 262144:
            raise InvalidMutation("Original fixed egress qualification exceeds its byte limit")
        return ModelAuthorizationEnvelope.model_validate_json(result.model_dump_json())


_CURRENT: ContextVar[SendAuthorizationCapture | None] = ContextVar(
    "model_egress_capture", default=None
)


@contextmanager
def capture_send_authorizations(request: ModelCallRequest) -> Iterator[SendAuthorizationCapture]:
    with capture_authorizations() as iam:
        capture = SendAuthorizationCapture(request, iam)
        token = _CURRENT.set(capture)
        try:
            yield capture
        finally:
            _CURRENT.reset(token)


def record_model_policy(request_hash: str, snapshot: RuntimePolicySnapshot, status: str) -> None:
    capture = _CURRENT.get()
    if capture is None:
        return
    if request_hash != capture.request.request_hash:
        raise InvalidMutation("Original model policy belongs to another request")
    value = (RuntimePolicySnapshot.model_validate_json(snapshot.model_dump_json()), status)
    if capture.model_policy is not None and capture.model_policy != value:
        raise InvalidMutation("Original model policy changed during preflight")
    capture.model_policy = value


def model_export_check_offset() -> int | None:
    capture = _CURRENT.get()
    return len(capture.iam.checks) if capture is not None else None


def record_export_policy(
    request_hash: str,
    resource_id: UUID,
    kind: Literal["artifact", "revision"],
    artifact: PayloadReference | None,
    offset: int | None,
    release: AssembledReleaseSnapshot,
    release_status: str,
    data: RuntimePolicySnapshot,
    data_status: str,
    workspace_status: str,
    owner: UUID,
) -> None:
    capture = _CURRENT.get()
    if capture is None:
        return
    if request_hash != capture.request.request_hash or offset is None:
        raise InvalidMutation("Original export policy belongs to another request")
    value = (
        AssembledReleaseSnapshot.model_validate_json(release.model_dump_json()),
        release_status,
        RuntimePolicySnapshot.model_validate_json(data.model_dump_json()),
        data_status,
        workspace_status,
        owner,
    )
    if capture.export_policy is not None and capture.export_policy != value:
        raise InvalidMutation("Original fixed export policy changed during preflight")
    indices = tuple(
        i
        for i, check in enumerate(capture.iam.checks)
        if i >= offset and check.action == "model_input:export" and check.resource_id == resource_id
    )
    capture.export_policy = value
    capture.exports.append(
        CapturedModelExport(
            kind=kind, resource_id=resource_id, artifact=artifact, check_indices=indices
        )
    )


def record_revision_prefix(
    request_hash: str, initial_digest: str, revisions: "TaskModelInputRevisions | None"
) -> None:
    capture = _CURRENT.get()
    if capture is None:
        return
    if request_hash != capture.request.request_hash:
        raise InvalidMutation("Original revision prefix belongs to another request")
    value = (initial_digest, revision_authorization_prefix(revisions))
    if capture.prefix is not None and capture.prefix != value:
        raise InvalidMutation("Original revision prefix changed during preflight")
    capture.prefix = value

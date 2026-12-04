"""Bounded workspace release configuration; these receipts never authorize a Task."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid

ActivationAction = Literal["activate", "rollout", "rollback", "disable", "revoke"]
Revision = Annotated[int, Field(strict=True, ge=1)]
Reason = Annotated[str, Field(min_length=1, max_length=512)]


class WorkspaceActivationTarget(FrozenContract):
    workspace_id: UUID
    expected_revision: Annotated[int, Field(strict=True, ge=0)]
    expected_release_id: UUID | None

    @model_validator(mode="after")
    def exact_previous(self) -> Self:
        non_nil_uuid(self.workspace_id, "workspace_id")
        if (self.expected_revision == 0) != (self.expected_release_id is None):
            raise ValueError("An absent activation requires revision zero and no previous release")
        if self.expected_release_id is not None:
            non_nil_uuid(self.expected_release_id, "expected_release_id")
        return self


class ChangeEmployeeWorkspaceActivations(FrozenContract):
    release_id: UUID
    candidate_checksum: Checksum
    dependency_checksum: Checksum
    targets: Annotated[tuple[WorkspaceActivationTarget, ...], Field(min_length=1, max_length=100)]
    make_default: Annotated[bool, Field(strict=True)] = False
    reason: Reason

    @model_validator(mode="after")
    def exact_targets(self) -> Self:
        non_nil_uuid(self.release_id, "release_id")
        if len({t.workspace_id for t in self.targets}) != len(self.targets):
            raise ValueError("Workspace targets must be distinct")
        if self.reason != self.reason.strip():
            raise ValueError("A trimmed reason is required")
        return self


class EmployeeGovernanceReason(FrozenContract):
    reason: Reason

    @model_validator(mode="after")
    def trimmed(self) -> Self:
        if self.reason != self.reason.strip():
            raise ValueError("A trimmed reason is required")
        return self


class DisableEmployeeRequest(EmployeeGovernanceReason):
    stop_employee: Annotated[bool, Field(strict=True)] = True
    targets: Annotated[tuple[WorkspaceActivationTarget, ...], Field(max_length=100)] = ()

    @model_validator(mode="after")
    def explicit_stop_scope(self) -> Self:
        if self.stop_employee and self.targets:
            raise ValueError("Stopping the employee uses all its current mappings")
        if not self.stop_employee and (
            not self.targets or any(t.expected_revision < 1 for t in self.targets)
        ):
            raise ValueError("Stopping selected spaces requires their existing exact revisions")
        if len({t.workspace_id for t in self.targets}) != len(self.targets):
            raise ValueError("Stop targets must be distinct")
        return self


class RevokeEmployeeReleaseRequest(EmployeeGovernanceReason):
    candidate_checksum: Checksum


class EmployeeWorkspaceActivationView(FrozenContract):
    tenant_id: UUID
    employee_id: UUID
    organization_id: UUID
    workspace_id: UUID
    release_id: UUID
    revision: Revision
    enabled: Annotated[bool, Field(strict=True)]
    updated_by: UUID
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def identities(self) -> Self:
        for name in (
            "tenant_id",
            "employee_id",
            "organization_id",
            "workspace_id",
            "release_id",
            "updated_by",
        ):
            non_nil_uuid(getattr(self, name), name)
        return self


class EmployeeWorkspaceActivations(FrozenContract):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    employee_id: UUID
    employee_version: Revision
    employee_status: Literal["active", "disabled"]
    default_release_id: UUID | None
    items: Annotated[tuple[EmployeeWorkspaceActivationView, ...], Field(max_length=100)]
    total: Annotated[int, Field(strict=True, ge=0, le=100)]

    @model_validator(mode="after")
    def matching(self) -> Self:
        non_nil_uuid(self.tenant_id, "tenant_id")
        non_nil_uuid(self.employee_id, "employee_id")
        if self.default_release_id is not None:
            non_nil_uuid(self.default_release_id, "default_release_id")
        if self.total != len(self.items) or len({s.workspace_id for s in self.items}) != self.total:
            raise ValueError("Activation inventory requires exact visible counts")
        if any(
            (s.tenant_id, s.employee_id) != (self.tenant_id, self.employee_id) for s in self.items
        ):
            raise ValueError("Activation inventory contains another employee")
        return self


class WorkspaceActivationTransition(FrozenContract):
    before: EmployeeWorkspaceActivationView | None
    after: EmployeeWorkspaceActivationView

    @model_validator(mode="after")
    def next_revision(self) -> Self:
        if self.before is None:
            if self.after.revision != 1:
                raise ValueError("A first activation starts at revision one")
        elif (
            self.before.tenant_id,
            self.before.employee_id,
            self.before.organization_id,
            self.before.workspace_id,
        ) != (
            self.after.tenant_id,
            self.after.employee_id,
            self.after.organization_id,
            self.after.workspace_id,
        ) or self.after.revision != self.before.revision + 1:
            raise ValueError("Activation identity is fixed and revision advances once")
        return self


class EmployeeActivationReceipt(FrozenContract):
    schema_version: Literal[1] = 1
    operation_id: UUID
    tenant_id: UUID
    employee_id: UUID
    action: ActivationAction
    request_checksum: Checksum
    actor_id: UUID
    previous_employee_version: Revision
    employee_version: Revision
    employee_status: Literal["active", "disabled"]
    previous_default_release_id: UUID | None
    default_release_id: UUID | None
    release_id: UUID | None
    revocation_id: UUID | None = None
    stop_employee: Annotated[bool, Field(strict=True)] = False
    transitions: Annotated[tuple[WorkspaceActivationTransition, ...], Field(max_length=100)]
    joined_workspaces: Annotated[tuple[UUID, ...], Field(max_length=100)] = ()
    completed_at: AwareDatetime

    @model_validator(mode="after")
    def actual_result(self) -> Self:
        for name in (
            "operation_id",
            "tenant_id",
            "employee_id",
            "actor_id",
            "previous_default_release_id",
            "default_release_id",
            "release_id",
            "revocation_id",
        ):
            if getattr(self, name) is not None:
                non_nil_uuid(getattr(self, name), name)
        if self.employee_version != self.previous_employee_version + 1:
            raise ValueError("A configuration receipt advances the employee revision exactly once")
        if len({s.after.workspace_id for s in self.transitions}) != len(self.transitions):
            raise ValueError("A receipt cannot repeat a workspace")
        if len(set(self.joined_workspaces)) != len(self.joined_workspaces) or not set(
            self.joined_workspaces
        ) <= {t.after.workspace_id for t in self.transitions}:
            raise ValueError("Joined workspaces must be distinct actual transitions")
        if self.action not in {"activate", "rollout", "rollback"} and self.joined_workspaces:
            raise ValueError("A negative configuration change cannot join workspaces")
        for t in self.transitions:
            if (t.after.tenant_id, t.after.employee_id, t.after.updated_by) != (
                self.tenant_id,
                self.employee_id,
                self.actor_id,
            ):
                raise ValueError("Configuration receipt scope or actor differs")
        if self.action in {"activate", "rollout", "rollback"}:
            if (
                self.release_id is None
                or not self.transitions
                or self.revocation_id is not None
                or self.employee_status != "active"
            ):
                raise ValueError("Activation requires its actual target and transitions")
            if any(
                not t.after.enabled or t.after.release_id != self.release_id
                for t in self.transitions
            ):
                raise ValueError("Activation did not enable its selected target")
        elif self.action == "disable":
            if (
                (self.stop_employee and self.employee_status != "disabled")
                or self.revocation_id is not None
                or any(t.after.enabled for t in self.transitions)
            ):
                raise ValueError("Disable requires disabled employee and workspace mappings")
            if not self.stop_employee and not self.transitions:
                raise ValueError("Stopping selected spaces requires actual transitions")
        elif self.revocation_id is None or self.release_id is None or self.transitions:
            raise ValueError(
                "Revocation requires its immutable fact and leaves mappings historical"
            )
        if self.action != "disable" and self.stop_employee:
            raise ValueError("Only an employee stop can disable the employee identity")
        return self

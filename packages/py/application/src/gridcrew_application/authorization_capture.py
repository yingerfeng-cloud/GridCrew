"""Task-local capture of actual required authorization checks, outside list filtering."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib.resources import files
from typing import TYPE_CHECKING, Literal

from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationActor,
    CapturedAuthorizationCheck,
    CapturedAuthorizationGrant,
    CapturedAuthorizationSnapshot,
    ModelAuthorizationEnvelope,
    ObservedAuthorizationInputs,
)
from gridcrew_domain.assembly import payload_checksum

if TYPE_CHECKING:
    from gridcrew_application.authorization import AuthorizationDecision, AuthorizationRequest
    from gridcrew_application.policy import AuthorizationSnapshot, ResourceAttributes


def authorization_evaluator_checksum() -> str:
    import hashlib

    return payload_checksum(
        {
            name: hashlib.sha256(
                files("gridcrew_application").joinpath(name).read_bytes()
            ).hexdigest()
            for name in ("authorization.py", "policy.py")
        }
    )


@dataclass(slots=True, repr=False)
class AuthorizationCapture:
    snapshots: dict[str, CapturedAuthorizationSnapshot] = field(default_factory=dict)
    checks: list[CapturedAuthorizationCheck] = field(default_factory=list)
    unavailable: bool = False
    max_checks: Literal[2048, 4096, 8192] = 2048

    def envelope(self) -> ModelAuthorizationEnvelope:
        from gridcrew_application.platform import InvalidMutation

        try:
            if self.unavailable:
                raise ValueError
            result = ModelAuthorizationEnvelope(
                evaluator_checksum=authorization_evaluator_checksum(),
                snapshots=dict(self.snapshots),
                checks=tuple(self.checks),
            )
            if len(result.model_dump_json().encode()) > 262144:
                raise ValueError
            return result
        except ValueError:
            raise InvalidMutation(
                "Original authorization capture is absent or exceeds its bound"
            ) from None


_CURRENT: ContextVar[AuthorizationCapture | None] = ContextVar(
    "required_authorizations", default=None
)


@dataclass(slots=True, repr=False)
class ObservedAuthorizations:
    """A bounded copy of actual decisions; never a permission or a portable grant."""

    capture: AuthorizationCapture = field(
        default_factory=lambda: AuthorizationCapture(max_checks=8192)
    )
    _gaps: set[str] = field(default_factory=set)

    @property
    def max_checks(self) -> int:
        return self.capture.max_checks

    @property
    def check_count(self) -> int:
        return len(self.capture.checks)

    @property
    def unavailable_codes(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                self._gaps
                | ({"authorization_capture_unavailable"} if self.capture.unavailable else set())
            )
        )

    def envelope(self) -> ModelAuthorizationEnvelope | None:
        if self.unavailable_codes:
            return None
        try:
            # Observation keeps the complete multi-Task HTTP decision inventory.
            # Required send captures retain their original 256 KiB limit above.
            contract = (
                ModelAuthorizationEnvelope
                if len(self.capture.checks) <= 2048
                else ObservedAuthorizationInputs
            )
            result = contract(
                evaluator_checksum=authorization_evaluator_checksum(),
                snapshots=dict(self.capture.snapshots),
                checks=tuple(self.capture.checks),
            )
            if len(result.model_dump_json().encode()) > 4194304:
                raise ValueError("Complete observation exceeds its byte bound")
            return result
        except Exception:
            self._gaps.add("authorization_capture_unavailable")
            return None

    def _copy(self, source: AuthorizationCapture, check: CapturedAuthorizationCheck) -> None:
        if self.unavailable_codes:
            return
        try:
            if len(self.capture.checks) >= self.capture.max_checks:
                raise ValueError
            snapshot = CapturedAuthorizationSnapshot.model_validate_json(
                source.snapshots[check.snapshot_checksum].model_dump_json()
            )
            if (
                len(self.capture.snapshots) >= 256
                and check.snapshot_checksum not in self.capture.snapshots
            ):
                raise ValueError
            self.capture.snapshots[check.snapshot_checksum] = snapshot
            self.capture.checks.append(
                CapturedAuthorizationCheck.model_validate_json(check.model_dump_json())
            )
        except (ValueError, TypeError, KeyError):
            self._gaps.add("authorization_observer_bound_or_source_unavailable")


_OBSERVERS: ContextVar[tuple[ObservedAuthorizations, ...]] = ContextVar(
    "observed_original_authorizations", default=()
)


@contextmanager
def observe_authorizations(
    *, max_checks: Literal[2048, 4096, 8192] = 8192
) -> Iterator[ObservedAuthorizations]:
    """Observe real checks alongside existing captures, including nested archive/read work."""
    if not _valid_capture_limit(max_checks):
        raise ValueError("Bounded original authorization observation required")
    value = ObservedAuthorizations(AuthorizationCapture(max_checks=max_checks))
    token = _OBSERVERS.set((*_OBSERVERS.get(), value))
    try:
        yield value
    finally:
        _OBSERVERS.reset(token)


def _valid_capture_limit(value: object) -> bool:
    return type(value) is int and value in (2048, 4096, 8192)


@contextmanager
def capture_authorizations(
    *, max_checks: Literal[2048, 4096, 8192] = 2048
) -> Iterator[AuthorizationCapture]:
    from gridcrew_application.platform import InvalidMutation

    if _CURRENT.get() is not None:
        raise InvalidMutation("Required authorization capture cannot be nested")
    # Publication and final delivery have separately bounded composed-source
    # contracts. Existing captures retain the original default and decoder.
    if not _valid_capture_limit(max_checks):
        raise InvalidMutation("Required authorization capture limit is not admitted")
    value = AuthorizationCapture(max_checks=max_checks)
    token = _CURRENT.set(value)
    try:
        yield value
    finally:
        _CURRENT.reset(token)


def _record_required_authorization(
    snapshot: "AuthorizationSnapshot | None",
    request: "AuthorizationRequest",
    resource: "ResourceAttributes",
    decision: "AuthorizationDecision",
    *,
    origin: Literal["iam", "selected_policy", "final_action"] = "iam",
) -> None:
    capture = _CURRENT.get()
    if capture is None:
        return
    from gridcrew_application.platform import InvalidMutation

    # Failed preflight cannot produce an original allowed-send proof.
    if snapshot is None:
        capture.unavailable = True
        return
    try:
        c = snapshot.context
        actor = CapturedAuthorizationActor(
            principal_id=c.principal_id,
            actor_type=c.actor_type.value,
            authentication_method=c.authentication_method.value,
            tenant_id=c.tenant_id,
            membership_id=c.membership_id,
            organization_scope=tuple(sorted(c.organization_scope)),
            workspace_scope=tuple(sorted(c.workspace_scope)),
            policy_versions=c.policy_versions,
        )
        grants = tuple(
            CapturedAuthorizationGrant.model_validate(
                {
                    "policy_id": g.policy_id,
                    "version": g.version,
                    "effect": g.effect,
                    "actions": g.actions,
                    "conditions": dict(g.conditions),
                    "schema_version": g.schema_version,
                    "checksum": g.checksum,
                    "scope_type": g.scope_type.value,
                    "organization_scope": tuple(sorted(g.organization_scope)),
                    "workspace_scope": tuple(sorted(g.workspace_scope)),
                    "automatic_baseline": g.automatic_baseline,
                }
            )
            for g in snapshot.grants
        )
        stored = CapturedAuthorizationSnapshot(
            actor=actor, grants=tuple(sorted(grants, key=lambda g: g.model_dump_json()))
        )
        digest = payload_checksum(stored.model_dump(mode="json"))
        check = CapturedAuthorizationCheck(
            origin=origin,
            snapshot_checksum=digest,
            action=request.action,
            resource_type=request.resource_type,
            resource_id=request.resource_id,
            tenant_id=request.scope.tenant_id,
            organization_id=request.scope.organization_id,
            workspace_id=request.scope.workspace_id,
            owner_principal_id=resource.owner_principal_id,
            resource_status=resource.status,
            allowed=decision.allowed,
            policy_versions=decision.policy_versions,
            reason_code=decision.reason_code,
        )
        if len(capture.checks) >= capture.max_checks or (
            digest not in capture.snapshots and len(capture.snapshots) >= 256
        ):
            raise ValueError
        # Reparse a serialized copy: policy condition dictionaries must not remain shared.
        capture.snapshots[digest] = CapturedAuthorizationSnapshot.model_validate_json(
            stored.model_dump_json()
        )
        capture.checks.append(check)
    except (ValueError, TypeError):
        raise InvalidMutation(
            "Required original authorization has invalid bounded inputs"
        ) from None


def record_authorization(
    snapshot: "AuthorizationSnapshot | None",
    request: "AuthorizationRequest",
    resource: "ResourceAttributes",
    decision: "AuthorizationDecision",
    *,
    origin: Literal["iam", "selected_policy", "final_action"] = "iam",
) -> None:
    """Preserve required captures and tee immutable copies; observers never authorize."""
    observers, active = _OBSERVERS.get(), _CURRENT.get()
    if not observers:
        _record_required_authorization(snapshot, request, resource, decision, origin=origin)
        return
    source = active if active is not None else AuthorizationCapture(max_checks=8192)
    previous = len(source.checks)
    token = _CURRENT.set(source) if active is None else None
    try:
        _record_required_authorization(snapshot, request, resource, decision, origin=origin)
    except Exception:
        for observer in observers:
            observer._gaps.add("authorization_original_capture_unavailable")
        if active is not None:
            raise
        return
    finally:
        if token is not None:
            _CURRENT.reset(token)
    if len(source.checks) != previous + 1 or source.unavailable:
        for observer in observers:
            observer._gaps.add("authorization_original_capture_unavailable")
        return
    for observer in observers:
        observer._copy(source, source.checks[-1])

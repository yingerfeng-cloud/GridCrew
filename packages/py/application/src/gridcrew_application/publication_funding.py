"""Read the actual shared ledger without exposing other Tasks' balances or granting release use."""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from gridcrew_contracts.publication_funding import (
    FundingReason,
    FundingStatus,
    PublicationFundingView,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import CEILINGS, money

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.policy import Action, AuthorizationSnapshot


class PublicationFundingUnavailable(PlatformApplicationError):
    code = "GC-PUBLICATION-FUNDING-UNAVAILABLE"
    status_code = 503


@dataclass(frozen=True, slots=True)
class FundingAccountFacts:
    identity: UUID
    kind: str
    bucket: str
    limit: Decimal
    held: Decimal
    settled: Decimal
    recomputed_held: Decimal
    recomputed_settled: Decimal
    linked_reservations: int


@dataclass(frozen=True, slots=True)
class FundingLedgerFacts:
    tenant_id: UUID
    created_by: UUID
    accounts: tuple[FundingAccountFacts, ...]
    reservation_count: int
    invalid_reservations: int
    unresolved_reservations: int
    observed_at: datetime
    test_costs_enabled: bool = False

    @property
    def checksum(self) -> str:
        return payload_checksum(
            {
                "tenant_id": str(self.tenant_id),
                "created_by": str(self.created_by),
                "profile": "m3-acceptance-v1",
                **(
                    {"verification_basis": "bounded_test_ledger"}
                    if self.test_costs_enabled is True
                    else {}
                ),
                "reservation_count": self.reservation_count,
                "invalid_reservations": self.invalid_reservations,
                "unresolved_reservations": self.unresolved_reservations,
                "accounts": [
                    {
                        "id": str(a.identity),
                        "kind": a.kind,
                        "bucket": a.bucket,
                        **{
                            name: format(money(getattr(a, name)), "f")
                            for name in (
                                "limit",
                                "held",
                                "settled",
                                "recomputed_held",
                                "recomputed_settled",
                            )
                        },
                        "linked_reservations": a.linked_reservations,
                    }
                    for a in sorted(self.accounts, key=lambda v: str(v.identity))
                ],
            }
        )


class PublicationFundingReader(Protocol):
    async def read(self, tenant: UUID) -> FundingLedgerFacts | None: ...


def assess_funding(
    facts: FundingLedgerFacts | None,
    *,
    test_costs_enabled: bool = False,
) -> tuple[FundingStatus, tuple[FundingReason, ...]]:
    if facts is None:
        return "unknown", ("funding_not_enrolled",)
    if type(facts.test_costs_enabled) is not bool or facts.test_costs_enabled is not (
        test_costs_enabled is True
    ):
        raise InvalidMutation("Shared funding verification basis differs from its reader")
    counts = (facts.reservation_count, facts.invalid_reservations, facts.unresolved_reservations)
    if (
        any(type(n) is not int or n < 0 for n in counts)
        or facts.invalid_reservations > facts.reservation_count
        or facts.unresolved_reservations > facts.reservation_count
        or len({a.identity for a in facts.accounts}) != len(facts.accounts)
        or facts.tenant_id.int == 0
        or facts.created_by.int == 0
        or facts.observed_at.tzinfo is None
    ):
        raise InvalidMutation("Shared funding source has invalid identities or counts")
    if len(facts.accounts) > 4096 or facts.reservation_count > 65536:
        raise PublicationFundingUnavailable("Shared funding source exceeds its bounded read")
    reasons: list[FundingReason] = []
    total = [a for a in facts.accounts if a.kind == "total"]
    daily = [a for a in facts.accounts if a.kind == "daily"]
    if len(total) > 1 or len({a.bucket for a in daily}) != len(daily):
        raise InvalidMutation("Shared funding source has duplicate account dimensions")
    if not total or not daily:
        reasons.append("funding_accounts_missing")
    if not facts.reservation_count:
        reasons.append("funding_unused")
    failed: set[FundingReason] = set()
    for a in facts.accounts:
        if (
            a.identity.int == 0
            or a.kind not in {"total", "daily"}
            or (type(a.linked_reservations) is not int or a.linked_reservations < 0)
        ):
            raise InvalidMutation("Shared funding source has an invalid account")
        values = (a.limit, a.held, a.settled, a.recomputed_held, a.recomputed_settled)
        if any(not isinstance(v, Decimal) or not v.is_finite() or v < 0 for v in values):
            raise InvalidMutation("Shared funding requires exact nonnegative monetary sources")
        try:
            for value in values:
                money(value)
        except ValueError:
            raise InvalidMutation(
                "Shared funding monetary sources exceed their exact bound"
            ) from None
        if a.limit == 0:
            raise InvalidMutation("Shared funding limit must be positive")
        if a.kind == "total":
            if a.bucket != "total":
                raise InvalidMutation("Shared total budget has a different bucket")
        else:
            try:
                day = date.fromisoformat(a.bucket.removeprefix("daily:"))
            except ValueError:
                raise InvalidMutation("Shared daily budget has no canonical date") from None
            if a.bucket != f"daily:{day.isoformat()}":
                raise InvalidMutation("Shared daily budget has no canonical date")
        if a.limit > CEILINGS[a.kind]:
            failed.add("funding_limit_exceeds_authorization")
        if a.held != a.recomputed_held or a.settled != a.recomputed_settled:
            failed.add("funding_counter_mismatch")
        with localcontext() as precision:
            precision.prec = 64
            if a.held + a.settled > a.limit or a.recomputed_held + a.recomputed_settled > a.limit:
                failed.add("funding_ceiling_exceeded")
    if (
        facts.invalid_reservations
        or (total and total[0].linked_reservations != facts.reservation_count)
        or (daily and sum(a.linked_reservations for a in daily) != facts.reservation_count)
    ):
        failed.add("funding_invalid_graph")
    reasons.extend(sorted(failed))
    if facts.unresolved_reservations and test_costs_enabled is not True:
        reasons.append("funding_reservations_unresolved")
    return "failed" if failed else "unknown" if reasons else "passed", tuple(reasons)


class PublicationFundingService:
    def __init__(
        self,
        authorization: AuthorizationService,
        assembly: AssemblyDraftService,
        reader: PublicationFundingReader,
        *,
        test_costs_enabled: bool = False,
    ) -> None:
        self.authorization, self.assembly, self.reader = authorization, assembly, reader
        self._test_costs_enabled = test_costs_enabled

    async def _require(
        self, subject: AuthorizationSubject, candidate: AssemblyCandidateHistoryView
    ) -> AuthorizationSnapshot:
        c = candidate.receipt
        if candidate.status != "executable" or c.snapshot.scope.tenant_id != subject.tenant_id:
            raise InvalidMutation(
                "Funding publication check requires its current original candidate"
            )
        context, decision = await self.authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EMPLOYEE_RELEASE_PUBLISH.value,
                "employee_release",
                c.release_id,
                ResourceScope(subject.tenant_id, c.snapshot.scope.organization_id, None),
            ),
            resource=ResourceAttributes(c.snapshot.employee.owner_principal_id, candidate.status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        expected = (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        )
        if (
            context is None
            or not decision.allowed
            or (
                context.tenant_id,
                context.principal_id,
                context.actor_type,
                context.authentication_method,
            )
            != expected
        ):
            raise AuthorizationDenied(
                "Publication funding check requires current organization publish permission"
            )
        snapshot = await self.authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            snapshot is None
            or (
                snapshot.context.tenant_id,
                snapshot.context.principal_id,
                snapshot.context.actor_type,
                snapshot.context.authentication_method,
            )
            != expected
        ):
            raise AuthorizationDenied(
                "Publication funding check requires the current real publisher"
            )
        return snapshot

    async def read(self, subject: AuthorizationSubject, release_id: UUID) -> PublicationFundingView:
        try:
            async with asyncio.timeout(90):
                candidate = await self.assembly.get_candidate_history(subject, release_id)
                permissions = await self._require(subject, candidate)
                before = await self.reader.read(subject.tenant_id)
                if before is not None and before.tenant_id != subject.tenant_id:
                    raise InvalidMutation("Shared funding source belongs to another tenant")
                status, reasons = assess_funding(
                    before, test_costs_enabled=self._test_costs_enabled
                )
                after = await self.reader.read(subject.tenant_id)
                if (before is None) != (after is None) or (
                    before is not None and after is not None and before.checksum != after.checksum
                ):
                    raise InvalidMutation("Shared funding changed during publication observation")
                if await self.assembly.get_candidate_history(subject, release_id) != candidate:
                    raise InvalidMutation("Candidate changed during shared funding observation")
                if await self._require(subject, candidate) != permissions:
                    raise AuthorizationDenied(
                        "Publisher IAM changed during shared funding observation"
                    )
                from datetime import UTC

                return PublicationFundingView(
                    release_id=release_id,
                    employee_id=candidate.receipt.snapshot.employee_id,
                    tenant_id=subject.tenant_id,
                    candidate_checksum=candidate.receipt.checksum,
                    status=status,
                    reasons=reasons,
                    source_checksum=before.checksum if before else None,
                    observed_at=before.observed_at if before else datetime.now(UTC),
                    verification_basis="bounded_test_ledger"
                    if self._test_costs_enabled is True
                    else None,
                    retained_reservations=(
                        "present" if before.unresolved_reservations else "absent"
                    )
                    if self._test_costs_enabled is True and before is not None
                    else None,
                )
        except TimeoutError:
            raise PublicationFundingUnavailable(
                "Shared funding source observation exceeded its bound"
            ) from None

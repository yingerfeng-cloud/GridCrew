"""Optional Task usage proofs, separate from Task lifecycle and budget settlement."""

from typing import Protocol

from gridcrew_application import InvalidMutation
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant


class ModelTaskUsageUnavailable(InvalidMutation):
    pass


class ModelTaskUsageExceeded(InvalidMutation):
    pass


class ModelTaskUsageProof(Protocol):
    async def lock_receipt(self, session: AsyncSession, request: ModelCallRequest) -> None: ...

    async def verify_sending(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
        claim: ModelAttemptClaim,
    ) -> None: ...

    async def verify_candidate(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        grant: BudgetGrant,
    ) -> None: ...

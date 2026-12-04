"""Optional diagnostics; neither admission nor accounting authority."""

from decimal import Decimal
from typing import Literal, Protocol

BudgetAccountKind = Literal["total", "daily", "round", "task"]
BudgetSettlementKind = Literal["primary", "additional"]


class ModelBudgetObservation(Protocol):
    def refused(self, account_kind: BudgetAccountKind) -> None:
        """One authorized reservation attempt failed its first exhausted dimension."""
        ...

    def settled(self, settlement_kind: BudgetSettlementKind, amount_cny: Decimal) -> None:
        """A new verified charge completed its original transaction successfully."""
        ...

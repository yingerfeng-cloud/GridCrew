"""Bounded case receipt for privately re-read root and descendant History members."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberSummary


class EvaluationCaseHistoryMemberSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-history-member-sources.v1"] = (
        "gridcrew.evaluation.case-history-member-sources.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    verifier_checksum: Checksum
    inventories: tuple[NativeHistoryMemberSummary, ...] = Field(min_length=1, max_length=1056)
    claims: HistoryMemberClaimsSummary
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def same_complete_case(self) -> Self:
        claims = self.claims
        if (
            claims.run_id,
            claims.run_checksum,
            claims.round_number,
            claims.case_id,
            claims.task_id,
            claims.native_source_checksum,
        ) != (
            self.run_id,
            self.run_checksum,
            self.round_number,
            self.case_id,
            self.task_id,
            self.native_source_checksum,
        ):
            raise ValueError("History member receipt and claims describe different original cases")
        owners = [
            (item.owner.namespace, item.owner.workflow_id, item.owner.run_id)
            for item in self.inventories
        ]
        if len(set(owners)) != len(owners) or any(
            item.owner.task_id != self.task_id for item in self.inventories
        ):
            raise ValueError("History member receipt has duplicate or foreign native owners")
        if (
            sum(item.history_bytes for item in self.inventories) > 8388608
            or sum(item.event_count for item in self.inventories) > 8192
        ):
            raise ValueError("History member receipt exceeds its complete original case budget")
        if claims.run_count != len(self.inventories) or claims.expected_members != sum(
            item.member_count for item in self.inventories
        ):
            raise ValueError(
                "History member receipt omits an original inventory from its claim accounting"
            )
        return self

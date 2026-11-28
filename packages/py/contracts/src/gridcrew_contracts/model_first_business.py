"""Private M3 deployment decision and its exact fixed-price basis."""

from datetime import datetime, timedelta
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    PositiveInteger,
)
from gridcrew_contracts.evaluation_runs import EVALUATION_RUN_NAMESPACE
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment

PRIMARY = "openai.global.terra61.none.v1"
STANDBY = "openai.global.luna6.v1"
SOURCE = "gridcrew.server.m3.adr015.v1"
KIND = "model_first_business_authorization_v1"
# The original deployment decision remains readable after its first send.
PRIMARY_ID = uuid5(NAMESPACE_URL, f"{SOURCE}/{PRIMARY}")
STANDBY_ID = uuid5(NAMESPACE_URL, f"{SOURCE}/{STANDBY}")
ACCESS_ID = uuid5(PRIMARY_ID, "provider-access")
USE_ID = uuid5(PRIMARY_ID, "first-send")

EvaluationSlot = Literal[
    "file_evaluation",
    "rollout_evaluation",
    "rollout_qualification",
    "rollout_requalification",
    "file_evaluation_replacement",
    "file_scoring",
    "file_case_checkpoint",
    "file_case_checkpoint_retry",
    "file_judgment_pilot",
    "file_judgment_run",
    "file_scope_pilot",
    "file_scope_retest",
    "file_scope_run",
    "file_segmented_evaluation",
    "file_capture_retest",
    "file_approval_withdrawal",
    "file_withdrawal_retest",
    "file_staged_qualification",
    "file_release_qualification",
    "file_release_replacement",
    "file_release_sealing",
    "file_release_acceptance",
    "file_release_final",
    "file_release_supplement",
    "file_release_supplement_replacement",
]
EVALUATION_SOURCES = {
    "file_evaluation": "gridcrew.server.m3.adr017.file-evaluation.v1",
    "rollout_evaluation": "gridcrew.server.m3.adr017.rollout-evaluation.v1",
    "rollout_qualification": "gridcrew.server.m3.adr017.rollout-qualification.v1",
    "rollout_requalification": "gridcrew.server.m3.adr017.rollout-requalification.v1",
    "file_evaluation_replacement": "gridcrew.server.m3.adr017.file-evaluation.replacement.v1",
    "file_scoring": "gridcrew.server.m3.adr017.file-scoring.v1",
    "file_case_checkpoint": "gridcrew.server.m3.adr016.file-case.v1",
    "file_case_checkpoint_retry": "gridcrew.server.m3.adr016.file-case.retry.v1",
    "file_judgment_pilot": "gridcrew.server.m3.adr016.judgment-pilot.v1",
    "file_judgment_run": "gridcrew.server.m3.adr016.judgment-run.v1",
    "file_scope_pilot": "gridcrew.server.m3.adr016.scope-pilot.v1",
    "file_scope_retest": "gridcrew.server.m3.adr016.scope-retest.v1",
    "file_scope_run": "gridcrew.server.m3.adr016.scope-run.v1",
    "file_segmented_evaluation": "gridcrew.server.m3.adr016.segmented-evaluation.v1",
    "file_capture_retest": "gridcrew.server.m3.adr016.capture-retest.v1",
    "file_approval_withdrawal": "gridcrew.server.m3.adr017.file-approval-withdrawal.v1",
    "file_withdrawal_retest": "gridcrew.server.m3.adr017.file-withdrawal-retest.v1",
    "file_staged_qualification": "gridcrew.server.m3.adr017.file-staged-qualification.v1",
    "file_release_qualification": "gridcrew.server.m3.adr017.file-release-qualification.v1",
    "file_release_replacement": "gridcrew.server.m3.adr017.file-release-replacement.v1",
    "file_release_sealing": "gridcrew.server.m3.adr017.file-release-sealing.v1",
    "file_release_acceptance": "gridcrew.server.m3.adr017.file-release-acceptance.v1",
    "file_release_final": "gridcrew.server.m3.adr017.file-release-final.v1",
    "file_release_supplement": "gridcrew.server.m3.adr017.file-release-supplement.v1",
    "file_release_supplement_replacement": (
        "gridcrew.server.m3.adr017.file-release-supplement-replacement.v1"
    ),
}
FAILED_FILE_RUN = UUID("0eb7ebfb-cead-5e3e-8c1d-f986552ad65f")
REPLACEMENT_FILE_RUN = UUID("4ffef1b8-2f27-5e81-8b03-bec131450e46")
FILE_SCORING_RUN = UUID("64713454-7bb5-5f3c-8176-fd38193c7b5d")
FILE_CHECKPOINT_RUN = UUID("196d8561-2aef-54ce-93b9-1bf42515e109")
FILE_CHECKPOINT_RETRY = UUID("bdf2bb5d-4b9f-507a-8de3-fb5a5b419dbc")
FILE_JUDGMENT_PILOT = UUID("6d93bf36-1524-51ec-aee0-653d55abd1b3")
FILE_JUDGMENT_RUN = UUID("fa65190d-b9bd-54ff-80b4-ec7bca688c6b")
FILE_SCOPE_PILOT = UUID("86bc809f-245b-58c3-96cc-1319e5d0607f")
FILE_SCOPE_RETEST = UUID("b20ba310-db2b-51db-8938-e2f53b520a03")
FILE_SCOPE_RUN = UUID("ffc7b0a9-3f6d-5749-96f4-8a6e6f7f06bd")
FILE_SEGMENTED_RUN = UUID("abe3a564-c072-576e-993d-530f67c5d0f7")
FILE_CAPTURE_RETEST = UUID("b480ad31-142f-57ce-a3bf-7bf0ebf25929")
FILE_APPROVAL_WITHDRAWAL = UUID("fe79d496-6274-5ae3-939b-ed3bb8dd3b39")
FILE_WITHDRAWAL_RETEST = UUID("08148721-ee57-5186-9e5d-a2dda7732dcd")
FILE_STAGED_QUALIFICATION = UUID("876e734d-b546-5232-83e0-8206df5617b5")
FILE_RELEASE_QUALIFICATION = UUID("891927eb-0fa5-5eb5-9ccb-fa0fa1ff2f4a")
FILE_RELEASE_REPLACEMENT = UUID("38aff8d9-5db3-51c0-8c8f-b5673ceb9312")
FILE_RELEASE_SEALING = UUID("9df677a2-ac09-59ee-9171-db2a408a40e5")
FILE_RELEASE_ACCEPTANCE = UUID("047864ee-acae-5fab-87fb-a1aa36884def")
FILE_RELEASE_FINAL = UUID("78dca724-3a75-5c7f-a118-770b36e77f6d")
FILE_RELEASE_FINAL_CHECKSUM = "9aeb615bd58eb524debae3c70764a7b3adb08a86d24bb28a8b9dcc9ea75b71b9"
FILE_RELEASE_SUPPLEMENT = UUID("e5d43d5a-9625-59c0-a82b-2ed00c2331ba")
FILE_RELEASE_SUPPLEMENT_KEY = "adr016-v58-targeted-supplement-20261127"
FILE_RELEASE_SUPPLEMENT_REPLACEMENT = UUID("72f0dc5c-ba3c-54d6-8247-59b6f673dd2f")
FILE_RELEASE_SUPPLEMENT_REPLACEMENT_KEY = "adr016-v58-targeted-supplement-repair-20261127"
FILE_RELEASE_SUPPLEMENTS = frozenset({FILE_RELEASE_SUPPLEMENT, FILE_RELEASE_SUPPLEMENT_REPLACEMENT})
INTERRUPTED_ROLLOUT_RUN = UUID("c7b9b4e1-e5ae-5980-b596-e6af600ad908")
ROLLOUT_QUALIFICATION_RUN = UUID("a2f5dbd2-c50e-54b0-98c5-521c71143035")
ROLLOUT_QUALIFICATION_KEY = "adr017-v59-complete-qualification-20261128"
ROLLOUT_REQUALIFICATION_RUN = UUID("76eade9e-597f-56f8-9b67-e4a344d4e9b0")
ROLLOUT_REQUALIFICATION_KEY = "adr017-v59-final-requalification-20261128"
STAGED_FILE_RUNS = {
    FILE_STAGED_QUALIFICATION: "file_staged_qualification",
    FILE_RELEASE_QUALIFICATION: "file_release_qualification",
    FILE_RELEASE_REPLACEMENT: "file_release_replacement",
    FILE_RELEASE_SEALING: "file_release_sealing",
    FILE_RELEASE_ACCEPTANCE: "file_release_acceptance",
    FILE_RELEASE_FINAL: "file_release_final",
    FILE_RELEASE_SUPPLEMENT: "file_release_supplement",
    FILE_RELEASE_SUPPLEMENT_REPLACEMENT: "file_release_supplement_replacement",
    ROLLOUT_QUALIFICATION_RUN: "rollout_qualification",
    ROLLOUT_REQUALIFICATION_RUN: "rollout_requalification",
}
WITHDRAWAL_SLOTS = {
    FILE_APPROVAL_WITHDRAWAL: "file_approval_withdrawal",
    FILE_WITHDRAWAL_RETEST: "file_withdrawal_retest",
}
FILE_CHECKPOINT_RUNS = frozenset(
    {
        FILE_CHECKPOINT_RUN,
        FILE_CHECKPOINT_RETRY,
        FILE_JUDGMENT_PILOT,
        FILE_SCOPE_PILOT,
        FILE_SCOPE_RETEST,
        *WITHDRAWAL_SLOTS,
    }
)
PINNED_FILE_RUNS = {
    "file_evaluation_replacement": REPLACEMENT_FILE_RUN,
    "file_scoring": FILE_SCORING_RUN,
    "file_case_checkpoint": FILE_CHECKPOINT_RUN,
    "file_case_checkpoint_retry": FILE_CHECKPOINT_RETRY,
    "file_judgment_pilot": FILE_JUDGMENT_PILOT,
    "file_judgment_run": FILE_JUDGMENT_RUN,
    "file_scope_pilot": FILE_SCOPE_PILOT,
    "file_scope_retest": FILE_SCOPE_RETEST,
    "file_scope_run": FILE_SCOPE_RUN,
    "file_segmented_evaluation": FILE_SEGMENTED_RUN,
    "file_capture_retest": FILE_CAPTURE_RETEST,
    **{slot: run for run, slot in STAGED_FILE_RUNS.items()},
    **{slot: run for run, slot in WITHDRAWAL_SLOTS.items()},
}
FORMAL_SOURCE = "gridcrew.server.m3.adr017.file-formal.v1"
FORMAL_SOURCES = {
    "file_formal": FORMAL_SOURCE,
    "file_formal_replacement": "gridcrew.server.m3.adr017.file-formal-replacement.v1",
}


def target_basis_id(source: str, target_key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"{source}/{target_key}")


FORMAL_PRIMARY_ID = target_basis_id(FORMAL_SOURCE, PRIMARY)
FORMAL_ACCESS_ID = uuid5(FORMAL_PRIMARY_ID, "provider-access")
FORMAL_ACCOUNT_BASES = {
    uuid5(identity, "provider-access"): identity
    for source in FORMAL_SOURCES.values()
    for identity in (target_basis_id(source, PRIMARY),)
}
REPLACEMENT_PRIMARY_ID = target_basis_id(EVALUATION_SOURCES["file_evaluation_replacement"], PRIMARY)
SUPERSEDED_FILE_RUNS = {
    FAILED_FILE_RUN: REPLACEMENT_PRIMARY_ID,
    REPLACEMENT_FILE_RUN: target_basis_id(EVALUATION_SOURCES["file_scoring"], PRIMARY),
    FILE_SCORING_RUN: target_basis_id(EVALUATION_SOURCES["file_case_checkpoint"], PRIMARY),
    FILE_CHECKPOINT_RUN: target_basis_id(EVALUATION_SOURCES["file_case_checkpoint_retry"], PRIMARY),
    FILE_CHECKPOINT_RETRY: target_basis_id(EVALUATION_SOURCES["file_judgment_pilot"], PRIMARY),
    FILE_JUDGMENT_PILOT: target_basis_id(EVALUATION_SOURCES["file_judgment_run"], PRIMARY),
    FILE_JUDGMENT_RUN: target_basis_id(EVALUATION_SOURCES["file_scope_pilot"], PRIMARY),
    FILE_SCOPE_PILOT: target_basis_id(EVALUATION_SOURCES["file_scope_retest"], PRIMARY),
    FILE_SCOPE_RETEST: target_basis_id(EVALUATION_SOURCES["file_scope_run"], PRIMARY),
    FILE_SCOPE_RUN: target_basis_id(EVALUATION_SOURCES["file_segmented_evaluation"], PRIMARY),
    FILE_SEGMENTED_RUN: target_basis_id(EVALUATION_SOURCES["file_capture_retest"], PRIMARY),
    FILE_APPROVAL_WITHDRAWAL: target_basis_id(
        EVALUATION_SOURCES["file_staged_qualification"], PRIMARY
    ),
    FILE_STAGED_QUALIFICATION: target_basis_id(
        EVALUATION_SOURCES["file_release_qualification"], PRIMARY
    ),
    FILE_RELEASE_QUALIFICATION: target_basis_id(
        EVALUATION_SOURCES["file_release_replacement"], PRIMARY
    ),
    FILE_RELEASE_REPLACEMENT: target_basis_id(EVALUATION_SOURCES["file_release_sealing"], PRIMARY),
    FILE_RELEASE_SEALING: target_basis_id(EVALUATION_SOURCES["file_release_acceptance"], PRIMARY),
    FILE_RELEASE_ACCEPTANCE: target_basis_id(EVALUATION_SOURCES["file_release_final"], PRIMARY),
    FILE_RELEASE_FINAL: target_basis_id(EVALUATION_SOURCES["file_release_supplement"], PRIMARY),
    FILE_RELEASE_SUPPLEMENT: target_basis_id(
        EVALUATION_SOURCES["file_release_supplement_replacement"], PRIMARY
    ),
}


def receipt_owner(primary_id: UUID) -> UUID:
    """A replacement has its own authorization but shares the one durable use and receipt."""
    if primary_id == REPLACEMENT_PRIMARY_ID:
        return target_basis_id(EVALUATION_SOURCES["file_evaluation"], PRIMARY)
    if primary_id == SUPERSEDED_FILE_RUNS[FILE_CHECKPOINT_RUN]:
        return target_basis_id(EVALUATION_SOURCES["file_case_checkpoint"], PRIMARY)
    return primary_id


def first_evaluation_case(run_id: UUID) -> str:
    if run_id in FILE_RELEASE_SUPPLEMENTS:
        return "file_verify-N03"
    return "file_verify-S09" if run_id in WITHDRAWAL_SLOTS else "file_verify-N02"


PRIMARY_BASIS_IDS = frozenset(
    target_basis_id(source, PRIMARY)
    for source in (SOURCE, *EVALUATION_SOURCES.values(), *FORMAL_SOURCES.values())
)


class BusinessOpening(FrozenContract):
    @property
    def source(self) -> str:
        raise NotImplementedError

    @property
    def primary_id(self) -> UUID:
        return target_basis_id(self.source, PRIMARY)

    @property
    def use_id(self) -> UUID:
        return uuid5(receipt_owner(self.primary_id), "first-send")

    @property
    def access_id(self) -> UUID:
        return uuid5(receipt_owner(self.primary_id), "provider-access")


def _require_window(scope: AssetScopeContract, start: datetime, end: datetime) -> None:
    if (
        scope.organization_id is None
        or scope.workspace_id is None
        or not timedelta(0) < end - start <= timedelta(days=1)
    ):
        raise ValueError("First business approval needs an isolated scope and bounded window")


class FirstBusinessApproval(BusinessOpening):
    # A deployment can consume each approved slot once across all Runs and restarts.
    # Omitting the field retains the original signed ADR-015 evidence bytes.
    slot: EvaluationSlot | None = Field(default=None, exclude_if=lambda value: value is None)
    scope: AssetScopeContract
    run_id: UUID
    release_id: UUID
    candidate_checksum: Checksum
    suite_id: UUID
    suite_version: PositiveInteger
    suite_checksum: Checksum
    requester_id: UUID
    executor_id: UUID
    human_approval: TaskAgentHumanAssignment
    observed_at: AwareDatetime
    expires_at: AwareDatetime

    @property
    def source(self) -> str:
        return EVALUATION_SOURCES[self.slot] if self.slot else SOURCE

    @property
    def original_id(self) -> UUID:
        return self.run_id

    @property
    def task_id(self) -> UUID:
        return uuid5(
            EVALUATION_RUN_NAMESPACE, f"{self.run_id}:1:{first_evaluation_case(self.run_id)}"
        )

    @model_validator(mode="after")
    def bounded(self) -> Self:
        _require_window(self.scope, self.observed_at, self.expires_at)
        if self.run_id in STAGED_FILE_RUNS and (
            self.slot != STAGED_FILE_RUNS[self.run_id]
            or self.expires_at - self.observed_at > timedelta(hours=6)
        ):
            raise ValueError(
                "The staged qualification requires one exact opening of at most six hours"
            )
        if (self.run_id in WITHDRAWAL_SLOTS and self.slot != WITHDRAWAL_SLOTS[self.run_id]) or (
            self.slot
            and self.slot in PINNED_FILE_RUNS
            and self.run_id != PINNED_FILE_RUNS[self.slot]
        ):
            raise ValueError("The opening decision names one exact file evaluation Run")
        return self


class FormalFirstBusinessApproval(BusinessOpening):
    """Private deployment pin of a Task already registered through the business interface."""

    slot: Literal["file_formal", "file_formal_replacement"]
    scope: AssetScopeContract
    task_id: UUID
    employee_id: UUID
    release_id: UUID
    candidate_checksum: Checksum
    requester_id: UUID
    executor_id: UUID
    goal_input: PayloadReference
    source_input: PayloadReference
    input_digest: Checksum
    # The original binding covers the successful publication and exact activation receipt.
    binding_checksum: Checksum
    observed_at: AwareDatetime
    expires_at: AwareDatetime

    @property
    def source(self) -> str:
        return FORMAL_SOURCES[self.slot]

    @property
    def original_id(self) -> UUID:
        return self.task_id

    @model_validator(mode="after")
    def bounded(self) -> Self:
        _require_window(self.scope, self.observed_at, self.expires_at)
        if self.goal_input.artifact_id == self.source_input.artifact_id:
            raise ValueError("Formal opening needs distinct selected goal and source files")
        return self


class FirstBusinessBasis(FrozenContract):
    profile: Literal["gridcrew.m3.first-business-basis.v1"] = "gridcrew.m3.first-business-basis.v1"
    approval: FirstBusinessApproval | FormalFirstBusinessApproval
    target: ModelTargetDescriptor

    @property
    def observed_at(self) -> datetime:
        return self.approval.observed_at

    @property
    def expires_at(self) -> datetime:
        return self.approval.expires_at

    @property
    def identity(self) -> UUID:
        return target_basis_id(self.approval.source, self.target.target_key)

    @model_validator(mode="after")
    def fixed_target(self) -> Self:
        target = self.target
        if (
            (target.target_key, target.model)
            not in {(PRIMARY, "gpt-6.1-terra"), (STANDBY, "gpt-6-luna")}
            or target.provider_profile != "openai_global_chat_v1"
            or target.base_url != "https://api.openai.com/v1"
            or target.credential_ref != "env:OPENAI_API_KEY"
            or target.credential_binding_id.version != 4
            or target.region != "global"
            or target.thinking != "none"
        ):
            raise ValueError("First business approval requires the approved OpenAI inventory")
        return self

"""Verify the four real, persisted evaluation results for the S7 evidence bundle.

This is a read-only join of original media, not a scorer or execution engine.
It never fills a missing result and cannot issue whole-M3 acceptance.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
from gridcrew_application.evaluation_observers import packaged_observer_code
from gridcrew_application.evaluation_results import validate_result_source
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.evaluation_queries import EvaluationCollectionView
from gridcrew_contracts.evaluation_results import EvaluationResultView
from gridcrew_contracts.evaluation_runs import EvaluationRunReceipt, EvaluationRunSnapshot
from gridcrew_domain.assembly import payload_checksum
from pydantic import Field, model_validator

Role = Literal["source_cite", "file_verify", "delivery_review", "file_verify_second_version"]
ROLES = {"source_cite", "file_verify", "delivery_review", "file_verify_second_version"}


class MediaReference(FrozenContract):
    path: str = Field(min_length=1, max_length=1024)
    sha256: Checksum

    @model_validator(mode="after")
    def safe_relative_json(self) -> MediaReference:
        p = Path(self.path)
        if (
            p.is_absolute()
            or ".." in p.parts
            or "\\" in self.path
            or "\x00" in self.path
            or p.suffix != ".json"
            or str(p) != self.path
        ):
            raise ValueError("Evaluation media requires an exact relative JSON path")
        return self


class EvaluationMedia(FrozenContract):
    role: Role
    source_sha256: Checksum
    candidate: MediaReference
    snapshot: MediaReference
    receipt: MediaReference
    collection: MediaReference
    result: MediaReference


class FourEvaluationMedia(FrozenContract):
    profile: Literal["gridcrew.m3.s7.evaluation-media.v1"]
    source_sha256: Checksum
    evaluations: tuple[EvaluationMedia, ...] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def complete_before_reading(self) -> FourEvaluationMedia:
        if {e.role for e in self.evaluations} != ROLES or any(
            e.source_sha256 != self.source_sha256 for e in self.evaluations
        ):
            raise ValueError("All four original candidates require the same exact source")
        return self


def read_media(directory: Path, reference: MediaReference) -> Any:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Evaluation media directory must be a real existing directory")
    root = directory.resolve(strict=True)
    p = root
    for part in Path(reference.path).parts:
        p /= part
        if p.is_symlink():
            raise ValueError("Evaluation media refuses symbolic links")
    if not p.is_file() or not 1 <= p.stat().st_size <= 64 * 1024 * 1024:
        raise ValueError("Evaluation media file is absent, empty or oversized")
    raw = p.read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference.sha256:
        raise ValueError("Evaluation original media checksum changed")
    return json.loads(raw)


def verify_evaluations(directory: Path, bundle: FourEvaluationMedia) -> dict[str, Any]:
    verifier = case_judgment_verifier_checksum(usage_based=True)
    current_rules = evaluation_rules(packaged_observer_code(), usage_based=True)
    rows: list[dict[str, Any]] = []
    cases: set[str] | None = None
    tasks: set[str] = set()
    employees: dict[str, str] = {}
    policies: set[str] = set()
    rules: set[str] = set()
    for item in bundle.evaluations:
        candidate = AssemblyCandidateView.model_validate(read_media(directory, item.candidate))
        snapshot = EvaluationRunSnapshot.model_validate(read_media(directory, item.snapshot))
        receipt = EvaluationRunReceipt.model_validate(read_media(directory, item.receipt))
        collection = EvaluationCollectionView.model_validate(read_media(directory, item.collection))
        result = EvaluationResultView.model_validate(read_media(directory, item.result))
        position = "file_verify" if item.role == "file_verify_second_version" else item.role
        if (
            snapshot.position_key != position
            or snapshot.rules != current_rules
            or receipt.run_id != snapshot.run_id
            or receipt.checksum != payload_checksum(snapshot.model_dump(mode="json"))
            or snapshot.candidate.object_id != candidate.release_id
            or snapshot.candidate.version != candidate.snapshot.release_version
            or snapshot.candidate.checksum != candidate.checksum
            or snapshot.employee_id != candidate.snapshot.employee_id
            or result.freshness != "same_as_current_sources"
            or result.judgment.status != "passed"
            or result.judgment.profile != "gridcrew.evaluation.run-judgment.v2"
            or result.judgment.verifier_checksum != verifier
            or collection.run_id != snapshot.run_id
            or collection.run_checksum != receipt.checksum
            or collection.native is None
            or collection.native.status != "completed"
        ):
            raise ValueError("Evaluation is not the current complete real candidate result")
        validate_result_source(EvaluationRunReadRecord(snapshot, receipt), result)
        own_cases = {v.case_id for v in snapshot.cases}
        own_tasks = {str(v.task_id) for v in receipt.tasks}
        if (cases is not None and own_cases != cases) or tasks & own_tasks:
            raise ValueError("Evaluation case cohorts differ or actual Task identities overlap")
        cases = own_cases
        tasks |= own_tasks
        employees[item.role] = str(snapshot.employee_id)
        if candidate.snapshot.content.model_policy is None:
            raise ValueError("Real evaluation candidate requires its frozen model policy")
        policies.add(
            payload_checksum(candidate.snapshot.content.model_policy.model_dump(mode="json"))
        )
        rules.add(payload_checksum(snapshot.rules.model_dump(mode="json")))
        if not all(v.model_send_count > 0 for v in result.judgment.cases if v.normal_routing_case):
            raise ValueError("Normal cases require their actual model sends")
        rows.append(
            {
                "role": item.role,
                "run_id": str(snapshot.run_id),
                "candidate_id": str(candidate.release_id),
                "employee_id": str(snapshot.employee_id),
                "result_id": str(result.receipt.document.result_id),
                "result_checksum": result.receipt.document.result_checksum,
                "case_runs": len(result.judgment.cases),
                "rounds": len(result.judgment.rounds),
            }
        )
    if (
        len({r["run_id"] for r in rows}) != 4
        or len({r["candidate_id"] for r in rows}) != 4
        or len(set(employees.values())) != 3
        or employees["file_verify"] != employees["file_verify_second_version"]
        or len(tasks) != 720
        or len(policies) != 1
        or len(rules) != 1
    ):
        raise ValueError("Four candidates must preserve three employees and one model/rules basis")
    return {
        "evaluation_bundle_passed": True,
        "source_sha256": bundle.source_sha256,
        "verifier_checksum": verifier,
        "actual_case_runs": 720,
        "evaluations": rows,
        "whole_M3_acceptance": False,
        "s8_independent_acceptance": "not_issued",
    }

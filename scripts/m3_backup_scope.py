"""Original M3 resource proof for the shared four-database/S3 restore engine.

The M2 CLI and its project allowlist are unchanged. M3 requires the existing
official runtime plan and original exact container/network/image proof; no
prefix-only ownership or authorization is inferred from a project name.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gridcrew_contracts.runtime_namespace_directory import RuntimeNamespaceDirectory
from sqlalchemy import text

from scripts import m1_backup_restore as common
from scripts import m2_backup_restore as shared
from scripts.m3_application_support import original_infrastructure, original_resources, private_json
from scripts.m3_runtime_support import SERVICES, RuntimePack


@dataclass(frozen=True, slots=True)
class OriginalM3BackupGuard:
    pack: RuntimePack
    resources: dict[str, Any]

    @classmethod
    def from_references(
        cls, infrastructure_plan: Path, resources: Path, *, root: Path
    ) -> OriginalM3BackupGuard:
        pack = original_infrastructure(infrastructure_plan, root=root)
        proof = original_resources(resources, pack)
        return cls(pack, proof)

    def __call__(
        self, environment: shared.Environment, *, temporal_running: bool = False
    ) -> dict[str, Any]:
        project = self.pack.plan["project"]
        if environment.project != project:
            # Empty targets must still pass the existing M2 verification allowlist.
            return shared._guard(environment, temporal_running=temporal_running)
        current = self.original_inventory()
        return shared.persistent_service_guard(
            environment, current, temporal_running=temporal_running
        )

    def original_inventory(self) -> dict[str, dict[str, Any]]:
        """Verify identity without requiring stopped writers, e.g. after exact restoration."""
        project = self.pack.plan["project"]
        current = shared.containers_for_verified_project(project)
        if set(current) != set(SERVICES):
            raise shared.BackupError("original M3 persistent service inventory differs")
        package = hashlib.sha256(str(self.pack.directory).encode()).hexdigest()
        for name, value in current.items():
            labels = value["labels"]
            expected = self.resources["containers"][name]
            networks = value["networks"]
            if (
                value["id"] != expected["id"]
                or value["image_id"] != expected["image_id"]
                or value["image"] != expected["reference"]
                or labels.get("gridcrew.m3.runtime.run") != self.pack.plan["run"]
                or labels.get("gridcrew.m3.runtime.package") != package
                or set(networks) != {self.pack.plan["network"]}
                or networks[self.pack.plan["network"]]["NetworkID"] != self.resources["network_id"]
            ):
                raise shared.BackupError("original M3 container, image or network proof differs")
        return current


REQUIRED_M3_TABLES = {
    "position_template_versions",
    "employee_releases",
    "skill_versions",
    "workflow_definition_versions",
    "tool_versions",
    "connector_versions",
    "model_policy_versions",
    "autonomy_policy_versions",
    "memory_policy_versions",
    "data_scope_policy_versions",
    "prompt_template_versions",
    "dataset_versions",
    "dataset_fixtures",
    "evaluation_case_inputs",
    "suite_versions",
    "evaluation_runs",
    "evaluation_results",
    "model_calls",
    "model_call_attempts",
    "model_budget_reservations",
    "artifacts",
    "evidence",
}
_SCORE_TABLES = ("evaluation_results", "evaluation_round_results", "evaluation_case_results")


def _require_score_rows(rows: Mapping[str, int], before_first_score: bool) -> None:
    if before_first_score:
        if any(rows.get(name) != 0 for name in _SCORE_TABLES):
            raise shared.BackupError(
                "A pre-score cut requires all three original result tables empty"
            )
    elif rows.get("evaluation_results", 0) < 1:
        raise shared.BackupError("M3 formal evaluation results are absent")


async def require_source_score_rows(database: str, *, before_first_score: bool) -> None:
    """Check eligibility before creating restore media; the final manifest is checked again."""
    engine = common._database_engine(database)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            flags = (
                (
                    await connection.execute(
                        text("""
                SELECT EXISTS (SELECT 1 FROM evaluation_results) AS evaluation_results,
                       EXISTS (SELECT 1 FROM evaluation_round_results) AS evaluation_round_results,
                       EXISTS (SELECT 1 FROM evaluation_case_results) AS evaluation_case_results
            """)
                    )
                )
                .mappings()
                .one()
            )
            _require_score_rows(
                {name: int(flags[name]) for name in _SCORE_TABLES}, before_first_score
            )
    finally:
        await engine.dispose()


def reviewed_probe_namespaces(probe: Path, directory: Path, business: str) -> dict[str, str]:
    """Bind the original synthetic probe registration to the archived cluster name/ID list."""
    record = private_json(probe)
    namespace = record.get("namespace")
    if (
        record.get("status") != "real_Temporal_same_worker_native_heartbeat_probe_passed"
        or record.get("label") != "synthetic_timing_probe_not_M3_evaluation"
        or type(record.get("models")) is not int
        or record["models"] != 0
        or not isinstance(namespace, str)
        or not re.fullmatch(r"gridcrew-m3-heartbeat-probe-[0-9a-f]{32}", namespace)
    ):
        raise shared.BackupError("original synthetic heartbeat probe receipt is required")
    listing = private_json(directory)
    if listing.get("profile") != "gridcrew.runtime.namespace-directory.v1":
        raise shared.BackupError("original typed namespace directory is required")
    registered = RuntimeNamespaceDirectory.model_validate(listing)
    ids = {row.name: str(row.namespace_id) for row in registered.entries}
    if not {business, namespace} <= ids.keys() or ids.keys() - {
        business,
        namespace,
        "temporal-system",
        "default",
    }:
        raise shared.BackupError("archived directory contains an unrelated or missing namespace")
    return ids


def require_m3_cut(manifest: dict[str, Any], *, before_first_score: bool = False) -> None:
    """Check M3 material is present; shared restore verifies every table and blob."""
    if manifest.get("schema") != shared.SCHEMA:
        raise shared.BackupError("M3 restore must use the actual shared coordinated media")
    tables = manifest["databases"]["gridcrew"]["snapshot"]["tables"]
    required = REQUIRED_M3_TABLES - {"evaluation_results"}
    if not required <= set(tables) or any(tables[name]["rows"] < 1 for name in required):
        raise shared.BackupError(
            "M3 registry, employee, evaluation or call/budget facts are absent"
        )
    _require_score_rows(
        {name: tables[name]["rows"] for name in _SCORE_TABLES if "rows" in tables.get(name, {})},
        before_first_score,
    )
    if manifest["object_store"]["object_count"] < 1 or not manifest["artifact_objects"]:
        raise shared.BackupError("M3 original Artifact/Evidence object media is absent")


async def restored_evaluation_files(database: str) -> dict[str, int]:
    """Every available ArtifactVersion has already been byte-verified by shared.restore_backup."""
    engine = common._database_engine(database)
    query = text("""
        WITH files AS (
            SELECT tenant_id, artifact_id, artifact_version FROM dataset_fixtures
            UNION
            SELECT tenant_id, artifact_id, artifact_version FROM evaluation_case_inputs
        )
        SELECT count(*) AS files,
               count(*) FILTER (WHERE a.storage_status = 'available') AS available,
               coalesce(sum(a.size_bytes), 0)::bigint AS bytes
        FROM files f LEFT JOIN artifact_versions a
          ON (a.tenant_id, a.artifact_id, a.version) =
             (f.tenant_id, f.artifact_id, f.artifact_version)
    """)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            row = (await connection.execute(query)).one()
            if not row.files or row.files != row.available:
                raise shared.BackupError(
                    "Restored evaluation inputs or fixture files are unavailable"
                )
            return {"files": row.files, "bytes": row.bytes}
    finally:
        await engine.dispose()

"""Original M3 resource proof for the shared four-database/S3 restore engine.

The M2 CLI and its project allowlist are unchanged. M3 requires the existing
official runtime plan and original exact container/network/image proof; no
prefix-only ownership or authorization is inferred from a project name.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import m2_backup_restore as shared
from scripts.m3_application_support import original_infrastructure, original_resources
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
    "evaluation_runs",
    "evaluation_results",
    "model_calls",
    "model_call_attempts",
    "model_budget_reservations",
    "artifacts",
    "evidence",
}


def require_m3_cut(manifest: dict[str, Any]) -> None:
    """Check M3 material is present; shared restore verifies every table and blob."""
    if manifest.get("schema") != shared.SCHEMA:
        raise shared.BackupError("M3 restore must use the actual shared coordinated media")
    tables = manifest["databases"]["gridcrew"]["snapshot"]["tables"]
    if not REQUIRED_M3_TABLES <= set(tables) or any(
        tables[name]["rows"] < 1 for name in REQUIRED_M3_TABLES
    ):
        raise shared.BackupError(
            "M3 registry, employee, evaluation or call/budget facts are absent"
        )
    if manifest["object_store"]["object_count"] < 1 or not manifest["artifact_objects"]:
        raise shared.BackupError("M3 original Artifact/Evidence object media is absent")

"""Immutable local executor provisioning intent and append-only operation receipts."""

from __future__ import annotations

import fcntl
import hmac
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import SecretStr

from scripts.m3_application_support import canonical, checksum, private_json
from scripts.m3_application_support import metadata as application_metadata
from scripts.m3_database_support import ROOT, source_fingerprint, write_private
from scripts.m3_executor_preparation import ExecutorPreparation
from scripts.m3_executor_preparation import load as load_intent
from scripts.m3_executor_preparation import metadata as intent_metadata

REASON = "M3 独立执行身份准备；模型、校准、Worker、前端和资金登记保持关闭"
STEPS = frozenset({"client", "identity", "policy", "role", "assignment"})


class ProvisioningStopped(ValueError):
    def __init__(
        self, code: str, *, step: str | None = None, http_status: int | None = None
    ) -> None:
        super().__init__(code)
        self.code, self.step, self.http_status = code, step, http_status


def metadata(
    directory: Path, intent_path: Path, request_id: UUID, *, root: Path = ROOT
) -> dict[str, Any]:
    if request_id.version != 4:
        raise ValueError("one explicit provisioning request UUID4 is required")
    intent = load_intent(intent_path, root=root)
    refs = intent.references
    return {
        "schema_version": 1,
        "kind": "m3_independent_executor_provisioning",
        "root": str(root),
        "directory": str(directory),
        "source_sha256": source_fingerprint(root),
        "request_id": str(request_id),
        "intent_plan": str(intent_path),
        "intent_plan_sha256": checksum(intent_path),
        "tenant_id": refs["tenant_id"],
        "organization_id": refs["organization_id"],
        "requester_principal_id": refs["requester_principal_id"],
        "collector_principal_id": refs["collector_principal_id"],
        "executor_profile": intent.plan["proposed_executor"],
        "credential_file": str(directory / "executor-client.json"),
        "credential_reference": (directory / "executor-client.json").as_uri() + "#/client_secret",
        "operation_key_prefix": "m3-executor:" + str(request_id) + ":",
        "reason": REASON,
        "planned_persistent_objects": 5,
        "verification_scope": {
            "organization_ids": [refs["organization_id"]],
            "workspace_ids": [refs["workspace_id"]],
        },
        "default_mode": "offline_review",
        "write_mode_requires_explicit_apply": True,
        "unknown_outcome_requires_explicit_recover": True,
        "funding_method": "GET",
        "funding_path": intent.plan["funding"]["path"],
        "funding_enrollment_enabled": False,
        "models_enabled": False,
        "calibration_enabled": False,
        "workers_started": False,
        "frontend_started": False,
        "provider_credentials_read": False,
        "runtime_readiness_claimed": False,
    }


@dataclass(frozen=True, repr=False)
class ProvisioningPack:
    directory: Path
    plan: dict[str, Any]
    checksum: str
    intent: ExecutorPreparation = field(repr=False)
    recovery_intent: Path | None = None


def load(path: Path, *, root: Path = ROOT, recovery_intent: Path | None = None) -> ProvisioningPack:
    directory = path.absolute().parent
    info = directory.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("provisioning requires an owned private directory")
    plan = private_json(path)
    intent_path = Path(plan["intent_plan"])
    if not intent_path.is_absolute():
        raise ValueError("provisioning must explicitly reference its original intent")
    if recovery_intent is not None:
        return load_recovery(path, plan, recovery_intent, root=root)
    expected = metadata(directory, intent_path, UUID(plan["request_id"]), root=root)
    if canonical(plan) != canonical(expected):
        raise ValueError("provisioning source, scope or original intent changed")
    return ProvisioningPack(directory, plan, checksum(path), load_intent(intent_path, root=root))


def load_recovery(
    path: Path, plan: dict[str, Any], current_intent: Path, *, root: Path = ROOT
) -> ProvisioningPack:
    """Bind current code to the unchanged original request, never replace its provenance."""
    if not current_intent.is_absolute():
        raise ValueError("explicit current-source recovery intent required")
    intent = load_intent(current_intent, root=root)
    original_path = Path(plan["intent_plan"])
    original = private_json(original_path)
    historical_source = plan["source_sha256"]
    if (
        not isinstance(historical_source, str)
        or re.fullmatch(r"[a-f0-9]{64}", historical_source) is None
        or checksum(original_path) != plan["intent_plan_sha256"]
        or original["preparation_source_sha256"] != historical_source
        or original["directory"] != str(original_path.parent)
    ):
        raise ValueError("original recovery intent provenance changed")
    application_path = Path(original["application_plan"])
    application = private_json(application_path)
    expected_application = application_metadata(
        application_path.parent,
        Path(application["infrastructure_plan"]),
        Path(application["original_resources"]),
        root=root,
    )
    expected_application["application_source_sha256"] = historical_source
    if (
        checksum(application_path) != original["application_plan_sha256"]
        or canonical(application) != canonical(expected_application)
        or application["infrastructure_plan_sha256"] != intent.application.infrastructure.checksum
    ):
        raise ValueError("original recovery application provenance changed")
    expected_original = intent_metadata(
        original_path.parent,
        Path(intent.plan["application_plan"]),
        Path(intent.plan["actual_prerequisite_references"]),
        root=root,
    )
    expected_original.update(
        preparation_source_sha256=historical_source,
        application_plan=str(application_path),
        application_plan_sha256=checksum(application_path),
    )
    if canonical(original) != canonical(expected_original):
        raise ValueError("original recovery intent scope differs from current intent")
    expected_plan = metadata(path.parent, current_intent, UUID(plan["request_id"]), root=root)
    expected_plan.update(
        source_sha256=historical_source,
        intent_plan=str(original_path),
        intent_plan_sha256=checksum(original_path),
        executor_profile=original["proposed_executor"],
    )
    if canonical(plan) != canonical(expected_plan):
        raise ValueError("original recovery request, credential path or scope changed")
    pack = ProvisioningPack(path.parent, plan, checksum(path), intent, current_intent)
    if not any(Journal(pack).started(step) for step in STEPS):
        raise ValueError("cross-source recovery requires an original sending attempt")
    return pack


def revalidate(pack: ProvisioningPack) -> None:
    current = load(pack.directory / "plan.json", recovery_intent=pack.recovery_intent)
    if current.checksum != pack.checksum:
        raise ProvisioningStopped("original_provisioning_plan_changed")


def prepare(intent: Path, output: Path, *, root: Path = ROOT) -> dict[str, Any]:
    if (
        output.exists()
        or output.is_symlink()
        or not output.parent.is_dir()
        or any(p.is_symlink() for p in output.parents)
    ):
        raise ValueError("provisioning output must be new under an existing non-symlink parent")
    output = output.absolute()
    value = metadata(output, intent.absolute(), uuid4(), root=root)
    output.mkdir(mode=0o700)
    write_private(output / "plan.json", json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    return value


@contextmanager
def operation_lock(pack: ProvisioningPack) -> Iterator[None]:
    descriptor = os.open(
        pack.directory / "operation.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ProvisioningStopped("private_kernel_lock_required")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProvisioningStopped("provisioning_process_already_active") from None
        yield
    finally:
        os.close(descriptor)


@dataclass(repr=False)
class Journal:
    pack: ProvisioningPack = field(repr=False)

    @property
    def directory(self) -> Path:
        path = self.pack.directory / "operations"
        if not path.exists():
            path.mkdir(mode=0o700)
        if (
            path.is_symlink()
            or path.stat().st_uid != os.getuid()
            or stat.S_IMODE(path.stat().st_mode) != 0o700
        ):
            raise ProvisioningStopped("private_operation_directory_required")
        return path

    def expected_intent(self, step: str, request: dict[str, Any]) -> dict[str, Any]:
        if step not in STEPS:
            raise ProvisioningStopped("unknown_provisioning_step")
        return {"plan_checksum": self.pack.checksum, "step": step, "request": request}

    def intent(self, step: str, request: dict[str, Any]) -> None:
        value = self.expected_intent(step, request)
        path = self.directory / ("intent-" + step + ".json")
        if path.exists() or path.is_symlink():
            if canonical(private_json(path)) != canonical(value):
                raise ProvisioningStopped("original_request_intent_changed", step=step)
        else:
            write_private(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def events(self, step: str, kind: str) -> list[dict[str, Any]]:
        if step not in STEPS or kind not in {"attempt", "result"}:
            raise ProvisioningStopped("unknown_operation_receipt")
        paths = list(self.directory.glob(kind + "-" + step + "-*.json"))
        if len(paths) > 256:
            raise ProvisioningStopped("operation_receipt_limit", step=step)
        values = [private_json(p) for p in paths]
        if any(
            v.get("plan_checksum") != self.pack.checksum
            or v.get("step") != step
            or v.get("kind") != kind
            or not isinstance(v.get("attempt"), str)
            or re.fullmatch(r"[0-9a-f]{32}", v["attempt"]) is None
            or p.name != kind + "-" + step + "-" + v["attempt"] + ".json"
            for p, v in zip(paths, values, strict=True)
        ):
            raise ProvisioningStopped("operation_receipt_source_changed", step=step)
        if kind == "result":
            attempts = {v["attempt"] for v in self.events(step, "attempt")}
            if any(v["attempt"] not in attempts for v in values):
                raise ProvisioningStopped("original_attempt_receipt_required", step=step)
        return values

    def started(self, step: str) -> bool:
        return bool(self.events(step, "attempt"))

    def result(self, step: str) -> dict[str, Any] | None:
        values = self.events(step, "result")
        if not values:
            return None
        bodies = [v["result"] for v in values]
        if any(canonical(v) != canonical(bodies[0]) for v in bodies):
            raise ProvisioningStopped("original_results_disagree", step=step)
        if not isinstance(bodies[0], dict):
            raise ProvisioningStopped("invalid_original_result", step=step)
        return dict(bodies[0])

    def attempt(self, step: str) -> str:
        if step not in STEPS:
            raise ProvisioningStopped("unknown_provisioning_step")
        token = uuid4().hex
        value = {
            "kind": "attempt",
            "plan_checksum": self.pack.checksum,
            "step": step,
            "attempt": token,
            "started_at": datetime.now(UTC).isoformat(),
        }
        write_private(
            self.directory / ("attempt-" + step + "-" + token + ".json"),
            json.dumps(value, indent=2) + "\n",
        )
        return token

    def finish(self, step: str, token: str, result: dict[str, Any]) -> None:
        if token not in {v["attempt"] for v in self.events(step, "attempt")}:
            raise ProvisioningStopped("original_attempt_receipt_required", step=step)
        value = {
            "kind": "result",
            "plan_checksum": self.pack.checksum,
            "step": step,
            "attempt": token,
            "result": result,
        }
        write_private(
            self.directory / ("result-" + step + "-" + token + ".json"),
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        )


def client_payload(pack: ProvisioningPack) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(canonical(pack.plan["executor_profile"]["client"]))
    value["attributes"] = {
        "gridcrew.m3.provisioning_request_id": pack.plan["request_id"],
        "gridcrew.m3.provisioning_plan_sha256": pack.checksum,
        "gridcrew.m3.tenant_id": pack.plan["tenant_id"],
    }
    return value


def credential(pack: ProvisioningPack, client_id: str, subject: str, secret: SecretStr) -> str:
    """Store or compare the owned IdP secret without hashing, rendering or rotating it."""
    value = {
        "schema_version": 1,
        "kind": "m3_local_executor_client_credential",
        "client_id": pack.plan["executor_profile"]["client"]["clientId"],
        "client_uuid": client_id,
        "issuer": pack.intent.plan["oidc_issuer"],
        "external_subject": subject,
        "client_secret": secret.get_secret_value(),
    }
    path = Path(pack.plan["credential_file"])
    if path.exists() or path.is_symlink():
        prior = private_json(path)
        if (
            set(prior) != set(value)
            or {k: v for k, v in prior.items() if k != "client_secret"}
            != {k: v for k, v in value.items() if k != "client_secret"}
            or not isinstance(prior["client_secret"], str)
            or not hmac.compare_digest(prior["client_secret"], value["client_secret"])
        ):
            raise ProvisioningStopped("owned_client_credential_changed")
    else:
        write_private(path, json.dumps(value, indent=2) + "\n")
    return str(pack.plan["credential_reference"])

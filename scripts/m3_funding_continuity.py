"""Review original funding offline; explicit enrollment never resets accounts or enables models."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2 as httpx
from gridcrew_contracts.model_budget_enrollment import (
    FUNDING_AUTHORIZATION,
    FUNDING_PROFILE,
    ModelBudgetPoolEnrollment,
    funding_enrollment_request_digest,
)

from scripts import m3_funding_database as database
from scripts.m3_application_support import canonical, checksum, private_json
from scripts.m3_database_support import ROOT, source_fingerprint, write_private
from scripts.m3_executor_preparation import ExecutorPreparation
from scripts.m3_executor_preparation import load as load_intent
from scripts.m3_executor_sessions import HumanSession, bounded, human_session
from scripts.m3_funding_database import FundingStopped
from scripts.serve_m3_application import observe as observe_infrastructure

CANONICAL_ANCHOR = ROOT / ".tools/m3-funding/m3-acceptance-v1.source.json"
READ_PATH = "/api/v1/model-budget-pools/m3-acceptance-v1/enrollment"
WRITE_PATH = "/api/v1/model-budget-pools/m3-acceptance-v1/enrollments"
SERVER_KEY = "m3-funding-pool:enroll:v1"


def metadata(directory: Path, intent_path: Path, *, root: Path = ROOT) -> dict[str, Any]:
    intent = load_intent(intent_path, root=root)
    return {
        "schema_version": 1,
        "kind": "m3_original_funding_continuity",
        "directory": str(directory),
        "root": str(root),
        "source_sha256": source_fingerprint(root),
        "intent_plan": str(intent_path),
        "intent_plan_sha256": checksum(intent_path),
        "tenant_id": intent.references["tenant_id"],
        "requester_principal_id": intent.references["requester_principal_id"],
        "profile_key": FUNDING_PROFILE,
        "authorization_reference": FUNDING_AUTHORIZATION,
        "canonical_source_anchor": str(CANONICAL_ANCHOR),
        "read_path": READ_PATH,
        "explicit_enrollment_path": WRITE_PATH,
        "enrollment_body": {},
        "server_operation_key": SERVER_KEY,
        "enrollment_request_digest": funding_enrollment_request_digest(
            UUID(intent.references["tenant_id"])
        ),
        "limits_cny": {"total": "500", "daily": "100", "round": "30", "task": "1"},
        "default_mode": "offline_review",
        "explicit_modes": ["inspect", "enroll", "recover"],
        "funding_enrollment_default_enabled": False,
        "reset_or_second_source_supported": False,
        "models_enabled": False,
        "calibration_enabled": False,
        "workers_started": False,
        "frontend_started": False,
        "provider_credentials_read": False,
        "runtime_readiness_claimed": False,
    }


@dataclass(frozen=True, repr=False)
class FundingPack:
    directory: Path
    plan: dict[str, Any]
    checksum: str
    intent: ExecutorPreparation = field(repr=False)


def private_directory(path: Path) -> None:
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise FundingStopped("funding_directory_cannot_traverse_symlinks")
    info = path.stat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise FundingStopped("owned_private_funding_directory_required")


def load(path: Path, *, root: Path = ROOT) -> FundingPack:
    directory = path.absolute().parent
    private_directory(directory)
    plan = private_json(path)
    intent_path = Path(plan["intent_plan"])
    if not intent_path.is_absolute() or canonical(plan) != canonical(
        metadata(directory, intent_path, root=root)
    ):
        raise FundingStopped("funding_plan_source_scope_or_limits_changed")
    return FundingPack(directory, plan, checksum(path), load_intent(intent_path, root=root))


def prepare(intent: Path, output: Path, *, root: Path = ROOT) -> dict[str, Any]:
    if (
        output.exists()
        or output.is_symlink()
        or not output.parent.is_dir()
        or any(p.is_symlink() for p in output.parents)
    ):
        raise FundingStopped("new_private_funding_output_required")
    output = output.absolute()
    value = metadata(output, intent.absolute(), root=root)
    output.mkdir(mode=0o700)
    write_private(output / "plan.json", json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    return value


@contextmanager
def source_lock() -> Iterator[None]:
    directory = CANONICAL_ANCHOR.parent
    if not directory.exists():
        directory.mkdir(mode=0o700)
    private_directory(directory)
    descriptor = os.open(
        directory / "operation.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise FundingStopped("original_funding_kernel_lock_required")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FundingStopped("original_funding_process_already_active") from None
        yield
    finally:
        os.close(descriptor)


def source_anchor(pack: FundingPack, snapshot: dict[str, Any], *, create: bool) -> bool:
    expected = {
        "schema_version": 1,
        "kind": "m3_canonical_original_funding_source",
        "profile_key": FUNDING_PROFILE,
        "tenant_id": pack.plan["tenant_id"],
        "authorization_reference": FUNDING_AUTHORIZATION,
        "source": snapshot["source"],
    }
    if CANONICAL_ANCHOR.exists() or CANONICAL_ANCHOR.is_symlink():
        private_directory(CANONICAL_ANCHOR.parent)
        if canonical(private_json(CANONICAL_ANCHOR)) != canonical(expected):
            raise FundingStopped("canonical_original_funding_source_changed")
        return True
    if create:
        private_directory(CANONICAL_ANCHOR.parent)
        write_private(CANONICAL_ANCHOR, json.dumps(expected, indent=2) + "\n")
        return True
    return False


async def read_api(human: HumanSession) -> tuple[int, dict[str, Any] | None]:
    response = await human.request("GET", READ_PATH)
    if response.status_code == 200:
        receipt = ModelBudgetPoolEnrollment.model_validate(response.json()).model_dump(mode="json")
        return 200, receipt
    if response.status_code == 404:
        return 404, None
    raise FundingStopped("original_funding_read_denied_or_unavailable")


def prior_attempts(pack: FundingPack, source_sha256: str) -> list[Path]:
    paths = list(pack.directory.glob("attempt-*.json"))
    if len(paths) > 64:
        raise FundingStopped("funding_recovery_attempt_limit")
    for path in paths:
        value = private_json(path)
        if (
            value.get("plan_checksum") != pack.checksum
            or value.get("source_sha256") != source_sha256
            or value.get("server_operation_key") != SERVER_KEY
            or value.get("request_digest") != pack.plan["enrollment_request_digest"]
            or value.get("body") != {}
        ):
            raise FundingStopped("original_funding_attempt_changed")
    return paths


async def operate(
    pack: FundingPack, *, mode: str, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    if mode not in {"inspect", "enroll", "recover"}:
        raise FundingStopped("explicit_funding_mode_required")
    before = await database.observe(pack.intent.application)
    async with human_session(pack.intent, transport=transport) as human:
        status, receipt = await read_api(human)
        state = database.inspect(before, pack.plan["tenant_id"], status, receipt)
        anchor_present = source_anchor(pack, before, create=False)
        sent = False
        if mode != "inspect":
            # The CLI holds the global source lock through this operation. No API is
            # contacted on a different source, and an untrusted 404 never means free funds.
            private_directory(CANONICAL_ANCHOR.parent)
            attempts = prior_attempts(pack, database.digest(before["source"]))
            if state == "not_enrolled" and attempts and mode != "recover":
                raise FundingStopped("explicit_original_funding_recovery_required")
            load(pack.directory / "plan.json")
            anchor_present = source_anchor(pack, before, create=True)
            if state == "not_enrolled":
                marker = {
                    "plan_checksum": pack.checksum,
                    "source_sha256": database.digest(before["source"]),
                    "server_operation_key": SERVER_KEY,
                    "request_digest": pack.plan["enrollment_request_digest"],
                    "body": {},
                    "started_at": datetime.now(UTC).isoformat(),
                }
                write_private(
                    pack.directory / ("attempt-" + uuid4().hex + ".json"),
                    json.dumps(marker, indent=2) + "\n",
                )
                sent = True
                try:
                    response = await bounded(
                        human.client,
                        "POST",
                        human.api + WRITE_PATH,
                        headers={
                            "Origin": human.web,
                            "X-CSRF-Token": human.principal.csrf_token,
                            "Idempotency-Key": SERVER_KEY,
                        },
                        json={},
                    )
                except httpx.HTTPError:
                    raise FundingStopped("funding_enrollment_outcome_unknown") from None
                if response.status_code != 200:
                    raise FundingStopped("funding_enrollment_not_confirmed")
                original = ModelBudgetPoolEnrollment.model_validate(response.json()).model_dump(
                    mode="json"
                )
                if (
                    original["tenant_id"] != pack.plan["tenant_id"]
                    or original["created_by"] != pack.plan["requester_principal_id"]
                ):
                    raise FundingStopped("funding_enrollment_actor_changed")
                status, receipt = await read_api(human)
                if canonical(receipt) != canonical(original):
                    raise FundingStopped("original_funding_response_not_recovered")
        after = await database.observe(pack.intent.application)
        database.require_preserved(before, after)
        state = database.inspect(after, pack.plan["tenant_id"], status, receipt)
        if mode != "inspect" and state != "original_enrollment_verified":
            raise FundingStopped("original_funding_enrollment_unverified")
        if state == "original_enrollment_verified" and before["rows"]["pools"]:
            if canonical(before["rows"]) != canonical(after["rows"]):
                raise FundingStopped("existing_funding_enrollment_changed")
        source_anchor(pack, after, create=False)
        load(pack.directory / "plan.json")
        result = {
            "status": state,
            "mode": mode,
            "enrollment_api_request_sent": sent,
            "canonical_source_bound": anchor_present,
            "original_receipt": receipt,
            "before": database.summary(before),
            "after": database.summary(after),
            "accounts_and_holds_preserved": True,
            "models_enabled": False,
            "calibration_enabled": False,
            "workers_started": False,
            "frontend_started": False,
            "provider_credentials_read": False,
            "model_run_ready": False,
        }
    result["browser_session_revoked"] = human.revoked
    return result


def execute(pack: FundingPack, *, mode: str) -> dict[str, Any]:
    path = pack.directory / ("execution-" + uuid4().hex + ".json")
    result: dict[str, Any] = {
        "status": "failed",
        "mode": mode,
        "plan_checksum": pack.checksum,
        "started_at": datetime.now(UTC).isoformat(),
        "model_calls": 0,
        "workers_started": False,
        "frontend_started": False,
        "provider_credentials_read": False,
    }

    def run() -> None:
        observe_infrastructure(pack.intent.application)
        load(pack.directory / "plan.json")
        result["observation"] = asyncio.run(operate(pack, mode=mode))
        result["status"] = result["observation"]["status"]

    try:
        if mode == "inspect":
            run()
        elif mode in {"enroll", "recover"}:
            with source_lock():
                run()
        else:
            raise FundingStopped("explicit_funding_mode_required")
    except Exception as error:
        result["error_type"] = type(error).__name__
        if isinstance(error, FundingStopped):
            result["stop_code"] = error.code
        raise
    finally:
        result["finished_at"] = datetime.now(UTC).isoformat()
        write_private(path, json.dumps(result, indent=2) + "\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--intent-plan", type=Path)
    parser.add_argument("--output", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inspect", action="store_true")
    modes.add_argument("--enroll", action="store_true")
    modes.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    try:
        mode = (
            "inspect"
            if args.inspect
            else "enroll"
            if args.enroll
            else "recover"
            if args.recover
            else None
        )
        if args.intent_plan and args.output and not args.plan and mode is None:
            prepare(args.intent_plan, args.output)
            print("Original funding continuation prepared offline; nothing enrolled.")
            return
        if not args.plan or args.intent_plan or args.output:
            parser.error("use --intent-plan/--output to prepare, or --plan with an explicit mode")
        pack = load(args.plan)
        if mode is None:
            print("Original funding plan reviewed offline; no source bound or service contacted.")
        else:
            execute(pack, mode=mode)
            print("Original funding checked; no model, calibration or worker started.")
    except Exception as error:
        code = error.code if isinstance(error, FundingStopped) else type(error).__name__
        print(f"Funding continuity stopped ({code}); original facts retained, no automatic retry.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

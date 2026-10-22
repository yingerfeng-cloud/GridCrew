"""Explicit software fixtures and HTTP ports; no real identity, funding or model acceptance."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import httpx2 as httpx
import pytest
from gridcrew_contracts.model_budget_enrollment import ModelBudgetPoolEnrollment

from scripts import m3_executor_observation as observation
from scripts import m3_executor_preparation as preparation
from scripts.m3_application_support import checksum
from scripts.m3_database_support import ROOT, write_private
from tests.test_m3_application_preparation import Prepared
from tests.test_m3_application_preparation import prepared as prepared


@pytest.fixture
def executor(prepared: Prepared, tmp_path: Path) -> preparation.ExecutorPreparation:
    application = prepared.pack
    directory = tmp_path / "references"
    directory.mkdir(mode=0o700)
    tenant, collector, requester = str(uuid4()), str(uuid4()), str(uuid4())
    collectors = [
        {"purpose": purpose, "tenant_id": tenant, "service_identity_id": collector, "version": 1}
        for purpose in ("model", "capability", "delivery")
    ]
    write_private(
        directory / "collectors.json", json.dumps({"schema_version": 1, "collectors": collectors})
    )
    references = {
        "schema_version": 1,
        "kind": "observed_calibration_prerequisite_references",
        **dict.fromkeys(preparation.OFF_FLAGS, False),
        "application_plan": str(application.directory / "plan.json"),
        "application_plan_sha256": checksum(application.directory / "plan.json"),
        "application_source_sha256": application.plan["application_source_sha256"],
        "original_infrastructure_plan": str(application.infrastructure.directory / "plan.json"),
        "original_infrastructure_plan_sha256": application.infrastructure.checksum,
        "tenant_id": tenant,
        "organization_id": str(uuid4()),
        "workspace_id": str(uuid4()),
        "requester_principal_id": requester,
        "collector_principal_id": str(uuid4()),
        "collector_organization_assignment_id": str(uuid4()),
        "collector_organization_assignment_version": 1,
        "collectors_manifest": str(directory / "collectors.json"),
        "collectors": collectors,
        "associated_release": {
            "id": str(uuid4()),
            "employee_id": str(uuid4()),
            "release_version": 1,
            "checksum": "2" * 64,
            "source_kind": "acceptance_import",
            "status": "executable",
            "m3_publication_qualification": False,
        },
        "remaining_prerequisites": [
            "independent_executor",
            "canonical_funding",
            "specific_calibration_run",
        ],
    }
    write_private(directory / "references.json", json.dumps(references))
    output = tmp_path / "executor-intent"
    preparation.prepare(application.directory / "plan.json", directory / "references.json", output)
    return preparation.load(output / "plan.json")


def forbidden(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("offline intent must not perform service I/O")


def test_default_review_has_no_service_io_or_credentials(
    executor: preparation.ExecutorPreparation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(observation, "observe_infrastructure", forbidden)
    monkeypatch.setattr(sys, "argv", ["observe", "--plan", str(executor.directory / "plan.json")])
    observation.main()
    assert "reviewed offline" in capsys.readouterr().out
    assert [p.name for p in executor.directory.iterdir()] == ["plan.json"]
    assert executor.directory.stat().st_mode & 0o777 == 0o700
    assert (executor.directory / "plan.json").stat().st_mode & 0o777 == 0o600
    text = (executor.directory / "plan.json").read_text()
    assert all(
        value not in text and value not in repr(executor)
        for value in executor.application.infrastructure.private.values()
    )
    assert executor.plan["proposed_executor"]["principal_id"] is None
    assert executor.plan["proposed_executor"]["policy_actions"] == list(
        preparation.EXECUTOR_ACTIONS
    )
    assert (
        executor.plan["funding"]["method"] == "GET"
        and executor.plan["funding"]["enrollment_post_enabled"] is False
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema_version", True),
        ("identity_or_iam_writes_enabled", True),
        ("models_enabled", True),
        ("models_enabled", 0),
        ("workers_started", True),
        ("preparation_source_sha256", "0" * 64),
        ("api_openapi_canonical_sha256", "0" * 64),
        ("api_base_url", "https://unreviewed.invalid"),
        ("unknown_approval", True),
    ],
)
def test_plan_changes_rejected_before_any_io(
    executor: preparation.ExecutorPreparation, key: str, value: Any
) -> None:
    path = executor.directory / "plan.json"
    data = copy.deepcopy(executor.plan)
    data[key] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        preparation.load(path)


@pytest.mark.parametrize(
    "field,value",
    [
        ("models_enabled", True),
        ("is_executable_calibration_plan", True),
        ("funding_enrolled", True),
        ("provider_credentials_read", 0),
        ("schema_version", True),
        ("collector_organization_assignment_version", True),
        ("original_infrastructure_plan_sha256", "0" * 64),
        ("tenant_id", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_observed_reference_cannot_upgrade_qualification(
    executor: preparation.ExecutorPreparation, field: str, value: Any
) -> None:
    path = Path(executor.plan["actual_prerequisite_references"])
    data = copy.deepcopy(executor.references)
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        preparation.load(executor.directory / "plan.json")


def test_existing_credential_file_or_duplicate_plan_members_rejected(
    executor: preparation.ExecutorPreparation,
) -> None:
    credential = executor.directory / "executor-client.json"
    write_private(credential, "{}")
    with pytest.raises(ValueError, match="credential"):
        preparation.load(executor.directory / "plan.json")
    credential.unlink()
    plan = executor.directory / "plan.json"
    plan.write_text('{"schema_version":1,' + plan.read_text()[1:])
    with pytest.raises(ValueError, match="duplicate"):
        preparation.load(plan)


@dataclass
class SyntheticHttp:
    pack: preparation.ExecutorPreparation
    funding_status: int = 404
    foreign_form: bool = False
    foreign_callback: bool = False
    wrong_principal: bool = False
    existing_client: bool = False
    mismatched_contract: bool = False
    revoke_session: bool = True
    session_revoked: bool = False
    requests: list[httpx.Request] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        api, issuer = self.pack.plan["api_base_url"], self.pack.plan["oidc_issuer"]
        refs, host = self.pack.references, self.pack.application.infrastructure.host
        path = request.url.path
        if path == "/openapi.json":
            contract = (
                {}
                if self.mismatched_contract
                else json.loads((ROOT / "packages/ts/contracts/openapi.json").read_text())
            )
            return httpx.Response(200, json=contract)
        if path == "/auth/login":
            params = {
                "state": "test-state",
                "code_challenge_method": "S256",
                "client_id": "gridcrew-web",
                "redirect_uri": api + "/auth/callback",
            }
            return httpx.Response(
                302,
                headers={
                    "location": issuer + "/protocol/openid-connect/auth?" + urlencode(params),
                    "set-cookie": "gridcrew_login_binding=test-binding; Path=/auth; HttpOnly",
                },
            )
        if path.endswith("/protocol/openid-connect/auth"):
            action = (
                "https://unreviewed.invalid/steal"
                if self.foreign_form
                else issuer + "/login-actions/authenticate"
            )
            return httpx.Response(
                200,
                text='<form id="kc-form-login" action="' + action + '"></form>',
                headers={
                    "set-cookie": (
                        "AUTH_SESSION_ID=test-idp-cookie; "
                        "Path=/realms/gridcrew-local; Secure; HttpOnly"
                    )
                },
            )
        if path.endswith("/login-actions/authenticate"):
            assert request.method == "POST"
            assert "AUTH_SESSION_ID=test-idp-cookie" in request.headers["cookie"]
            target = (
                "https://unreviewed.invalid/auth/callback"
                if self.foreign_callback
                else api + "/auth/callback"
            )
            return httpx.Response(
                302, headers={"location": target + "?code=test-code&state=test-state"}
            )
        if path == "/auth/callback":
            return httpx.Response(
                302,
                headers={
                    "location": host["GRIDCREW_WEB_BASE_URL"],
                    "set-cookie": "gridcrew_session=test-session-cookie; HttpOnly; Path=/",
                },
            )
        if path == "/api/v1/me":
            if self.session_revoked:
                return httpx.Response(401, json={"error": {"code": "synthetic-session-revoked"}})
            return httpx.Response(
                200,
                json={
                    "principal_id": str(uuid4())
                    if self.wrong_principal
                    else refs["requester_principal_id"],
                    "actor_type": "human",
                    "display_name": "Synthetic human",
                    "selected_tenant_id": refs["tenant_id"],
                    "tenants": [],
                    "csrf_token": "test-csrf-token",
                },
            )
        if path == "/api/v1/me/authorization-scope":
            return httpx.Response(
                200,
                json={
                    "tenant_id": refs["tenant_id"],
                    "action_candidates": list(preparation.EXECUTOR_ACTIONS),
                    "organization_ids": [],
                    "workspace_ids": [],
                    "policy_versions": [],
                },
            )
        if path.startswith("/api/v1/service-identities/"):
            return httpx.Response(
                200,
                json={
                    "id": refs["collectors"][0]["service_identity_id"],
                    "tenant_id": refs["tenant_id"],
                    "principal_id": refs["collector_principal_id"],
                    "business_key": "local-service",
                    "display_name": "Synthetic collector",
                    "purpose": "software-only port",
                    "status": "active",
                    "version": 1,
                },
            )
        if path.startswith("/api/v1/employee-releases/"):
            r = refs["associated_release"]
            return httpx.Response(
                200,
                json={
                    **{k: v for k, v in r.items() if k != "m3_publication_qualification"},
                    "tenant_id": refs["tenant_id"],
                    "workflow_type": "DigitalEmployeeTaskWorkflow",
                    "workflow_build_id": "gridcrew-m2-file-verifier-v1",
                    "workflow_contract_version": 1,
                    "input_schema": {},
                    "output_schema": {},
                    "policy_references": [],
                    "dependency_manifest": {},
                },
            )
        if path == self.pack.plan["funding"]["path"]:
            if self.funding_status == 200:
                value = ModelBudgetPoolEnrollment(
                    tenant_id=refs["tenant_id"],
                    created_by=refs["requester_principal_id"],
                    created_at=datetime(2026, 10, 22, tzinfo=UTC),
                )
                return httpx.Response(200, json=value.model_dump(mode="json"))
            return httpx.Response(
                self.funding_status,
                json={"error": {"code": "synthetic-funding-source-unavailable"}},
            )
        if path == "/auth/logout":
            assert request.headers["x-csrf-token"] == "test-csrf-token"
            assert request.headers["origin"] == host["GRIDCREW_WEB_BASE_URL"]
            self.session_revoked = self.revoke_session
            return httpx.Response(200, json={"revoked": self.revoke_session})
        if path == "/realms/master/protocol/openid-connect/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "test-master-access-token",
                    "refresh_token": "test-master-refresh-token",
                },
            )
        if path == "/admin/realms/gridcrew-local/clients":
            assert (
                request.method == "GET" and request.url.params["clientId"] == preparation.CLIENT_ID
            )
            return httpx.Response(
                200,
                json=[{"id": str(uuid4()), "clientId": preparation.CLIENT_ID}]
                if self.existing_client
                else [],
            )
        if path == "/realms/master/protocol/openid-connect/logout":
            return httpx.Response(204)
        raise AssertionError("unplanned HTTP operation")


@pytest.mark.parametrize("status", [403, 404, 422, 503])
async def test_missing_or_failed_funding_only_observed_never_enrolled(
    executor: preparation.ExecutorPreparation, status: int
) -> None:
    port = SyntheticHttp(executor, funding_status=status)
    result = await observation.inspect_api(executor, transport=httpx.MockTransport(port.handle))
    assert result["funding"] == {
        "http_status": status,
        "available": False,
        "enrollment_attempted": False,
    }
    assert result["executor_client"]["present"] is False and result["model_run_ready"] is False
    assert result["browser_session_revoked"] is True
    assert not any(
        r.method == "POST"
        and (r.url.path.startswith("/api/v1/") or r.url.path.startswith("/admin/"))
        for r in port.requests
    )
    text = json.dumps(result)
    assert not any(
        secret in text
        for secret in (
            *executor.application.infrastructure.private.values(),
            "test-csrf-token",
            "test-master-access-token",
            "test-master-refresh-token",
            "test-session-cookie",
            "test-code",
        )
    )


async def test_existing_unowned_executor_client_is_not_adopted(
    executor: preparation.ExecutorPreparation,
) -> None:
    port = SyntheticHttp(executor, existing_client=True)
    result = await observation.inspect_api(executor, transport=httpx.MockTransport(port.handle))
    assert result["executor_client"] == {
        "present": True,
        "created": False,
        "adopted": False,
        "conflict_requires_original_creation_receipt": True,
    }


async def test_existing_original_receipt_does_not_prove_balance_or_canonical_source(
    executor: preparation.ExecutorPreparation,
) -> None:
    port = SyntheticHttp(executor, funding_status=200)
    result = await observation.inspect_api(executor, transport=httpx.MockTransport(port.handle))
    assert result["funding"]["http_status"] == 200
    assert result["funding"]["original_receipt"]["tenant_id"] == executor.references["tenant_id"]
    assert result["funding"]["canonical_database_or_remaining_balance_proven"] is False
    assert result["canonical_original_budget_proven"] is False
    assert result["model_run_ready"] is False


@pytest.mark.parametrize(
    "condition", ["foreign_form", "foreign_callback", "wrong_principal", "mismatched_contract"]
)
async def test_origin_identity_and_contract_changes_stop_without_asset_writes(
    executor: preparation.ExecutorPreparation, condition: str
) -> None:
    port = SyntheticHttp(executor)
    setattr(port, condition, True)
    with pytest.raises(ValueError):
        await observation.inspect_api(executor, transport=httpx.MockTransport(port.handle))
    assert all(request.url.host != "unreviewed.invalid" for request in port.requests)
    assert not any(
        r.method == "POST"
        and (r.url.path.startswith("/api/v1/") or r.url.path.startswith("/admin/"))
        for r in port.requests
    )
    if condition == "wrong_principal":
        assert any(r.url.path == "/auth/logout" for r in port.requests)
    if condition in {"foreign_form", "mismatched_contract"}:
        assert not any(r.url.path.endswith("/login-actions/authenticate") for r in port.requests)


async def test_response_byte_limit_is_enforced_before_processing() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 65)),
        trust_env=False,
    ) as client:
        with pytest.raises(ValueError, match="byte limit"):
            await observation.bounded(client, "GET", "http://127.0.0.1:18888", maximum=64)


async def test_logout_http_success_does_not_hide_unrevoked_session(
    executor: preparation.ExecutorPreparation,
) -> None:
    port = SyntheticHttp(executor, revoke_session=False)
    with pytest.raises(ValueError, match="not revoked"):
        await observation.inspect_api(executor, transport=httpx.MockTransport(port.handle))
    assert not any(request.url.path.startswith("/admin/") for request in port.requests)


def test_native_observation_failure_preserves_safe_failed_receipt(
    executor: preparation.ExecutorPreparation, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("test-secret never rendered in receipt")

    monkeypatch.setattr(observation, "observe_infrastructure", fail)
    with pytest.raises(ValueError):
        observation.observe(executor)
    paths = list(executor.directory.glob("observation-*/result.json"))
    assert len(paths) == 1
    result = json.loads(paths[0].read_text())
    assert result["status"] == "failed" and result["error_type"] == "ValueError"
    assert "test-secret" not in paths[0].read_text()
    assert (
        result["identity_or_iam_writes"]
        == result["funding_enrollment_writes"]
        == result["model_calls"]
        == 0
    )

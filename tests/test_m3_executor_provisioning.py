"""Software-only stateful HTTP/fault ports; these do not prove real executor registration."""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2 as httpx
import pytest
from gridcrew_application.policy import policy_checksum
from pydantic import SecretStr

from scripts import m3_application_support as application_support
from scripts import m3_executor_preparation as preparation
from scripts import m3_executor_provisioning as provisioning
from scripts import m3_executor_provisioning_support as support
from scripts.m3_application_support import canonical, private_json
from scripts.m3_executor_preparation import CLIENT_ID, EXECUTOR_ACTIONS, ExecutorPreparation
from scripts.m3_executor_sessions import human_session, idp_session
from scripts.prepare_m3_application import prepare as prepare_application
from tests.test_m3_executor_preparation import SyntheticHttp, forbidden
from tests.test_m3_executor_preparation import executor as executor
from tests.test_m3_executor_preparation import prepared as prepared


@pytest.fixture
def pack(executor: ExecutorPreparation, tmp_path: Path) -> support.ProvisioningPack:
    output = tmp_path / "provisioning"
    support.prepare(executor.directory / "plan.json", output)
    return support.load(output / "plan.json")


@dataclass
class ProvisioningHttp(SyntheticHttp):
    client_value: dict[str, Any] | None = None
    client_id: str = field(default_factory=lambda: str(uuid4()))
    subject: str = field(default_factory=lambda: str(uuid4()))
    principal: str = field(default_factory=lambda: str(uuid4()))
    secret: str = field(default_factory=lambda: uuid4().hex)
    lose_client_response: bool = False
    persist_client: bool = True
    lose_api_response: str | None = None
    foreign_location: bool = False
    extra_permission: bool = False
    wrong_org: bool = False
    wrong_workspace: bool = False
    wrong_service_policy: bool = False
    extra_workspace: str | None = None
    extra_workspace_fault: str | None = None
    scope_reads: int = 0
    changed_policy_version: bool = False
    mutated_identity_read: bool = False
    fail_logout: bool = False
    api_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    api_intents: dict[str, tuple[str, str]] = field(default_factory=dict)
    api_effects: int = 0
    client_effects: int = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/auth/login":
            self.session_revoked = False
        if path == "/auth/logout" and self.fail_logout:
            self.requests.append(request)
            return httpx.Response(503)
        if path == "/admin/realms/gridcrew-local/clients":
            self.requests.append(request)
            if method == "GET":
                assert request.url.params["clientId"] == CLIENT_ID
                return httpx.Response(
                    200, json=[] if self.client_value is None else [self.client_value]
                )
            assert method == "POST"
            if self.persist_client:
                assert self.client_value is None
                self.client_value = {**json.loads(request.content), "id": self.client_id}
                self.client_effects += 1
            if self.lose_client_response:
                raise httpx.ReadTimeout("synthetic secret in transport error", request=request)
            origin = self.pack.plan["oidc_issuer"].removesuffix("/realms/gridcrew-local")
            location = (
                "https://unreviewed.invalid/client"
                if self.foreign_location
                else origin + path + "/" + self.client_id
            )
            return httpx.Response(201, headers={"Location": location})
        if path.endswith("/service-account-user"):
            self.requests.append(request)
            assert (
                path
                == "/admin/realms/gridcrew-local/clients/"
                + self.client_id
                + "/service-account-user"
            )
            return httpx.Response(
                200,
                json={
                    "id": self.subject,
                    "username": "service-account-" + CLIENT_ID,
                    "enabled": True,
                },
            )
        if path.endswith("/client-secret"):
            self.requests.append(request)
            assert method == "GET"
            return httpx.Response(200, json={"type": "secret", "value": self.secret})
        if path == "/realms/gridcrew-local/protocol/openid-connect/token":
            self.requests.append(request)
            assert method == "POST" and self.secret.encode() in request.content
            return httpx.Response(200, json={"access_token": "synthetic-executor-token"})
        if request.headers.get("authorization") == "Bearer synthetic-executor-token":
            if path == "/api/v1/me/authorization-scope":
                self.requests.append(request)
                self.scope_reads += 1
                return httpx.Response(
                    200,
                    json={
                        "tenant_id": self.pack.references["tenant_id"],
                        "action_candidates": [
                            *EXECUTOR_ACTIONS,
                            *(["role:manage"] if self.extra_permission else []),
                        ],
                        "organization_ids": [
                            str(uuid4())
                            if self.wrong_org
                            else self.pack.references["organization_id"]
                        ],
                        "workspace_ids": [
                            str(uuid4())
                            if self.wrong_workspace
                            else self.pack.references["workspace_id"],
                            *([self.extra_workspace] if self.extra_workspace else []),
                            *(
                                [str(uuid4())]
                                if self.extra_workspace_fault == "changed" and self.scope_reads > 1
                                else []
                            ),
                        ],
                        "policy_versions": [
                            (
                                str(uuid4())
                                if self.wrong_service_policy
                                else self.api_results["policy"]["policy"]["id"]
                            )
                            + ":1"
                        ],
                    },
                )
            if path == self.pack.plan["funding"]["path"]:
                self.requests.append(request)
                return httpx.Response(403)
        paths = {
            "/api/v1/service-identities": "identity",
            "/api/v1/permission-policies": "policy",
            "/api/v1/access-roles": "role",
            "/api/v1/role-assignments": "assignment",
        }
        if method == "POST" and path in paths:
            self.requests.append(request)
            step = paths[path]
            key = request.headers["idempotency-key"]
            assert request.headers["x-csrf-token"] == "test-csrf-token"
            body = json.loads(request.content)
            intent = path, canonical(body)
            if key in self.api_intents:
                assert self.api_intents[key] == intent
            else:
                self.api_intents[key] = intent
                tenant, identifier = self.pack.references["tenant_id"], str(uuid4())
                if step == "identity":
                    result = {
                        "id": identifier,
                        "tenant_id": tenant,
                        "principal_id": self.principal,
                        **{k: body[k] for k in ("business_key", "display_name", "purpose")},
                        "status": "active",
                        "version": 1,
                    }
                elif step == "policy":
                    document = {
                        k: body[k] for k in ("effect", "actions", "conditions", "schema_version")
                    }
                    result = {
                        "policy": {
                            "id": identifier,
                            "tenant_id": tenant,
                            "business_key": body["business_key"],
                            "current_version": 1,
                        },
                        "version": {
                            "policy_id": identifier,
                            "version": 1,
                            **document,
                            "checksum": policy_checksum(**document),
                        },
                    }
                elif step == "role":
                    result = {
                        "id": identifier,
                        "tenant_id": tenant,
                        **{k: body[k] for k in ("business_key", "name", "policy_bindings")},
                        "status": "active",
                        "version": 1,
                    }
                else:
                    result = {
                        "id": identifier,
                        "tenant_id": tenant,
                        **{k: v for k, v in body.items() if k != "reason"},
                        "status": "active",
                        "version": 1,
                    }
                self.api_results[step] = result
                self.api_effects += 1
            if self.lose_api_response == step:
                raise httpx.ReadTimeout("synthetic secret in transport error", request=request)
            return httpx.Response(201, json=self.api_results[step])
        if method == "GET":
            if self.extra_workspace and path == "/api/v1/workspaces/" + self.extra_workspace:
                self.requests.append(request)
                if self.extra_workspace_fault == "missing":
                    return httpx.Response(404)
                return httpx.Response(
                    200,
                    json={
                        "id": str(uuid4())
                        if self.extra_workspace_fault == "identity"
                        else self.extra_workspace,
                        "tenant_id": str(uuid4())
                        if self.extra_workspace_fault == "tenant"
                        else self.pack.references["tenant_id"],
                        "organization_id": str(uuid4())
                        if self.extra_workspace_fault == "organization"
                        else self.pack.references["organization_id"],
                        "business_key": "synthetic-extra-workspace",
                        "name": "Synthetic candidate workspace",
                        "status": "disabled"
                        if self.extra_workspace_fault == "disabled"
                        else "active",
                        "version": 1,
                    },
                )
            for base, step in paths.items():
                if step not in self.api_results:
                    continue
                original = self.api_results[step]
                object_value = original["policy"] if step == "policy" else original
                if path == base + "/" + object_value["id"]:
                    self.requests.append(request)
                    result = copy.deepcopy(object_value)
                    if step == "identity" and self.mutated_identity_read:
                        result["version"] = 2
                    return httpx.Response(200, json=result)
                if step == "policy" and path == base + "/" + object_value["id"] + "/versions":
                    self.requests.append(request)
                    return httpx.Response(
                        200,
                        json={
                            "items": [] if self.changed_policy_version else [original["version"]],
                            "total": 1,
                        },
                    )
        return super().handle(request)


def transport(port: ProvisioningHttp) -> httpx.MockTransport:
    return httpx.MockTransport(port.handle)


def business_posts(port: ProvisioningHttp) -> list[httpx.Request]:
    return [
        r
        for r in port.requests
        if r.method == "POST" and r.url.path.startswith(("/api/v1/", "/admin/"))
    ]


def credential_exists(pack: support.ProvisioningPack) -> bool:
    return Path(pack.plan["credential_file"]).exists()


def credential_bytes(pack: support.ProvisioningPack) -> bytes:
    return Path(pack.plan["credential_file"]).read_bytes()


def assert_private_credential(pack: support.ProvisioningPack, expected: str) -> None:
    path = Path(pack.plan["credential_file"])
    assert private_json(path)["client_secret"] == expected
    assert path.stat().st_mode & 0o777 == 0o600


def test_offline_review_creates_neither_credentials_nor_locks(
    pack: support.ProvisioningPack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(provisioning, "execute", forbidden)
    monkeypatch.setattr(sys, "argv", ["provision", "--plan", str(pack.directory / "plan.json")])
    provisioning.main()
    assert "reviewed offline" in capsys.readouterr().out
    assert [p.name for p in pack.directory.iterdir()] == ["plan.json"]
    assert pack.plan["planned_persistent_objects"] == 5
    assert pack.plan["funding_method"] == "GET" and pack.plan["funding_enrollment_enabled"] is False


@pytest.mark.parametrize(
    "key,value",
    [
        ("planned_persistent_objects", 6),
        ("funding_method", "POST"),
        ("funding_enrollment_enabled", True),
        ("models_enabled", True),
        ("calibration_enabled", True),
        ("workers_started", True),
        ("source_sha256", "0" * 64),
        ("schema_version", True),
        ("credential_file", "/unreviewed/client.json"),
        ("unreviewed", True),
    ],
)
def test_plan_tampering_fails_closed(pack: support.ProvisioningPack, key: str, value: Any) -> None:
    path = pack.directory / "plan.json"
    data = copy.deepcopy(pack.plan)
    data[key] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        support.load(path)


async def test_full_five_object_software_registration_uses_actual_ids_and_private_secret(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent)
    result = await provisioning.provision(pack, recover=False, transport=transport(port))
    assert port.client_effects == 1 and port.api_effects == 4 and len(business_posts(port)) == 5
    reference = result["reference"]
    assert (
        reference["principal_id"] == port.principal
        and reference["external_subject"] == port.subject
    )
    assert reference["service_identity_id"] == port.api_results["identity"]["id"]
    assert result["browser_session_revoked"] is True and result["idp_admin_session_closed"] is True
    assert result["funding_get_http_status"] == 404 and reference["model_run_ready"] is False
    secret_file = Path(pack.plan["credential_file"])
    assert_private_credential(pack, port.secret)
    assert not (pack.intent.directory / "executor-client.json").exists()
    assert port.secret not in json.dumps(result) and port.secret not in repr(pack)
    for path in pack.directory.rglob("*.json"):
        if path != secret_file:
            assert all(
                secret not in path.read_text()
                for secret in (
                    port.secret,
                    "synthetic-executor-token",
                    "test-master-access-token",
                    "test-csrf-token",
                    *pack.intent.application.infrastructure.private.values(),
                )
            )
    assert not any(r.method != "GET" and "model-budget-pools" in r.url.path for r in port.requests)
    assert all(r.url.host == "127.0.0.1" for r in port.requests)


async def test_completed_recovery_keeps_original_references_and_no_duplicate_effects(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent)
    original = await provisioning.provision(pack, recover=False, transport=transport(port))
    reference_bytes = (pack.directory / "executor-reference.json").read_bytes()
    with pytest.raises(support.ProvisioningStopped, match="explicit_recovery"):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    port.funding_status = 200
    recovered = await provisioning.provision(pack, recover=True, transport=transport(port))
    assert (
        original["reference"] == recovered["reference"]
        and recovered["funding_get_http_status"] == 200
    )
    assert (pack.directory / "executor-reference.json").read_bytes() == reference_bytes
    assert port.client_effects == 1 and port.api_effects == 4 and len(business_posts(port)) == 5


async def test_idp_response_lost_recovers_only_owned_original_client(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent, lose_client_response=True)
    with pytest.raises(support.ProvisioningStopped, match="client_creation_outcome_unknown"):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert not credential_exists(pack) and port.api_effects == 0
    original = next((pack.directory / "operations").glob("attempt-client-*.json")).read_bytes()
    port.lose_client_response = False
    await provisioning.provision(pack, recover=True, transport=transport(port))
    assert (
        next((pack.directory / "operations").glob("attempt-client-*.json")).read_bytes() == original
    )
    assert port.client_effects == 1 and port.api_effects == 4 and len(business_posts(port)) == 5


async def test_keycloak_disabled_userinfo_default_recovers_without_recreating_client(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent, lose_client_response=True)
    with pytest.raises(support.ProvisioningStopped, match="client_creation_outcome_unknown"):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert port.client_value is not None
    port.client_value["protocolMappers"][0]["config"]["userinfo.token.claim"] = "false"
    port.lose_client_response = False
    recovered = await provisioning.provision(pack, recover=True, transport=transport(port))
    assert recovered["reference"]["client_uuid"] == port.client_id
    assert port.client_effects == 1 and port.api_effects == 4
    assert len(support.Journal(pack).events("client", "attempt")) == 1


@pytest.mark.parametrize(
    "config",
    [
        {"userinfo.token.claim": "true"},
        {"userinfo.token.claim": False},
        {"userinfo.token.claim": "false", "unreviewed.claim": "false"},
        {"userinfo.token.claim": "false", "included.client.audience": "another-api"},
    ],
)
def test_mapper_compatibility_still_rejects_changed_or_unknown_claims(
    pack: support.ProvisioningPack, config: dict[str, Any]
) -> None:
    value = support.client_payload(pack)
    value["id"] = str(uuid4())
    value["protocolMappers"][0]["config"].update(config)
    with pytest.raises(support.ProvisioningStopped, match="client_profile_or_ownership_changed"):
        provisioning.owned_client(pack, value)


def current_recovery_intent(
    pack: support.ProvisioningPack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    for module in (support, preparation, application_support):
        monkeypatch.setattr(module, "source_fingerprint", lambda root: "2" * 64)
    original = pack.intent.application
    application = tmp_path / "current-application"
    prepare_application(
        original.infrastructure.directory / "plan.json",
        Path(original.plan["original_resources"]),
        application,
    )
    intent = tmp_path / "current-intent"
    preparation.prepare(
        application / "plan.json",
        Path(pack.intent.plan["actual_prerequisite_references"]),
        intent,
    )
    return intent / "plan.json"


async def test_cross_source_explicit_recovery_keeps_original_plan_client_body_and_keys(
    pack: support.ProvisioningPack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = ProvisioningHttp(pack.intent, lose_client_response=True)
    with pytest.raises(support.ProvisioningStopped):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    originals = {p: p.read_bytes() for p in pack.directory.rglob("*.json")}
    current = current_recovery_intent(pack, tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        support.load(pack.directory / "plan.json")
    recovered = support.load(pack.directory / "plan.json", recovery_intent=current)
    assert recovered.checksum == pack.checksum and recovered.plan == pack.plan
    port.lose_client_response = False
    assert port.client_value is not None
    port.client_value["protocolMappers"][0]["config"]["userinfo.token.claim"] = "false"
    result = await provisioning.provision(recovered, recover=True, transport=transport(port))
    assert result["reference"]["plan_checksum"] == pack.checksum
    assert result["reference"]["credential_reference"] == pack.plan["credential_reference"]
    assert port.client_effects == 1 and port.api_effects == 4
    assert all(p.read_bytes() == value for p, value in originals.items())
    assert all(key.startswith(pack.plan["operation_key_prefix"]) for key in port.api_intents)


def test_cross_source_recovery_requires_a_real_original_sending_marker(
    pack: support.ProvisioningPack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = current_recovery_intent(pack, tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="original sending attempt"):
        support.load(pack.directory / "plan.json", recovery_intent=current)


@pytest.mark.parametrize("field", ["tenant_id", "credential_reference", "operation_key_prefix"])
def test_cross_source_recovery_rejects_changed_original_scope_or_request(
    pack: support.ProvisioningPack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    support.Journal(pack).attempt("client")
    current = current_recovery_intent(pack, tmp_path, monkeypatch)
    path = pack.directory / "plan.json"
    value = private_json(path)
    value[field] = "unreviewed"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        support.load(path, recovery_intent=current)


async def test_absent_unknown_client_is_never_blindly_recreated(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent, lose_client_response=True, persist_client=False)
    with pytest.raises(support.ProvisioningStopped):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    with pytest.raises(support.ProvisioningStopped, match="original_client_outcome_still_unknown"):
        await provisioning.provision(pack, recover=True, transport=transport(port))
    assert len(business_posts(port)) == 1 and port.client_effects == port.api_effects == 0


@pytest.mark.parametrize("step", ["identity", "policy", "role", "assignment"])
async def test_api_response_lost_recovers_with_same_original_key_body_and_ids(
    pack: support.ProvisioningPack, step: str
) -> None:
    port = ProvisioningHttp(pack.intent, lose_api_response=step)
    with pytest.raises(support.ProvisioningStopped, match="api_operation_outcome_unknown"):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    original_result = copy.deepcopy(port.api_results[step])
    port.lose_api_response = None
    await provisioning.provision(pack, recover=True, transport=transport(port))
    assert (
        port.api_results[step] == original_result
        and port.client_effects == 1
        and port.api_effects == 4
    )
    assert len(business_posts(port)) == 6
    replayed = [
        r
        for r in business_posts(port)
        if r.headers.get("idempotency-key", "").endswith(":" + step + ":v1")
    ]
    assert (
        len(replayed) == 2
        and replayed[0].content == replayed[1].content
        and replayed[0].headers["idempotency-key"] == replayed[1].headers["idempotency-key"]
    )


async def test_unknown_foreign_client_is_not_adopted_or_read_for_secret(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent, client_value={"clientId": CLIENT_ID, "id": str(uuid4())})
    with pytest.raises(support.ProvisioningStopped, match="unowned_existing_client"):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert not business_posts(port) and not any(
        r.url.path.endswith("/client-secret") for r in port.requests
    )


@pytest.mark.parametrize("mutation", ["ownership", "profile"])
async def test_changed_client_is_rejected_before_secret_and_iam(
    pack: support.ProvisioningPack, mutation: str
) -> None:
    port = ProvisioningHttp(pack.intent, lose_client_response=True)
    with pytest.raises(support.ProvisioningStopped):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert port.client_value is not None
    if mutation == "ownership":
        port.client_value["attributes"]["gridcrew.m3.provisioning_plan_sha256"] = "0" * 64
    else:
        port.client_value["standardFlowEnabled"] = True
    with pytest.raises(support.ProvisioningStopped, match="profile_or_ownership_changed"):
        await provisioning.provision(pack, recover=True, transport=transport(port))
    assert port.api_effects == 0 and not any(
        r.url.path.endswith("/client-secret") for r in port.requests
    )


async def test_changed_credential_is_not_rotated_or_overwritten(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent)
    await provisioning.provision(pack, recover=False, transport=transport(port))
    original = credential_bytes(pack)
    port.secret = uuid4().hex
    with pytest.raises(support.ProvisioningStopped, match="credential_changed"):
        await provisioning.provision(pack, recover=True, transport=transport(port))
    assert credential_bytes(pack) == original and len(business_posts(port)) == 5


async def test_new_plan_cannot_adopt_previous_plan_client(
    pack: support.ProvisioningPack, tmp_path: Path
) -> None:
    port = ProvisioningHttp(pack.intent)
    await provisioning.provision(pack, recover=False, transport=transport(port))
    output = tmp_path / "unapproved-replacement"
    support.prepare(pack.intent.directory / "plan.json", output)
    replacement = support.load(output / "plan.json")
    with pytest.raises(support.ProvisioningStopped, match="unowned_existing_client"):
        await provisioning.provision(replacement, recover=False, transport=transport(port))
    assert len(business_posts(port)) == 5 and not credential_exists(replacement)


def test_credential_symlink_is_rejected_without_following_or_overwriting(
    pack: support.ProvisioningPack, tmp_path: Path
) -> None:
    target = tmp_path / "unrelated.json"
    target.write_text("{}")
    target.chmod(0o600)
    Path(pack.plan["credential_file"]).symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        support.credential(pack, str(uuid4()), str(uuid4()), SecretStr(uuid4().hex))
    assert target.read_text() == "{}"


def test_disagreeing_operation_results_never_select_one_arbitrarily(
    pack: support.ProvisioningPack,
) -> None:
    journal = support.Journal(pack)
    for index in (1, 2):
        token = journal.attempt("identity")
        journal.finish("identity", token, {"version": index})
    with pytest.raises(support.ProvisioningStopped, match="original_results_disagree"):
        journal.result("identity")


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("extra_permission", "permissions_do_not_match"),
        ("wrong_org", "permissions_do_not_match"),
        ("wrong_workspace", "permissions_do_not_match"),
        ("wrong_service_policy", "permissions_do_not_match"),
        ("changed_policy_version", "current_policy_version_changed"),
        ("mutated_identity_read", "current_api_object_differs"),
        ("foreign_location", "unexpected_client_location"),
    ],
)
async def test_actual_scope_or_object_changes_stop_without_claiming_completion(
    pack: support.ProvisioningPack, fault: str, expected: str
) -> None:
    port = ProvisioningHttp(pack.intent)
    setattr(port, fault, True)
    with pytest.raises(support.ProvisioningStopped, match=expected):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert not (pack.directory / "executor-reference.json").exists()
    assert not any(r.url.host != "127.0.0.1" for r in port.requests)
    if fault == "foreign_location":
        assert not credential_exists(pack) and port.api_effects == 0


async def test_new_workspace_in_original_organization_is_independently_read_without_new_grants(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent, extra_workspace=str(uuid4()))
    await provisioning.provision(pack, recover=False, transport=transport(port))
    assert (pack.directory / "executor-reference.json").is_file()
    assert port.api_effects == 4 and port.client_effects == 1
    assert port.extra_workspace is not None
    reads = [r for r in port.requests if r.url.path.endswith("/" + port.extra_workspace)]
    assert len(reads) == 1 and reads[0].method == "GET"
    assert reads[0].headers.get("authorization") != "Bearer synthetic-executor-token"
    assert port.scope_reads == 2


@pytest.mark.parametrize(
    "fault", ["tenant", "organization", "disabled", "identity", "missing", "changed"]
)
async def test_additional_workspace_must_be_active_current_and_in_original_scope(
    pack: support.ProvisioningPack, fault: str
) -> None:
    port = ProvisioningHttp(pack.intent, extra_workspace=str(uuid4()), extra_workspace_fault=fault)
    with pytest.raises(ValueError):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert not (pack.directory / "executor-reference.json").exists()
    assert port.api_effects == 4 and port.client_effects == 1


@pytest.mark.parametrize("original_principal", ["requester_principal_id", "collector_principal_id"])
async def test_executor_must_differ_from_human_and_collector(
    pack: support.ProvisioningPack, original_principal: str
) -> None:
    port = ProvisioningHttp(pack.intent, principal=pack.intent.references[original_principal])
    with pytest.raises(
        support.ProvisioningStopped, match="actual_executor_identity_does_not_match"
    ):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert port.api_effects == 1


def test_kernel_lock_prevents_parallel_apply_and_symlink_or_public_inputs(
    pack: support.ProvisioningPack,
) -> None:
    with (
        support.operation_lock(pack),
        pytest.raises(support.ProvisioningStopped, match="already_active"),
        support.operation_lock(pack),
    ):
        pass
    path = pack.directory / "plan.json"
    path.chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        support.load(path)


def test_original_journal_cannot_be_changed_or_completed_without_attempt(
    pack: support.ProvisioningPack,
) -> None:
    journal = support.Journal(pack)
    journal.intent("client", {"method": "POST"})
    with pytest.raises(support.ProvisioningStopped, match="original_request_intent_changed"):
        journal.intent("client", {"method": "DELETE"})
    with pytest.raises(support.ProvisioningStopped, match="original_attempt"):
        journal.finish("client", uuid4().hex, {})
    with pytest.raises(support.ProvisioningStopped, match="unknown"):
        journal.attempt("../unreviewed")
    token = journal.attempt("client")
    journal.finish("client", token, {"client_uuid": str(uuid4())})
    result_path = next(journal.directory.glob("result-client-*.json"))
    value = private_json(result_path)
    value["plan_checksum"] = "0" * 64
    result_path.write_text(json.dumps(value))
    with pytest.raises(support.ProvisioningStopped, match="receipt_source_changed"):
        journal.result("client")


async def test_changed_source_is_rejected_before_idp_creation(
    pack: support.ProvisioningPack, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = ProvisioningHttp(pack.intent)
    monkeypatch.setattr(support, "source_fingerprint", lambda root: "0" * 64)
    with pytest.raises(ValueError, match="source, scope or original intent changed"):
        await provisioning.provision(pack, recover=False, transport=transport(port))
    assert not business_posts(port)


def test_wrapper_preserves_safe_failure_without_rendering_raw_exception(
    pack: support.ProvisioningPack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("synthetic-secret-never-archive")

    monkeypatch.setattr(provisioning, "observe_infrastructure", fail)
    with pytest.raises(ValueError):
        provisioning.execute(pack, recover=False)
    files = list(pack.directory.glob("execution-*.json"))
    assert len(files) == 1 and "synthetic-secret" not in files[0].read_text()
    assert (
        private_json(files[0])["status"] == "failed"
        and private_json(files[0])["models_started"] is False
    )


async def test_primary_failure_is_not_hidden_by_logout_failure(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent, lose_client_response=True, fail_logout=True)
    with pytest.raises(support.ProvisioningStopped, match="client_creation_outcome_unknown"):
        await provisioning.provision(pack, recover=False, transport=transport(port))


@pytest.mark.parametrize(
    "path",
    [
        "https://unreviewed.invalid/api/v1/service-identities",
        "/api/v1/../service-identities",
        "/api/v1/model-budget-pools/m3-acceptance-v1/enrollment",
    ],
)
async def test_session_rejects_unreviewed_post_paths(
    pack: support.ProvisioningPack, path: str
) -> None:
    port = ProvisioningHttp(pack.intent)
    async with human_session(pack.intent, transport=transport(port)) as session:
        with pytest.raises(ValueError):
            await session.request("POST", path, idempotency_key="stable-test-key", json={})
    assert not business_posts(port)


async def test_nested_control_readers_share_one_oidc_login_and_owner_logout(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent)
    async with human_session(pack.intent, transport=transport(port), reuse_nested=True) as owner:
        for _ in range(3):
            async with human_session(pack.intent) as reader:
                assert reader is owner and not reader.revoked
                response = await reader.client.get(reader.api + "/api/v1/me")
                assert response.status_code == 200
            assert not owner.revoked
        assert not any(r.url.path == "/auth/logout" for r in port.requests)
    assert owner.revoked
    assert sum(r.url.path == "/auth/login" for r in port.requests) == 1
    assert sum(r.url.path == "/auth/logout" for r in port.requests) == 1


@pytest.mark.parametrize("owner_first", [True, False])
async def test_original_control_session_fences_other_process_before_http(
    pack: support.ProvisioningPack, tmp_path: Path, owner_first: bool
) -> None:
    original = pack.intent
    other_directory = tmp_path / "independent-reader"
    preparation.prepare(
        Path(original.plan["application_plan"]),
        Path(original.plan["actual_prerequisite_references"]),
        other_directory,
    )
    contender = """
import asyncio
from pathlib import Path
import sys

import httpx2 as httpx

from scripts.m3_executor_preparation import load
from scripts.m3_executor_sessions import human_session


def never_request(_):
    raise AssertionError("a competing session reached HTTP")


async def run():
    try:
        async with human_session(
            load(Path(sys.argv[1])),
            transport=httpx.MockTransport(never_request),
            reuse_nested=sys.argv[2] == "owner",
        ):
            raise AssertionError("a competing session entered the API")
    except ValueError as error:
        assert str(error) == "the original API has an active control session"


asyncio.run(run())
"""
    original_http = ProvisioningHttp(original)
    async with human_session(
        original, transport=transport(original_http), reuse_nested=owner_first
    ) as first:
        competing_process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            contender,
            str(other_directory / "plan.json"),
            "reader" if owner_first else "owner",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, errors = await asyncio.wait_for(competing_process.communicate(), timeout=15)
        finally:
            if competing_process.returncode is None:
                competing_process.kill()
                await competing_process.wait()
        assert competing_process.returncode == 0, errors.decode()
        assert not first.revoked
        assert sum(r.url.path == "/auth/login" for r in original_http.requests) == 1
    assert bool(first.revoked)

    reader = preparation.load(other_directory / "plan.json")
    reader_http = ProvisioningHttp(reader)
    async with human_session(reader, transport=transport(reader_http)) as independent:
        assert not independent.revoked
    assert bool(independent.revoked)


async def test_independent_readers_share_original_api_outside_owned_capture(
    pack: support.ProvisioningPack,
) -> None:
    first, second = (ProvisioningHttp(pack.intent) for _ in range(2))
    async with human_session(pack.intent, transport=transport(first)) as a:
        async with human_session(pack.intent, transport=transport(second)) as b:
            assert a is not b and not a.revoked and not b.revoked
    assert bool(a.revoked) and bool(b.revoked)


@pytest.mark.parametrize("defect", ["scope", "plan", "transport", "revoked"])
async def test_nested_control_session_refuses_changed_binding_without_another_login(
    pack: support.ProvisioningPack,
    defect: str,
) -> None:
    port = ProvisioningHttp(pack.intent)
    async with human_session(pack.intent, transport=transport(port), reuse_nested=True) as owner:
        changed = copy.deepcopy(pack.intent)
        if defect == "scope":
            changed.references["tenant_id"] = str(uuid4())
        elif defect == "plan":
            changed.plan["api_base_url"] = "http://127.0.0.1:19"
        elif defect == "revoked":
            owner.revoked = True
        try:
            with pytest.raises(ValueError, match="one live original control session"):
                async with human_session(
                    changed, transport=transport(port) if defect == "transport" else None
                ):
                    pytest.fail("a changed session must not be borrowed")
        finally:
            owner.revoked = False
    assert owner.revoked
    assert sum(r.url.path == "/auth/login" for r in port.requests) == 1
    assert sum(r.url.path == "/auth/logout" for r in port.requests) == 1


async def test_closed_control_client_cannot_trigger_a_replacement_oidc_session(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent)
    with pytest.raises(RuntimeError):  # The owner also retains its actual logout failure.
        async with human_session(
            pack.intent, transport=transport(port), reuse_nested=True
        ) as owner:
            await owner.client.aclose()
            with pytest.raises(ValueError, match="one live original control session"):
                async with human_session(pack.intent):
                    pytest.fail("a closed owner cannot be replaced implicitly")
    assert sum(r.url.path == "/auth/login" for r in port.requests) == 1
    assert not owner.revoked


async def test_idp_session_rejects_secret_rotation_and_prefix_confusion(
    pack: support.ProvisioningPack,
) -> None:
    port = ProvisioningHttp(pack.intent)
    async with idp_session(pack.intent, transport=transport(port)) as session:
        for path in (
            "/admin/realms/gridcrew-local/clients-foreign",
            "/admin/realms/gridcrew-local/clients/" + str(uuid4()) + "/client-secret",
        ):
            with pytest.raises(ValueError):
                await session.request("POST", path, json={})
    assert not business_posts(port)

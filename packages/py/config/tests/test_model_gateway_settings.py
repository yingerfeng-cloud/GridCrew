from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from gridcrew_config import ModelGatewaySettings, load_model_gateway_settings, model_gateway
from gridcrew_config.model_targets import ModelTargetInventory
from pydantic import ValidationError

MARKER = "m3-unit-only-credential"


@pytest.fixture(autouse=True)
def clean_model_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ModelGatewaySettings.model_fields:
        monkeypatch.delenv("GRIDCREW_M3_" + name.upper(), raising=False)


def private_file(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o600)
    return path


def ready_values() -> dict[str, object]:
    return {
        "paid_calls_authorized": True,
        "egress_mode": "synthetic_non_sensitive",
        "bailian_api_key": MARKER,
        "ark_api_key": MARKER,
        "bailian_price_version": "unit-price-primary-v1",
        "ark_price_version": "unit-price-fallback-v1",
    }


def test_default_configuration_cannot_enable_paid_calls() -> None:
    settings = load_model_gateway_settings()
    assert settings.calls_enabled is False
    assert "paid_call_authorization" in settings.configuration_gaps
    assert "synthetic_egress_authorization" in settings.configuration_gaps
    assert settings.safe_status()["live_model_verified"] is False


def test_deployment_allowlist_excludes_domestic_keys_and_rejects_old_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    example = Path(__file__).resolve().parents[4] / ".env.m3.example"
    path = private_file(tmp_path / "model.env", example.read_text())
    monkeypatch.setenv("OPENAI_API_KEY", MARKER)
    monkeypatch.setenv("GRIDCREW_M3_BAILIAN_API_KEY", MARKER)
    monkeypatch.setenv("GRIDCREW_M3_ARK_API_KEY", MARKER)
    monkeypatch.setenv("GRIDCREW_M3_ALLOWED_PROVIDERS", "openai,ark,bailian")
    settings = load_model_gateway_settings(path)
    assert settings.bailian_api_key is None and settings.ark_api_key is None
    assert settings.openai_api_key is not None and not settings.configuration_gaps
    inventory = ModelTargetInventory(settings, uuid4())
    assert inventory.target_keys == ("openai.global.terra61.none.v1", "openai.global.luna6.v1")
    for target in ("bailian.cn.qwen38flash.v1", "ark.cn.lite.260915"):
        with pytest.raises(ValueError, match="outside the approved pair"):
            inventory.descriptor_data(target)
    monkeypatch.setenv("GRIDCREW_M3_FALLBACK_PROVIDER", "ark")
    with pytest.raises(ValueError, match="provider disabled"):
        load_model_gateway_settings(path)


@pytest.mark.parametrize("allowed", ["", "openai,unrecognized"])
def test_malformed_deployment_allowlist_fails_closed(
    monkeypatch: pytest.MonkeyPatch, allowed: str
) -> None:
    monkeypatch.setenv("GRIDCREW_M3_ALLOWED_PROVIDERS", allowed)
    with pytest.raises(ValueError, match="Unknown provider"):
        load_model_gateway_settings()


def test_explicit_private_configuration_and_environment_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = private_file(
        tmp_path / ".env.m3",
        "GRIDCREW_M3_PAID_CALLS_AUTHORIZED=true\n"
        "GRIDCREW_M3_EGRESS_MODE=synthetic_non_sensitive\n"
        "GRIDCREW_M3_TOTAL_BUDGET=400\n"
        "GRIDCREW_M3_BAILIAN_API_KEY=" + MARKER + "\n",
    )
    monkeypatch.setenv("GRIDCREW_M3_TOTAL_BUDGET", "450")
    settings = load_model_gateway_settings(path)
    assert settings.total_budget == 450
    assert settings.paid_calls_authorized is True
    assert settings.bailian_api_key is not None
    assert settings.bailian_api_key.get_secret_value() == MARKER
    assert settings.calls_enabled is False


def test_secrets_are_excluded_from_repr_exports_and_status() -> None:
    settings = ModelGatewaySettings.model_validate(ready_values())
    assert MARKER not in repr(settings)
    assert MARKER not in settings.model_dump_json()
    assert MARKER not in json.dumps(settings.safe_status())
    assert "bailian_api_key" not in settings.model_dump()
    assert "ark_api_key" not in settings.model_dump()
    assert settings.safe_status()["configuration_ready"] is True
    assert settings.safe_status()["runtime_budget_ledger_verified"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("total_budget", 501),
        ("daily_budget", 101),
        ("round_budget", 31),
        ("task_budget", 2),
        ("task_budget", 0),
        ("total_budget", "NaN"),
        ("daily_budget", "Infinity"),
        ("currency", "USD"),
        ("egress_mode", "customer_data"),
        ("total_budget", 50),
        ("round_budget", "0.5"),
    ],
)
def test_authorized_caps_and_egress_cannot_be_expanded(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ModelGatewaySettings.model_validate({**ready_values(), field: value})


@pytest.mark.parametrize(
    "field,value",
    [
        ("paid_calls_authorized", False),
        ("egress_mode", "deny"),
        ("bailian_api_key", ""),
        ("ark_api_key", None),
        ("bailian_price_version", ""),
        ("ark_price_version", None),
    ],
)
def test_enabling_calls_requires_every_configuration_condition(field: str, value: object) -> None:
    with pytest.raises(ValidationError, match="configuration is ready") as refused:
        ModelGatewaySettings.model_validate({**ready_values(), "calls_enabled": True, field: value})
    assert MARKER not in str(refused.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "https://dashscope.aliyuncs.com.evil.example/compatible-mode/v1",
        "https://user:unit@dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope.aliyuncs.com:444/compatible-mode/v1",
        "https://dashscope.aliyuncs.com/compatible-mode/v1?target=unit",
        "https://127.0.0.1/compatible-mode/v1",
    ],
)
def test_primary_endpoint_rejects_unapproved_destinations(url: str) -> None:
    with pytest.raises(ValidationError, match="Beijing"):
        ModelGatewaySettings(bailian_base_url=url)


def test_explicit_beijing_workspace_endpoint_is_allowed() -> None:
    settings = ModelGatewaySettings(
        bailian_base_url="https://unit-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )
    assert "unit-workspace" in settings.bailian_base_url


def test_ark_coding_plan_endpoint_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Beijing"):
        ModelGatewaySettings(ark_base_url="https://ark.cn-beijing.volces.com/api/coding/v3")


@pytest.mark.parametrize("key", ["change-me", "sk-xxx", "your-api-key", " unit ", " "])
def test_placeholder_and_whitespace_credentials_are_rejected(key: str) -> None:
    with pytest.raises(ValidationError):
        ModelGatewaySettings.model_validate({"bailian_api_key": key})


def test_private_file_cannot_interpolate_other_environment_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNRELATED_UNIT_VARIABLE", MARKER)
    path = private_file(
        tmp_path / ".env.m3", "GRIDCREW_M3_BAILIAN_API_KEY=${UNRELATED_UNIT_VARIABLE}\n"
    )
    settings = load_model_gateway_settings(path)
    assert settings.bailian_api_key is not None
    assert settings.bailian_api_key.get_secret_value() != MARKER


def test_file_permissions_and_symlinks_are_rejected(tmp_path: Path) -> None:
    path = private_file(tmp_path / ".env.m3", "GRIDCREW_M3_TOTAL_BUDGET=500\n")
    path.chmod(0o644)
    with pytest.raises(ValueError, match="owner-only"):
        load_model_gateway_settings(path)
    path.chmod(0o600)
    link = tmp_path / "linked.env"
    link.symlink_to(path)
    with pytest.raises(OSError):
        load_model_gateway_settings(link)


def test_no_implicit_dotenv_file_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private_file(tmp_path / ".env", "GRIDCREW_M3_PAID_CALLS_AUTHORIZED=true\n")
    monkeypatch.chdir(tmp_path)
    assert load_model_gateway_settings().paid_calls_authorized is False


def test_fifo_environment_is_rejected_without_waiting_for_a_writer(tmp_path: Path) -> None:
    path = tmp_path / "synthetic-fifo.env"
    os.mkfifo(path, mode=0o600)
    # A separate bounded child makes a regression fail without hanging pytest.
    # It imports this exact source file, so draft/installed tests exercise the same loader.
    code = """
import importlib.util
import sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("model_environment_fifo_probe", sys.argv[1])
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
try:
    module.load_model_gateway_settings(Path(sys.argv[2]))
except ValueError:
    print("rejected")
else:
    raise AssertionError("FIFO must not be accepted")
"""
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, str(model_gateway.__file__), str(path)],
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": os.defpath},
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "rejected"
    assert result.stderr == ""


@pytest.mark.parametrize("change", ["growth", "same_size_rewrite"])
def test_environment_changed_during_read_is_bounded_rejected_and_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    content = "GRIDCREW_M3_TOTAL_BUDGET=500\n"
    path = private_file(tmp_path / "synthetic-changing.env", content)
    original = os.read
    before = path.stat()
    reads: list[tuple[int, int]] = []

    def changed_read(descriptor: int, bound: int) -> bytes:
        reads.append((descriptor, bound))
        if change == "growth":
            path.write_bytes(content.encode() + b"x" * (model_gateway.MAX_MODEL_ENV_BYTES + 1))
        raw = original(descriptor, bound)
        if change == "same_size_rewrite":
            path.write_text(content.replace("500", "400"))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        return raw

    parse = Mock(side_effect=AssertionError("Unstable private bytes must not reach dotenv"))
    monkeypatch.setattr(os, "read", changed_read)
    monkeypatch.setattr(model_gateway, "dotenv_values", parse)
    with pytest.raises(ValueError, match="changed or exceeded"):
        load_model_gateway_settings(path)
    assert len(reads) == 1 and reads[0][1] == model_gateway.MAX_MODEL_ENV_BYTES + 1
    parse.assert_not_called()
    with pytest.raises(OSError):
        os.fstat(reads[0][0])


def test_private_environment_accepts_the_byte_bound_and_rejects_one_more(
    tmp_path: Path,
) -> None:
    prefix = "GRIDCREW_M3_TOTAL_BUDGET=400\n#"
    path = private_file(
        tmp_path / "synthetic-bound.env",
        prefix + "x" * (model_gateway.MAX_MODEL_ENV_BYTES - len(prefix)),
    )
    assert path.stat().st_size == model_gateway.MAX_MODEL_ENV_BYTES
    assert load_model_gateway_settings(path).total_budget == 400
    with path.open("a") as stream:
        stream.write("x")
    with pytest.raises(ValueError, match="small owner-only"):
        load_model_gateway_settings(path)

"""Actual private-file loader and strict composition, with explicit software backends.

Declared test counts exercise binding/recount boundaries only. These backends,
resources and counts do not tokenize either provider's real dated chat model.
"""

import hashlib
import json
import os
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_counter_assets import (
    MAX_MANIFEST_BYTES,
    MAX_MESSAGES_BYTES,
    ChatCounterAssetError,
    ChatCounterAssetProfile,
    ChatCounterAssetResource,
    TrustedLocalCounterFactory,
    chat_counter_profile_checksum,
    load_chat_counter_assets,
)
from gridcrew_application.model_messages import ModelMessageTokenCounter
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor

from tests.fixtures.m3_model_call_inputs import inputs

_MODEL = {
    "bailian.cn.flash.20260715": ("qwen3.7-flash-2026-07-15", "bailian_cn_chat_v1"),
    "ark.cn.lite.260915": ("doubao-seed-2-1-lite-260915", "ark_cn_chat_v3"),
}
_MESSAGES = json.dumps(
    [
        {"role": "system", "content": "合成 system 与 Schema。"},
        {"role": "user", "content": "合成来源与人工修订。"},
        {"role": "assistant", "content": "合成原响应。"},
        {"role": "user", "content": "合成结构化修复反馈。"},
    ],
    ensure_ascii=False,
).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(raw)
    path.chmod(0o600)


@dataclass
class _Bundle:
    directory: Path
    manifest: dict[str, Any]

    def seal(self) -> str:
        resources = tuple(
            ChatCounterAssetResource.model_validate(value) for value in self.manifest["resources"]
        )
        for profile in self.manifest["profiles"]:
            # Validation of deliberately malformed profiles belongs to the real loader.
            try:
                parsed = ChatCounterAssetProfile.model_validate(profile)
            except ValueError:
                continue
            profile["tokenizer_profile_checksum"] = chat_counter_profile_checksum(parsed, resources)
        for current in self.manifest["current"]:
            matches = [
                profile
                for profile in self.manifest["profiles"]
                if (profile["target_key"], profile["tokenizer_profile"])
                == (current["target_key"], current["tokenizer_profile"])
            ]
            if matches:
                current["tokenizer_profile_checksum"] = matches[-1]["tokenizer_profile_checksum"]
        raw = json.dumps(self.manifest, ensure_ascii=False).encode()
        _write(self.directory / "manifest.json", raw)
        return _sha(raw)


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Bundle:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("local counter assets must never connect to a service")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    directory = tmp_path.resolve() / "private-counters"
    directory.mkdir(mode=0o700)
    resources = []
    for name, content in (
        ("software/tokenizer.json", b"explicit software tokenizer asset; not a vendor vocabulary"),
        ("software/source.txt", b"explicit software provenance; not official vendor evidence"),
        ("software/coverage.json", b"explicit software framing fixture; not real chat support"),
    ):
        _write(directory / name, content)
        resources.append({"path": name, "size_bytes": len(content), "checksum": _sha(content)})
    profiles = [
        {
            "target_key": key,
            "model": model,
            "provider_profile": provider,
            "tokenizer_profile": "software.current.v1",
            "tokenizer_profile_checksum": "a" * 64,
            "backend_id": "software-only-counter",
            "backend_version": "software.1",
            "backend_checksum": "b" * 64,
            "resource_paths": [resource["path"] for resource in resources],
            "provenance": {
                "publisher": "software fixture only",
                "source_reference": "urn:gridcrew:test:software-assets",
                "evidence_resource": "software/source.txt",
                "coverage_resource": "software/coverage.json",
            },
        }
        for key, (model, provider) in _MODEL.items()
    ]
    result = _Bundle(
        directory,
        {
            "profile": "gridcrew.model.chat-counter-assets.v1",
            "resources": resources,
            "profiles": profiles,
            "current": [
                {
                    "target_key": profile["target_key"],
                    "tokenizer_profile": profile["tokenizer_profile"],
                    "tokenizer_profile_checksum": "a" * 64,
                }
                for profile in profiles
            ],
        },
    )
    result.seal()
    return result


def _target(primary: bool = True) -> ModelTargetDescriptor:
    key = "bailian.cn.flash.20260715" if primary else "ark.cn.lite.260915"
    model, provider = _MODEL[key]
    return ModelTargetDescriptor.model_validate(
        {
            "target_key": key,
            "model": model,
            "provider_profile": provider,
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1"
            if primary
            else "https://ark.cn-beijing.volces.com/api/v3",
            "price_version": "software.quote.v1",
            "credential_ref": "env:GRIDCREW_M3_BAILIAN_API_KEY"
            if primary
            else "env:GRIDCREW_M3_ARK_API_KEY",
            "credential_binding_id": UUID(int=1),
        }
    )


def _request() -> ModelCallRequest:
    value = inputs()
    return ModelCallRequest.model_validate(
        {
            **value.model_dump(),
            "call_key": model_call_key(value),
            "request_hash": model_request_hash(value),
            "budget_reservation_id": UUID(int=2),
        }
    )


@dataclass
class _SoftwareCounter:
    profile: ChatCounterAssetProfile
    seen: list[tuple[ChatCounterAssetProfile, bytes]]
    tamper: dict[str, Any]

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenCount:
        self.seen.append((self.profile, messages_json))
        # This is an explicitly injected declared software result, not production tokenization.
        count = ModelInputTokenCount(
            request_hash=model_request_hash(request),
            target=target,
            messages_checksum=_sha(messages_json),
            tokenizer_profile=self.profile.tokenizer_profile,
            tokenizer_profile_checksum=self.profile.tokenizer_profile_checksum,
            input_token_upper_bound=73,
            includes_chat_framing=True,
        )
        return count.model_copy(update=self.tamper)


@dataclass
class _SoftwareFactory:
    version: str = "software.1"
    checksum: str = "b" * 64
    captured: list[tuple[ChatCounterAssetProfile, Mapping[str, bytes]]] = field(
        default_factory=list
    )
    seen: list[tuple[ChatCounterAssetProfile, bytes]] = field(default_factory=list)
    tamper: dict[str, Any] = field(default_factory=dict)
    after_read: Callable[[], None] | None = None

    def __call__(
        self, profile: ChatCounterAssetProfile, resources: Mapping[str, bytes]
    ) -> ModelMessageTokenCounter:
        self.captured.append((profile, resources))
        if self.after_read is not None:
            callback, self.after_read = self.after_read, None
            callback()
        return _SoftwareCounter(profile, self.seen, self.tamper)

    def registry(self) -> Mapping[str, TrustedLocalCounterFactory]:
        return {"software-only-counter": self}


def test_real_loader_routes_both_targets_and_passes_full_immutable_chat(bundle: _Bundle) -> None:
    factory = _SoftwareFactory()
    checksum = bundle.seal()
    loaded = load_chat_counter_assets(
        bundle.directory, checksum, implementations=factory.registry()
    )
    assert loaded.manifest_checksum == checksum
    assert not factory.seen
    for primary in (True, False):
        count = loaded.current.count(inputs(), _target(primary), _MESSAGES)
        assert count.messages_checksum == _sha(_MESSAGES)
        assert count.target == _target(primary)
        assert count.tokenizer_profile == "software.current.v1"
        assert factory.seen[-1][1] is _MESSAGES
    for _, resources in factory.captured:
        assert set(resources) == {row["path"] for row in bundle.manifest["resources"]}
        assert all(type(content) is bytes for content in resources.values())
        with pytest.raises(TypeError):
            resources["unapproved"] = b"replacement"  # type: ignore[index]


def test_default_empty_registry_cannot_promote_a_manifest_to_provider_support(
    bundle: _Bundle,
) -> None:
    with pytest.raises(ChatCounterAssetError, match="backend is unsupported"):
        load_chat_counter_assets(bundle.directory, bundle.seal())


def test_historical_original_profile_is_separate_and_never_substituted(bundle: _Bundle) -> None:
    old = dict(bundle.manifest["profiles"][0], tokenizer_profile="software.historical.v1")
    bundle.manifest["profiles"].append(old)
    checksum = bundle.seal()
    factory = _SoftwareFactory()
    loaded = load_chat_counter_assets(
        bundle.directory, checksum, implementations=factory.registry()
    )
    request = _request()
    original = _SoftwareCounter(ChatCounterAssetProfile.model_validate(old), [], {}).count(
        request, _target(), _MESSAGES
    )
    recounted = loaded.historical.recount(request, _MESSAGES, original)
    assert recounted is not None and recounted.verification == "matches_original"
    assert factory.seen[-1][0].tokenizer_profile == "software.historical.v1"
    current = loaded.current.count(request, _target(), _MESSAGES)
    assert current.tokenizer_profile == "software.current.v1"
    calls = len(factory.seen)
    missing = original.model_copy(update={"tokenizer_profile_checksum": "c" * 64})
    assert loaded.historical.recount(request, _MESSAGES, missing) is None
    assert len(factory.seen) == calls


@pytest.mark.parametrize(
    "change",
    [
        {"request_hash": "f" * 64},
        {"messages_checksum": "f" * 64},
        {"tokenizer_profile": "software.other.v1"},
        {"tokenizer_profile_checksum": "f" * 64},
        {"includes_chat_framing": False},
        {"input_token_upper_bound": 0},
        {"target": _target().model_copy(update={"base_url": "https://wrong.invalid"})},
    ],
)
def test_bound_counter_rejects_forged_or_stale_result(
    bundle: _Bundle, change: dict[str, Any]
) -> None:
    factory = _SoftwareFactory(tamper=change)
    loaded = load_chat_counter_assets(
        bundle.directory, bundle.seal(), implementations=factory.registry()
    )
    with pytest.raises(ChatCounterAssetError, match="failed its exact input") as failure:
        loaded.current.count(_request(), _target(), _MESSAGES)
    assert failure.value.__cause__ is None
    assert _MESSAGES.decode() not in str(failure.value)


@pytest.mark.parametrize("fault", ["model", "provider", "funded_hash", "overflow", "not_bytes"])
def test_unsupported_input_is_rejected_before_the_backend(bundle: _Bundle, fault: str) -> None:
    factory = _SoftwareFactory()
    loaded = load_chat_counter_assets(
        bundle.directory, bundle.seal(), implementations=factory.registry()
    )
    target, request, messages = _target(), _request(), _MESSAGES
    if fault == "model":
        target = target.model_copy(update={"model": "unverified-date-model"})
    elif fault == "provider":
        target = target.model_copy(update={"provider_profile": "ark_cn_chat_v3"})
    elif fault == "funded_hash":
        request = request.model_copy(update={"request_hash": "f" * 64})
    elif fault == "overflow":
        messages = b"x" * (MAX_MESSAGES_BYTES + 1)
    else:
        messages = bytearray(messages)  # type: ignore[assignment]
    with pytest.raises(ChatCounterAssetError):
        loaded.current.count(request, target, messages)
    assert not factory.seen


@pytest.mark.parametrize(
    "raw",
    [
        b"not-json",
        b"[]",
        b'[{"role":"user","content":"x"},{"role":"user","content":"y"}]',
        b'[{"role":"system","content":"x"},{"role":"tool","content":"y"}]',
        b'[{"role":"system","content":"x"},{"role":"user","content":"y","secret":"z"}]',
        b'[{"role":"system","content":"x"},{"role":"user","content":""}]',
    ],
)
def test_chat_partition_must_match_the_actual_bounded_transport(
    bundle: _Bundle, raw: bytes
) -> None:
    factory = _SoftwareFactory()
    loaded = load_chat_counter_assets(
        bundle.directory, bundle.seal(), implementations=factory.registry()
    )
    with pytest.raises(ChatCounterAssetError):
        loaded.current.count(inputs(), _target(), raw)
    assert not factory.seen


@pytest.mark.parametrize(
    "fault",
    ["manifest_sha", "profile_sha", "resource_sha", "resource_size", "version", "backend_sha"],
)
def test_all_implementation_and_resource_pins_are_enforced(bundle: _Bundle, fault: str) -> None:
    factory = _SoftwareFactory()
    if fault == "resource_sha":
        bundle.manifest["resources"][0]["checksum"] = "f" * 64
    elif fault == "resource_size":
        bundle.manifest["resources"][0]["size_bytes"] += 1
    elif fault == "version":
        factory.version = "unmatched.2"
    elif fault == "backend_sha":
        factory.checksum = "f" * 64
    checksum = bundle.seal()
    if fault == "manifest_sha":
        checksum = "f" * 64
    elif fault == "profile_sha":
        raw = (bundle.directory / "manifest.json").read_bytes()
        old = bundle.manifest["profiles"][0]["tokenizer_profile_checksum"].encode()
        raw = raw.replace(old, b"f" * 64)
        _write(bundle.directory / "manifest.json", raw)
        checksum = _sha(raw)
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(bundle.directory, checksum, implementations=factory.registry())
    assert not factory.captured


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate_profile",
        "duplicate_resource",
        "missing_current",
        "duplicate_current",
        "extra_field",
    ],
)
def test_manifest_requires_a_unique_complete_current_and_historical_inventory(
    bundle: _Bundle, fault: str
) -> None:
    if fault == "duplicate_profile":
        bundle.manifest["profiles"].append(bundle.manifest["profiles"][0].copy())
    elif fault == "duplicate_resource":
        bundle.manifest["resources"].append(bundle.manifest["resources"][0].copy())
    elif fault == "missing_current":
        bundle.manifest["current"].pop()
    elif fault == "duplicate_current":
        bundle.manifest["current"][1] = bundle.manifest["current"][0].copy()
    else:
        bundle.manifest["remote_download"] = "https://unapproved.invalid/assets"
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(
            bundle.directory, bundle.seal(), implementations=_SoftwareFactory().registry()
        )


@pytest.mark.parametrize(
    "value", ["../outside", "/absolute", "a/../outside", "manifest.json", "a\\b"]
)
def test_resource_paths_cannot_escape_or_replace_the_manifest(bundle: _Bundle, value: str) -> None:
    bundle.manifest["resources"][0]["path"] = value
    raw = json.dumps(bundle.manifest).encode()
    _write(bundle.directory / "manifest.json", raw)
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(
            bundle.directory, _sha(raw), implementations=_SoftwareFactory().registry()
        )


@pytest.mark.parametrize("fault", ["duplicate_field", "nan", "oversize"])
def test_bounded_manifest_rejects_ambiguous_json(bundle: _Bundle, fault: str) -> None:
    raw = (bundle.directory / "manifest.json").read_bytes()
    if fault == "duplicate_field":
        raw = raw.replace(b'{"profile":', b'{"profile":"duplicate","profile":', 1)
    elif fault == "nan":
        raw = raw[:-1] + b',"invalid":NaN}'
    else:
        raw = b" " * (MAX_MANIFEST_BYTES + 1)
    _write(bundle.directory / "manifest.json", raw)
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(
            bundle.directory, _sha(raw), implementations=_SoftwareFactory().registry()
        )


def test_aggregate_resource_budget_is_checked_before_any_backend_or_large_read(
    bundle: _Bundle,
) -> None:
    for index in range(5):
        path = f"software/oversized-{index}.bin"
        bundle.manifest["resources"].append(
            {"path": path, "size_bytes": 67108864, "checksum": "f" * 64}
        )
        for profile in bundle.manifest["profiles"]:
            profile["resource_paths"].append(path)
    factory = _SoftwareFactory()
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(
            bundle.directory, bundle.seal(), implementations=factory.registry()
        )
    assert not factory.captured


@pytest.mark.parametrize("fault", ["source_missing", "coverage_missing", "same_asset", "model"])
def test_declared_profile_requires_exact_target_and_distinct_local_coverage_and_source(
    bundle: _Bundle, fault: str
) -> None:
    profile = bundle.manifest["profiles"][0]
    provenance = profile["provenance"]
    if fault == "source_missing":
        provenance["evidence_resource"] = "missing/source.txt"
    elif fault == "coverage_missing":
        provenance["coverage_resource"] = "missing/coverage.json"
    elif fault == "same_asset":
        provenance["coverage_resource"] = provenance["evidence_resource"]
    else:
        profile["model"] = "unverified-other-dated-model"
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(
            bundle.directory, bundle.seal(), implementations=_SoftwareFactory().registry()
        )


@pytest.mark.parametrize(
    "fault", ["root_mode", "directory_mode", "file_mode", "manifest_mode", "owner", "undeclared"]
)
def test_asset_tree_is_owner_only_and_has_no_undeclared_entries(
    bundle: _Bundle, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    checksum = bundle.seal()
    if fault == "root_mode":
        bundle.directory.chmod(0o755)
    elif fault == "directory_mode":
        (bundle.directory / "software").chmod(0o755)
    elif fault == "file_mode":
        (bundle.directory / "software/source.txt").chmod(0o644)
    elif fault == "manifest_mode":
        (bundle.directory / "manifest.json").chmod(0o644)
    elif fault == "owner":
        original_uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: original_uid + 1)
    else:
        _write(bundle.directory / "undeclared.txt", b"undeclared")
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(
            bundle.directory, checksum, implementations=_SoftwareFactory().registry()
        )


@pytest.mark.parametrize("fault", ["root", "manifest", "resource", "parent", "hardlink", "fifo"])
def test_symlinks_hardlinks_and_nonregular_assets_are_rejected(bundle: _Bundle, fault: str) -> None:
    checksum = bundle.seal()
    directory = bundle.directory
    if fault == "root":
        directory = bundle.directory.parent / "linked-root"
        directory.symlink_to(bundle.directory, target_is_directory=True)
    elif fault == "parent":
        original = bundle.directory / "software"
        external = bundle.directory.parent / "moved-software"
        original.rename(external)
        original.symlink_to(external, target_is_directory=True)
    else:
        path = bundle.directory / (
            "manifest.json" if fault == "manifest" else "software/source.txt"
        )
        external = bundle.directory.parent / "external-source"
        _write(external, path.read_bytes())
        path.unlink()
        if fault == "hardlink":
            os.link(external, path)
        elif fault == "fifo":
            os.mkfifo(path, mode=0o600)
        else:
            path.symlink_to(external)
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(directory, checksum, implementations=_SoftwareFactory().registry())


@pytest.mark.parametrize(
    "fault", ["resource_rewrite", "manifest_rewrite", "root_replace", "add_entry"]
)
def test_snapshot_mutation_during_backend_construction_never_returns_assets(
    bundle: _Bundle, fault: str
) -> None:
    checksum = bundle.seal()

    def mutate() -> None:
        if fault == "root_replace":
            bundle.directory.rename(bundle.directory.with_name("old-assets"))
            bundle.directory.mkdir(mode=0o700)
        elif fault == "add_entry":
            _write(bundle.directory / "late.txt", b"late addition")
        else:
            path = bundle.directory / (
                "manifest.json" if fault == "manifest_rewrite" else "software/source.txt"
            )
            raw = path.read_bytes()
            path.write_bytes(b"x" * len(raw))

    factory = _SoftwareFactory(after_read=mutate)
    with pytest.raises(ChatCounterAssetError):
        load_chat_counter_assets(bundle.directory, checksum, implementations=factory.registry())
    assert factory.captured
    assert not factory.seen


def test_loaded_counter_uses_immutable_snapshot_without_reopening_the_directory(
    bundle: _Bundle,
) -> None:
    factory = _SoftwareFactory()
    loaded = load_chat_counter_assets(
        bundle.directory, bundle.seal(), implementations=factory.registry()
    )
    retained = factory.captured[0][1]["software/tokenizer.json"]
    (bundle.directory / "software/tokenizer.json").write_bytes(b"changed after complete load")
    count = loaded.current.count(inputs(), _target(), _MESSAGES)
    assert count.input_token_upper_bound == 73
    assert factory.captured[0][1]["software/tokenizer.json"] == retained


@pytest.mark.parametrize("error_type", [RuntimeError, ChatCounterAssetError])
def test_backend_exceptions_never_expose_private_input_or_source(
    bundle: _Bundle, error_type: type[Exception]
) -> None:
    class FailingFactory(_SoftwareFactory):
        def __call__(
            self, profile: ChatCounterAssetProfile, resources: Mapping[str, bytes]
        ) -> ModelMessageTokenCounter:
            raise error_type("synthetic-private-counter-source-and-input")

    with pytest.raises(ChatCounterAssetError) as failure:
        load_chat_counter_assets(
            bundle.directory, bundle.seal(), implementations=FailingFactory().registry()
        )
    assert failure.value.__cause__ is None
    assert "synthetic-private" not in str(failure.value)

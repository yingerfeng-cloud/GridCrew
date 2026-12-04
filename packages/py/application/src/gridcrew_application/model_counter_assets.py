"""Pinned, local complete-chat assets; no tokenizer or provider support is invented.

The compiled production backend registry is deliberately empty: neither approved
dated model currently has a verified complete-chat tokenizer/framing bundle in
this deployment. A manifest alone cannot establish that support. Trusted backend
factories are code-owned and must validate the provider evidence and coverage of
the actual assets; paths in a manifest never select Python code or remote I/O.
"""

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal, Protocol, Self

from gridcrew_contracts.assembly import Checksum, LogicalKey
from gridcrew_contracts.evaluation_inputs import HistoricalChatCounterProfile
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor, TargetKey
from gridcrew_domain.assembly import payload_checksum
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounterBinding,
    HistoricalChatCounters,
)
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_messages import ModelMessageTokenCounter

MAX_MANIFEST_BYTES = 262144
MAX_RESOURCE_BYTES = 67108864
MAX_BUNDLE_BYTES = 268435456
MAX_MESSAGES_BYTES = 65536
_APPROVED = {
    "bailian.cn.flash.20260715": ("qwen3.7-flash-2026-07-15", "bailian_cn_chat_v1"),
    "ark.cn.lite.260915": ("doubao-seed-2-1-lite-260915", "ark_cn_chat_v3"),
}


class ChatCounterAssetError(ValueError):
    """Fixed public reasons only; private paths, asset bytes and inputs stay local."""


class _UnsupportedBackend(Exception):
    pass


class _AssetContract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, validate_default=True, hide_input_in_errors=True
    )


def _safe_path(value: str) -> str:
    if (
        len(value) > 256
        or len(value.split("/")) > 8
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*", value)
        or any(part in {".", ".."} for part in value.split("/"))
        or value == "manifest.json"
        or value.startswith("manifest.json/")
    ):
        raise ValueError("Counter asset path must be a bounded relative resource")
    return value


class ChatCounterAssetResource(_AssetContract):
    path: str
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=MAX_RESOURCE_BYTES)]
    checksum: Checksum

    _path = field_validator("path")(_safe_path)


class ChatCounterAssetProvenance(_AssetContract):
    publisher: Annotated[str, Field(min_length=1, max_length=128)]
    source_reference: Annotated[str, Field(min_length=1, max_length=2048)]
    evidence_resource: str
    coverage_resource: str

    _paths = field_validator("evidence_resource", "coverage_resource")(_safe_path)


class ChatCounterAssetProfile(_AssetContract):
    target_key: TargetKey
    model: Annotated[str, Field(min_length=1, max_length=256)]
    provider_profile: Literal["bailian_cn_chat_v1", "ark_cn_chat_v3"]
    tokenizer_profile: LogicalKey
    tokenizer_profile_checksum: Checksum
    backend_id: LogicalKey
    backend_version: Annotated[str, Field(min_length=1, max_length=128)]
    backend_checksum: Checksum
    resource_paths: tuple[str, ...] = Field(min_length=1, max_length=128)
    provenance: ChatCounterAssetProvenance

    @model_validator(mode="after")
    def exact_target_and_resources(self) -> Self:
        if (self.model, self.provider_profile) != _APPROVED[self.target_key]:
            raise ValueError("Counter profile requires an approved exact target")
        if len(set(self.resource_paths)) != len(self.resource_paths):
            raise ValueError("Counter profile resource references must be unique")
        for path in self.resource_paths:
            _safe_path(path)
        p = self.provenance
        if p.evidence_resource == p.coverage_resource or not {
            p.evidence_resource,
            p.coverage_resource,
        }.issubset(self.resource_paths):
            raise ValueError("Counter profile requires separate local source and coverage assets")
        return self


class CurrentChatCounterProfile(_AssetContract):
    target_key: TargetKey
    tokenizer_profile: LogicalKey
    tokenizer_profile_checksum: Checksum


def chat_counter_profile_checksum(
    profile: ChatCounterAssetProfile, resources: tuple[ChatCounterAssetResource, ...]
) -> str:
    """Bind semantic configuration, implementation and every referenced resource byte pin."""
    selected = [resource for resource in resources if resource.path in profile.resource_paths]
    if {resource.path for resource in selected} != set(profile.resource_paths):
        raise ChatCounterAssetError("Counter profile resource inventory is incomplete")
    return payload_checksum(
        {
            "profile": profile.model_dump(mode="json", exclude={"tokenizer_profile_checksum"}),
            "resources": [
                resource.model_dump(mode="json")
                for resource in sorted(selected, key=lambda resource: resource.path)
            ],
        }
    )


class ChatCounterAssetManifest(_AssetContract):
    profile: Literal["gridcrew.model.chat-counter-assets.v1"]
    resources: tuple[ChatCounterAssetResource, ...] = Field(min_length=1, max_length=128)
    profiles: tuple[ChatCounterAssetProfile, ...] = Field(min_length=2, max_length=64)
    current: tuple[CurrentChatCounterProfile, ...] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def exact_inventory(self) -> Self:
        paths = [resource.path for resource in self.resources]
        keys = [
            (p.target_key, p.model, p.tokenizer_profile, p.tokenizer_profile_checksum)
            for p in self.profiles
        ]
        if len(set(paths)) != len(paths) or len(set(keys)) != len(keys):
            raise ValueError("Counter assets and profile identities must be unique")
        if sum(resource.size_bytes for resource in self.resources) > MAX_BUNDLE_BYTES:
            raise ValueError("Counter assets exceed the deployment byte bound")
        if set(paths) != {path for profile in self.profiles for path in profile.resource_paths}:
            raise ValueError("Counter resource inventory must match all profiles exactly")
        for p in self.profiles:
            if chat_counter_profile_checksum(p, self.resources) != p.tokenizer_profile_checksum:
                raise ValueError("Counter profile differs from its complete asset pin")
        if {p.target_key for p in self.current} != set(_APPROVED):
            raise ValueError("Both approved targets require a unique current counter")
        for current in self.current:
            matches = [
                p
                for p in self.profiles
                if (p.target_key, p.tokenizer_profile, p.tokenizer_profile_checksum)
                == (
                    current.target_key,
                    current.tokenizer_profile,
                    current.tokenizer_profile_checksum,
                )
            ]
            if len(matches) != 1:
                raise ValueError("Current counter must select one exact installed profile")
        return self


class TrustedLocalCounterFactory(Protocol):
    """Compiled code validates complete tokenizer/framing semantics and provenance.

    Implementations consume immutable local bytes only. They must reject an
    unsupported provider revision, missing tokenizer/template/special-token
    assets, or unexplained hidden framing/format overhead; a manifest assertion
    or calibration sample does not supply this proof.
    """

    @property
    def version(self) -> str: ...

    @property
    def checksum(self) -> str: ...

    def __call__(
        self, profile: ChatCounterAssetProfile, resources: Mapping[str, bytes]
    ) -> ModelMessageTokenCounter: ...


# No verified complete-chat implementation for either approved dated target has
# been deployed. In particular this is not a text/character/byte-count fallback.
_COMPILED_IMPLEMENTATIONS: Mapping[str, TrustedLocalCounterFactory] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class LoadedChatCounters:
    current: ModelMessageTokenCounter = field(repr=False)
    historical: HistoricalChatCounters = field(repr=False)
    manifest_checksum: str


@dataclass(frozen=True, slots=True)
class _BoundCounter:
    profile: ChatCounterAssetProfile
    delegate: ModelMessageTokenCounter = field(repr=False)

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenCount:
        p = self.profile
        if (
            (target.target_key, target.model, target.provider_profile)
            != (p.target_key, p.model, p.provider_profile)
            or type(messages_json) is not bytes
            or not 1 <= len(messages_json) <= MAX_MESSAGES_BYTES
        ):
            raise ChatCounterAssetError("Exact supported counter input is required")
        try:
            request_hash = model_request_hash(request)
            if isinstance(request, ModelCallRequest) and request.request_hash != request_hash:
                raise ValueError("Funded counter input differs from its original semantic hash")
            messages = decode_json(messages_json, max_bytes=MAX_MESSAGES_BYTES)
            if not isinstance(messages, list) or not 2 <= len(messages) <= 32:
                raise ValueError("Complete bounded chat messages are required")
            for index, message in enumerate(messages):
                if (
                    not isinstance(message, dict)
                    or set(message) != {"role", "content"}
                    or message["role"] not in ({"system"} if index == 0 else {"user", "assistant"})
                    or not isinstance(message["content"], str)
                    or not message["content"]
                ):
                    raise ValueError("Exact transport chat message partition is required")
            result = self.delegate.count(request, target, messages_json)
            count = ModelInputTokenCount.model_validate(result.model_dump())
            if (
                count.request_hash != request_hash
                or count.messages_checksum != hashlib.sha256(messages_json).hexdigest()
                or count.target != target
                or count.tokenizer_profile != p.tokenizer_profile
                or count.tokenizer_profile_checksum != p.tokenizer_profile_checksum
                or count.includes_chat_framing is not True
            ):
                raise ValueError("Counter result differs from its bound input")
            return count
        except Exception:
            raise ChatCounterAssetError(
                "Local complete-chat counter failed its exact input"
            ) from None


@dataclass(frozen=True, slots=True)
class _CurrentCounters:
    bindings: Mapping[str, _BoundCounter] = field(repr=False)

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenCount:
        counter = self.bindings.get(target.target_key)
        if counter is None:
            raise ChatCounterAssetError("Current complete-chat counter is unsupported")
        return counter.count(request, target, messages_json)


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _private_directory(info: os.stat_result) -> None:
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("Private counter asset directory is required")


def _open_root(directory: Path) -> int:
    path = directory.absolute()
    if ".." in path.parts:
        raise ValueError("Counter asset directory must not traverse parents")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    descriptor = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        _private_directory(os.fstat(descriptor))
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


class _Snapshot:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        root = _open_root(directory)
        self.directories: dict[tuple[str, ...], tuple[int, tuple[int, ...]]] = {
            (): (root, _identity(os.fstat(root)))
        }
        self.files: dict[str, tuple[tuple[int, ...], bytes]] = {}

    def close(self) -> None:
        for descriptor, _ in self.directories.values():
            os.close(descriptor)

    def _directory(self, parts: tuple[str, ...]) -> int:
        if parts not in self.directories:
            parent = self._directory(parts[:-1])
            descriptor = os.open(
                parts[-1],
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=parent,
            )
            try:
                info = os.fstat(descriptor)
                _private_directory(info)
                self.directories[parts] = (descriptor, _identity(info))
            except BaseException:
                os.close(descriptor)
                raise
        return self.directories[parts][0]

    def read(self, path: str, bound: int) -> bytes:
        parts = tuple(path.split("/"))
        descriptor = os.open(
            parts[-1],
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=self._directory(parts[:-1]),
        )
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.getuid()
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_nlink != 1
                or not 1 <= before.st_size <= bound
            ):
                raise ValueError("Bounded private regular counter asset is required")
            chunks = []
            size = 0
            while chunk := os.read(descriptor, min(65536, bound + 1 - size)):
                chunks.append(chunk)
                size += len(chunk)
                if size > bound:
                    raise ValueError("Counter resource exceeds its byte bound")
            raw = b"".join(chunks)
            if _identity(before) != _identity(os.fstat(descriptor)) or len(raw) != before.st_size:
                raise ValueError("Counter asset changed during its read")
            observed = (_identity(before), raw)
            if path in self.files and observed != self.files[path]:
                raise ValueError("Counter asset changed during loading")
            self.files[path] = observed
            return raw
        finally:
            os.close(descriptor)

    def inventory(self, paths: set[str]) -> None:
        allowed_dirs = {
            tuple(path.split("/")[:index])
            for path in paths
            for index in range(1, len(path.split("/")))
        }

        def walk(parts: tuple[str, ...]) -> None:
            descriptor = self._directory(parts)
            with os.scandir(descriptor) as entries:
                for entry in entries:
                    candidate = (*parts, entry.name)
                    if candidate in allowed_dirs:
                        walk(candidate)
                    elif "/".join(candidate) not in paths:
                        raise ValueError("Counter asset directory contains undeclared entries")

        walk(())

    def verify(self, paths: set[str]) -> None:
        reopened = _open_root(self.directory)
        try:
            if _identity(os.fstat(reopened)) != self.directories[()][1]:
                raise ValueError("Counter asset root changed during loading")
        finally:
            os.close(reopened)
        self.inventory(paths)
        for path, (_, raw) in tuple(self.files.items()):
            self.read(path, len(raw))
        for descriptor, original in self.directories.values():
            if _identity(os.fstat(descriptor)) != original:
                raise ValueError("Counter asset directory changed during loading")


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("Counter asset manifest contains duplicate fields")
        values[key] = value
    return values


def _constant(value: str) -> object:
    raise ValueError("Counter asset manifest requires finite JSON")


def load_chat_counter_assets(
    directory: Path,
    expected_checksum: str,
    *,
    implementations: Mapping[str, TrustedLocalCounterFactory] | None = None,
) -> LoadedChatCounters:
    """Load a complete immutable local snapshot, or fail without producing a counter.

    Every listed historical profile must have its original trusted backend and
    resources. The two unique current selections are separate from that history.
    Neither a supplied manifest nor this loader enables model calls or IAM.
    """
    snapshot = None
    try:
        if not re.fullmatch("[0-9a-f]{64}", expected_checksum):
            raise ValueError("Counter asset manifest checksum is required")
        snapshot = _Snapshot(directory)
        raw = snapshot.read("manifest.json", MAX_MANIFEST_BYTES)
        if hashlib.sha256(raw).hexdigest() != expected_checksum:
            raise ValueError("Counter asset manifest differs from its expected bytes")
        manifest = ChatCounterAssetManifest.model_validate(
            json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
        )
        paths = {"manifest.json", *(resource.path for resource in manifest.resources)}
        snapshot.inventory(paths)
        resources = {}
        for resource in manifest.resources:
            content = snapshot.read(resource.path, resource.size_bytes)
            if (
                len(content) != resource.size_bytes
                or hashlib.sha256(content).hexdigest() != resource.checksum
            ):
                raise ValueError("Counter resource differs from its complete byte pin")
            resources[resource.path] = content
        factories = dict(_COMPILED_IMPLEMENTATIONS if implementations is None else implementations)
        counters = {}
        historical = []
        for profile in manifest.profiles:
            factory = factories.get(profile.backend_id)
            if factory is None:
                raise _UnsupportedBackend
            if (factory.version, factory.checksum) != (
                profile.backend_version,
                profile.backend_checksum,
            ):
                raise ValueError("Counter backend differs from its installed implementation pin")
            delegate = factory(
                profile,
                MappingProxyType({path: resources[path] for path in profile.resource_paths}),
            )
            if not callable(getattr(delegate, "count", None)):
                raise ValueError("Trusted counter backend did not produce a local counter")
            counter = _BoundCounter(profile, delegate)
            key = (
                profile.target_key,
                profile.tokenizer_profile,
                profile.tokenizer_profile_checksum,
            )
            counters[key] = counter
            historical.append(
                HistoricalChatCounterBinding(
                    profile=HistoricalChatCounterProfile(
                        target_key=profile.target_key,
                        model=profile.model,
                        tokenizer_profile=profile.tokenizer_profile,
                        tokenizer_profile_checksum=profile.tokenizer_profile_checksum,
                    ),
                    counter=counter,
                )
            )
        current: dict[str, _BoundCounter] = {
            profile.target_key: counters[
                profile.target_key, profile.tokenizer_profile, profile.tokenizer_profile_checksum
            ]
            for profile in manifest.current
        }
        snapshot.verify(paths)
        return LoadedChatCounters(
            current=_CurrentCounters(MappingProxyType(current)),
            historical=HistoricalChatCounters(tuple(historical)),
            manifest_checksum=expected_checksum,
        )
    except _UnsupportedBackend:
        raise ChatCounterAssetError("Complete-chat counter backend is unsupported") from None
    except Exception:
        raise ChatCounterAssetError("Invalid or unavailable complete-chat counter assets") from None
    finally:
        if snapshot is not None:
            snapshot.close()

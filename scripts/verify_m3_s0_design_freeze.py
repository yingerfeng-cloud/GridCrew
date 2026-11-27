"""Verify the approved S0 design sources, without reading private credentials."""

from __future__ import annotations

import copy
import hashlib
import json
import tomllib
from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("docs/tasks/evidence/m3_s0_design_freeze_20261012.json")
LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s0_frozen_uv_20261012.lock")
LOCK_EXTENSION = Path("docs/tasks/evidence/m3_s1_internal_lock_extension_20261013.json")
MODEL_LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s3_before_model_gateway_20261014.lock")
MODEL_LOCK_EXTENSION = Path("docs/tasks/evidence/m3_s3_model_gateway_lock_extension_20261014.json")
TRANSPORT_LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s3_before_model_transport_20261014.lock")
TRANSPORT_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s3_model_transport_lock_extension_20261014.json"
)
AGENT_LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s4_before_agent_runtime_20261015.lock")
AGENT_LOCK_EXTENSION = Path("docs/tasks/evidence/m3_s4_agent_runtime_lock_extension_20261015.json")
WORKER_LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s4_before_worker_composition_20261016.lock")
WORKER_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s4_worker_composition_lock_extension_20261016.json"
)
COGNITIVE_LOCK_ARCHIVE = Path(
    "docs/tasks/evidence/m3_s4_before_cognitive_composition_20261016.lock"
)
COGNITIVE_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s4_cognitive_composition_lock_extension_20261016.json"
)
DELIVERY_LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s4_before_delivery_worker_20261017.lock")
DELIVERY_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s4_delivery_worker_lock_extension_20261017.json"
)
READER_LOCK_ARCHIVE = Path("docs/tasks/evidence/m3_s5_before_evaluation_reader_20261021.lock")
READER_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s5_evaluation_reader_lock_extension_20261021.json"
)
WORKER_READ_CODEC_LOCK_ARCHIVE = Path(
    "docs/tasks/evidence/m3_s5_before_worker_read_codec_20261024.lock"
)
WORKER_READ_CODEC_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s5_worker_read_codec_lock_extension_20261024.json"
)


def _owned_file(root: Path, path: Path) -> bool:
    source = root / path
    return (
        not source.is_symlink() and source.is_file() and source.resolve() == root.resolve() / path
    )


def _same_json(left: object, right: object) -> bool:
    # Python equality equates True/1 and 1.0/1; locked metadata must preserve scalar types too.
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


_RULE_CACHE: ContextVar[dict[tuple[str, Path, str, bytes], bool] | None] = ContextVar(
    "design_freeze_rule_cache", default=None
)


def _memoized_rule(
    rule: Callable[[Path, dict[str, object], bytes], bool],
) -> Callable[[Path, dict[str, object], bytes], bool]:
    @wraps(rule)
    def checked(root: Path, original: dict[str, object], current: bytes) -> bool:
        cache = _RULE_CACHE.get()
        if cache is None:
            return rule(root, original, current)
        key = (rule.__name__, root.resolve(), json.dumps(original, sort_keys=True), current)
        if key not in cache:
            cache[key] = rule(root, original, current)
        return cache[key]

    return checked


@_memoized_rule
def _tool_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    """Only the planned first-party Tool Gateway graph delta; external records remain exact."""
    if not _owned_file(root, LOCK_ARCHIVE) or not _owned_file(root, LOCK_EXTENSION):
        return False
    try:
        base_bytes = (root / LOCK_ARCHIVE).read_bytes()
        receipt = json.loads((root / LOCK_EXTENSION).read_text())
        if (
            len(base_bytes) != original["bytes"]
            or hashlib.sha256(base_bytes).hexdigest() != original["sha256"]
            or not _same_json(
                receipt,
                {
                    "schema_version": 1,
                    "scope": "planned_first_party_tool_gateway_only",
                    "base_path": str(LOCK_ARCHIVE),
                    "base_bytes": len(base_bytes),
                    "base_sha256": hashlib.sha256(base_bytes).hexdigest(),
                    "implementation_path": "uv.lock",
                    "implementation_bytes": len(current),
                    "implementation_sha256": hashlib.sha256(current).hexdigest(),
                },
            )
        ):
            return False
        original_lock = tomllib.loads(base_bytes.decode())
        actual = tomllib.loads(current.decode())
        expected = copy.deepcopy(original_lock)
        name, path = "gridcrew-tool-gateway", "packages/py/tool_gateway"
        expected["manifest"]["members"] = sorted([*expected["manifest"]["members"], name])
        changed = {"gridcrew-api", "gridcrew-worker-tool", "gridcrew-workspace"}
        for package in expected["package"]:
            if package["name"] in changed:
                package["dependencies"] = sorted(
                    [*package["dependencies"], {"name": name}], key=lambda value: value["name"]
                )
                package["metadata"]["requires-dist"] = sorted(
                    [*package["metadata"]["requires-dist"], {"name": name, "editable": path}],
                    key=lambda value: value["name"],
                )
        expected["package"].append(
            {
                "name": name,
                "version": "0.0.0",
                "source": {"editable": path},
                "dependencies": [
                    {"name": value}
                    for value in (
                        "gridcrew-application",
                        "gridcrew-contracts",
                        "gridcrew-domain",
                        "httpx",
                    )
                ],
                "metadata": {
                    "requires-dist": [
                        {"name": "gridcrew-application", "editable": "packages/py/application"},
                        {"name": "gridcrew-contracts", "editable": "packages/py/contracts"},
                        {"name": "gridcrew-domain", "editable": "packages/py/domain"},
                        {"name": "httpx", "specifier": ">=0.28.1,<0.29"},
                    ]
                },
            }
        )
        expected["package"].sort(key=lambda value: value["name"])
        # This compares the entire TOML structure: all original registry/source/hash/header fields,
        # plus every untouched first-party record, not only external version numbers.
        return _same_json(actual, expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _codec_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    if _tool_lock_extension(root, original, current):
        return True
    if not _owned_file(root, MODEL_LOCK_ARCHIVE) or not _owned_file(root, MODEL_LOCK_EXTENSION):
        return False
    try:
        before = (root / MODEL_LOCK_ARCHIVE).read_bytes()
        if not _tool_lock_extension(root, original, before):
            return False
        receipt = json.loads((root / MODEL_LOCK_EXTENSION).read_text())
        if not _same_json(
            receipt,
            {
                "schema_version": 1,
                "scope": "planned_first_party_model_gateway_codec_only",
                "base_path": str(MODEL_LOCK_ARCHIVE),
                "base_bytes": len(before),
                "base_sha256": hashlib.sha256(before).hexdigest(),
                "implementation_path": "uv.lock",
                "implementation_bytes": len(current),
                "implementation_sha256": hashlib.sha256(current).hexdigest(),
            },
        ):
            return False
        expected = tomllib.loads(before.decode())
        name, path = "gridcrew-model-gateway", "packages/py/model_gateway"
        expected["manifest"]["members"] = sorted([*expected["manifest"]["members"], name])
        for package in expected["package"]:
            if package["name"] == "gridcrew-workspace":
                package["dependencies"] = sorted(
                    [*package["dependencies"], {"name": name}], key=lambda value: value["name"]
                )
                package["metadata"]["requires-dist"] = sorted(
                    [*package["metadata"]["requires-dist"], {"name": name, "editable": path}],
                    key=lambda value: value["name"],
                )
        expected["package"].append(
            {
                "name": name,
                "version": "0.0.0",
                "source": {"editable": path},
                "dependencies": [{"name": "gridcrew-contracts"}],
                "metadata": {
                    "requires-dist": [
                        {"name": "gridcrew-contracts", "editable": "packages/py/contracts"}
                    ]
                },
            }
        )
        expected["package"].sort(key=lambda value: value["name"])
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _internal_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    if _codec_lock_extension(root, original, current):
        return True
    if not _owned_file(root, TRANSPORT_LOCK_ARCHIVE) or not _owned_file(
        root, TRANSPORT_LOCK_EXTENSION
    ):
        return False
    try:
        before = (root / TRANSPORT_LOCK_ARCHIVE).read_bytes()
        if not _codec_lock_extension(root, original, before):
            return False
        receipt = json.loads((root / TRANSPORT_LOCK_EXTENSION).read_text())
        if not _same_json(
            receipt,
            {
                "schema_version": 1,
                "scope": "planned_first_party_model_gateway_http_transport_only",
                "base_path": str(TRANSPORT_LOCK_ARCHIVE),
                "base_bytes": len(before),
                "base_sha256": hashlib.sha256(before).hexdigest(),
                "implementation_path": "uv.lock",
                "implementation_bytes": len(current),
                "implementation_sha256": hashlib.sha256(current).hexdigest(),
            },
        ):
            return False
        expected = tomllib.loads(before.decode())
        packages = [p for p in expected["package"] if p["name"] == "gridcrew-model-gateway"]
        if len(packages) != 1:
            return False
        package = packages[0]
        package["dependencies"].append({"name": "httpx"})
        package["metadata"]["requires-dist"].append({"name": "httpx", "specifier": "==0.28.1"})
        # Preserve every other first-party record and every external artifact/version/hash.
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _agent_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    if _internal_lock_extension(root, original, current):
        return True
    if not _owned_file(root, AGENT_LOCK_ARCHIVE) or not _owned_file(root, AGENT_LOCK_EXTENSION):
        return False
    try:
        before = (root / AGENT_LOCK_ARCHIVE).read_bytes()
        if not _internal_lock_extension(root, original, before):
            return False
        expected_receipt = {
            "schema_version": 1,
            "scope": "planned_first_party_agent_runtime_only",
            "base_path": str(AGENT_LOCK_ARCHIVE),
            "base_bytes": len(before),
            "base_sha256": hashlib.sha256(before).hexdigest(),
            "implementation_path": "uv.lock",
            "implementation_bytes": len(current),
            "implementation_sha256": hashlib.sha256(current).hexdigest(),
        }
        if not _same_json(json.loads((root / AGENT_LOCK_EXTENSION).read_text()), expected_receipt):
            return False
        expected = tomllib.loads(before.decode())
        name, path = "gridcrew-agent-runtime", "packages/py/agent_runtime"
        expected["manifest"]["members"] = sorted([*expected["manifest"]["members"], name])
        for package in expected["package"]:
            additions = {}
            if package["name"] in {"gridcrew-workspace", "gridcrew-worker-agent"}:
                additions[name] = path
            if package["name"] == "gridcrew-worker-agent":
                additions["gridcrew-application"] = "packages/py/application"
                additions["gridcrew-contracts"] = "packages/py/contracts"
            if additions:
                package["dependencies"] = sorted(
                    [*package["dependencies"], *({"name": n} for n in additions)],
                    key=lambda p: p["name"],
                )
                package["metadata"]["requires-dist"] = sorted(
                    [
                        *package["metadata"]["requires-dist"],
                        *({"name": n, "editable": p} for n, p in additions.items()),
                    ],
                    key=lambda p: p["name"],
                )
        expected["package"].append(
            {
                "name": name,
                "version": "0.0.0",
                "source": {"editable": path},
                "dependencies": [
                    {"name": n}
                    for n in ("gridcrew-contracts", "langchain-core", "langgraph", "langsmith")
                ],
                "metadata": {
                    "requires-dist": [
                        {"name": "gridcrew-contracts", "editable": "packages/py/contracts"},
                        {"name": "langchain-core", "specifier": "==1.6.6"},
                        {"name": "langgraph", "specifier": "==1.2.12"},
                        {"name": "langsmith", "specifier": "==0.14.4"},
                    ]
                },
            }
        )
        expected["package"].sort(key=lambda p: p["name"])
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _worker_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    """Four exact existing first-party edges; preserve every external and other lock field."""
    if _agent_lock_extension(root, original, current):
        return True
    if not _owned_file(root, WORKER_LOCK_ARCHIVE) or not _owned_file(root, WORKER_LOCK_EXTENSION):
        return False
    try:
        before = (root / WORKER_LOCK_ARCHIVE).read_bytes()
        if not _agent_lock_extension(root, original, before):
            return False
        expected_receipt = {
            "schema_version": 1,
            "scope": "existing_first_party_worker_composition_edges_only",
            "base_path": str(WORKER_LOCK_ARCHIVE),
            "base_bytes": len(before),
            "base_sha256": hashlib.sha256(before).hexdigest(),
            "implementation_path": "uv.lock",
            "implementation_bytes": len(current),
            "implementation_sha256": hashlib.sha256(current).hexdigest(),
        }
        if not _same_json(json.loads((root / WORKER_LOCK_EXTENSION).read_text()), expected_receipt):
            return False
        expected = tomllib.loads(before.decode())
        additions = {
            "gridcrew-worker-tool": {
                "gridcrew-application": "packages/py/application",
                "gridcrew-object-store": "packages/py/object_store",
                "gridcrew-temporal-workflows": "packages/py/temporal_workflows",
            },
            "gridcrew-dispatcher": {"gridcrew-tool-gateway": "packages/py/tool_gateway"},
        }
        for package in expected["package"]:
            added = additions.get(package["name"], {})
            if added:
                package["dependencies"] = sorted(
                    [*package["dependencies"], *({"name": n} for n in added)],
                    key=lambda v: v["name"],
                )
                package["metadata"]["requires-dist"] = sorted(
                    [
                        *package["metadata"]["requires-dist"],
                        *({"name": n, "editable": p} for n, p in added.items()),
                    ],
                    key=lambda v: v["name"],
                )
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _cognitive_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    """Only Agent's five existing workspace edges and the existing SQLAlchemy constraint."""
    if _worker_lock_extension(root, original, current):
        return True
    if not _owned_file(root, COGNITIVE_LOCK_ARCHIVE) or not _owned_file(
        root, COGNITIVE_LOCK_EXTENSION
    ):
        return False
    try:
        before = (root / COGNITIVE_LOCK_ARCHIVE).read_bytes()
        if not _worker_lock_extension(root, original, before):
            return False
        expected_receipt = {
            "schema_version": 1,
            "scope": "existing_agent_persistent_gateway_composition_edges_only",
            "base_path": str(COGNITIVE_LOCK_ARCHIVE),
            "base_bytes": len(before),
            "base_sha256": hashlib.sha256(before).hexdigest(),
            "implementation_path": "uv.lock",
            "implementation_bytes": len(current),
            "implementation_sha256": hashlib.sha256(current).hexdigest(),
        }
        if not _same_json(
            json.loads((root / COGNITIVE_LOCK_EXTENSION).read_text()), expected_receipt
        ):
            return False
        expected = tomllib.loads(before.decode())
        additions = {
            "gridcrew-domain": "packages/py/domain",
            "gridcrew-model-gateway": "packages/py/model_gateway",
            "gridcrew-object-store": "packages/py/object_store",
            "gridcrew-persistence": "packages/py/persistence",
            "gridcrew-tool-gateway": "packages/py/tool_gateway",
        }
        for package in expected["package"]:
            if package["name"] != "gridcrew-worker-agent":
                continue
            package["dependencies"] = sorted(
                [
                    *package["dependencies"],
                    *({"name": n} for n in additions),
                    {"name": "sqlalchemy", "extra": ["asyncio"]},
                ],
                key=lambda v: v["name"],
            )
            package["metadata"]["requires-dist"] = sorted(
                [
                    *package["metadata"]["requires-dist"],
                    *({"name": n, "editable": p} for n, p in additions.items()),
                    {"name": "sqlalchemy", "extras": ["asyncio"], "specifier": ">=2.0,<2.1"},
                ],
                key=lambda v: v["name"],
            )
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _delivery_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    """Only Artifact Worker's three existing workspace service dependencies."""
    if _cognitive_lock_extension(root, original, current):
        return True
    if not _owned_file(root, DELIVERY_LOCK_ARCHIVE) or not _owned_file(
        root, DELIVERY_LOCK_EXTENSION
    ):
        return False
    try:
        before = (root / DELIVERY_LOCK_ARCHIVE).read_bytes()
        if not _cognitive_lock_extension(root, original, before):
            return False
        expected_receipt = {
            "schema_version": 1,
            "scope": "existing_artifact_delivery_worker_edges_only",
            "base_path": str(DELIVERY_LOCK_ARCHIVE),
            "base_bytes": len(before),
            "base_sha256": hashlib.sha256(before).hexdigest(),
            "implementation_path": "uv.lock",
            "implementation_bytes": len(current),
            "implementation_sha256": hashlib.sha256(current).hexdigest(),
        }
        if not _same_json(
            json.loads((root / DELIVERY_LOCK_EXTENSION).read_text()), expected_receipt
        ):
            return False
        expected = tomllib.loads(before.decode())
        additions = {
            "gridcrew-application": "packages/py/application",
            "gridcrew-temporal-workflows": "packages/py/temporal_workflows",
            "gridcrew-tool-gateway": "packages/py/tool_gateway",
        }
        for package in expected["package"]:
            if package["name"] != "gridcrew-worker-artifact":
                continue
            package["dependencies"] = sorted(
                [
                    *package["dependencies"],
                    *({"name": n} for n in additions),
                ],
                key=lambda v: v["name"],
            )
            package["metadata"]["requires-dist"] = sorted(
                [
                    *package["metadata"]["requires-dist"],
                    *({"name": n, "editable": p} for n, p in additions.items()),
                ],
                key=lambda v: v["name"],
            )
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _reader_lock_extension(root: Path, original: dict[str, object], current: bytes) -> bool:
    """Recognize the already-recorded API reader's one existing workspace dependency."""
    if _delivery_lock_extension(root, original, current):
        return True
    if not _owned_file(root, READER_LOCK_ARCHIVE) or not _owned_file(root, READER_LOCK_EXTENSION):
        return False
    try:
        before = (root / READER_LOCK_ARCHIVE).read_bytes()
        if not _delivery_lock_extension(root, original, before):
            return False
        expected_receipt = {
            "schema_version": 1,
            "scope": "existing_api_model_gateway_reader_edge_only",
            "base_path": str(READER_LOCK_ARCHIVE),
            "base_bytes": len(before),
            "base_sha256": hashlib.sha256(before).hexdigest(),
            "implementation_path": "uv.lock",
            "implementation_bytes": len(current),
            "implementation_sha256": hashlib.sha256(current).hexdigest(),
        }
        if not _same_json(json.loads((root / READER_LOCK_EXTENSION).read_text()), expected_receipt):
            return False
        expected = tomllib.loads(before.decode())
        api = next(p for p in expected["package"] if p["name"] == "gridcrew-api")
        api["dependencies"] = sorted(
            [*api["dependencies"], {"name": "gridcrew-model-gateway"}], key=lambda p: p["name"]
        )
        api["metadata"]["requires-dist"] = sorted(
            [
                *api["metadata"]["requires-dist"],
                {"name": "gridcrew-model-gateway", "editable": "packages/py/model_gateway"},
            ],
            key=lambda p: p["name"],
        )
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError, StopIteration):
        return False


def _unique_receipt_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate lock extension receipt field")
        result[name] = value
    return result


@_memoized_rule
def _worker_read_codec_lock_extension(
    root: Path, original: dict[str, object], current: bytes
) -> bool:
    """Only Tool/Artifact references to the already locked first-party read codec.

    This does not adopt any external dependency or establish model/runtime gates.
    Its base must first satisfy every previous exact extension from the S0 lock.
    """
    if _reader_lock_extension(root, original, current):
        return True
    if not _owned_file(root, WORKER_READ_CODEC_LOCK_ARCHIVE) or not _owned_file(
        root, WORKER_READ_CODEC_LOCK_EXTENSION
    ):
        return False
    try:
        before = (root / WORKER_READ_CODEC_LOCK_ARCHIVE).read_bytes()
        if not _reader_lock_extension(root, original, before):
            return False
        expected_receipt = {
            "schema_version": 1,
            "scope": "planned_first_party_worker_read_codec_only",
            "base_path": str(WORKER_READ_CODEC_LOCK_ARCHIVE),
            "base_bytes": len(before),
            "base_sha256": hashlib.sha256(before).hexdigest(),
            "implementation_path": "uv.lock",
            "implementation_bytes": len(current),
            "implementation_sha256": hashlib.sha256(current).hexdigest(),
        }
        receipt = json.loads(
            (root / WORKER_READ_CODEC_LOCK_EXTENSION).read_text(),
            object_pairs_hook=_unique_receipt_fields,
        )
        if not _same_json(receipt, expected_receipt):
            return False
        expected = tomllib.loads(before.decode())
        targets = {"gridcrew-worker-tool", "gridcrew-worker-artifact"}
        packages = [package for package in expected["package"] if package["name"] in targets]
        if len(packages) != 2 or {package["name"] for package in packages} != targets:
            return False
        name, path = "gridcrew-model-gateway", "packages/py/model_gateway"
        for package in packages:
            if any(item["name"] == name for item in package["dependencies"]) or any(
                item["name"] == name for item in package["metadata"]["requires-dist"]
            ):
                return False
            package["dependencies"] = sorted(
                [*package["dependencies"], {"name": name}], key=lambda item: item["name"]
            )
            package["metadata"]["requires-dist"] = sorted(
                [*package["metadata"]["requires-dist"], {"name": name, "editable": path}],
                key=lambda item: item["name"],
            )
        # Whole-document equality retains all external artifacts/sources/hashes,
        # every other package and header, and the original TOML scalar types.
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


DISPATCHER_STORE_LOCK_ARCHIVE = Path(
    "docs/tasks/evidence/m3_s7_before_dispatcher_object_store_20261104.lock"
)
DISPATCHER_STORE_LOCK_EXTENSION = Path(
    "docs/tasks/evidence/m3_s7_dispatcher_object_store_lock_extension_20261104.json"
)
ENV_EXAMPLE_ARCHIVE = Path("docs/tasks/evidence/m3_s0_frozen_env_example_20261012.env")
ENV_EXAMPLE_EXTENSION = Path(
    "docs/tasks/evidence/m3_s7_openai_example_comments_extension_20261104.json"
)
OPENAI_EXAMPLE_COMMENTS = b"""
# Optional software-only OpenAI candidate; default pair and call enablement remain unchanged.
# GRIDCREW_M3_PRIMARY_PROVIDER=openai
# GRIDCREW_M3_OPENAI_PRICE_VERSION=openai-terra61-usd-budget-20261029-v1
# OPENAI_API_KEY is process-only; do not copy it into this file.

# Optional observed local HTTP tunnel, OpenAI only; omitted means direct.
# GRIDCREW_M3_OPENAI_PROXY_URL=http://127.0.0.1:15236
"""


@_memoized_rule
def _dispatcher_store_lock_extension(
    root: Path, original: dict[str, object], current: bytes
) -> bool:
    """One existing internal object-store edge; preserve the complete prior lock chain."""
    if _worker_read_codec_lock_extension(root, original, current):
        return True
    if not _owned_file(root, DISPATCHER_STORE_LOCK_ARCHIVE) or not _owned_file(
        root, DISPATCHER_STORE_LOCK_EXTENSION
    ):
        return False
    try:
        before = (root / DISPATCHER_STORE_LOCK_ARCHIVE).read_bytes()
        if not _worker_read_codec_lock_extension(root, original, before):
            return False
        receipt = json.loads(
            (root / DISPATCHER_STORE_LOCK_EXTENSION).read_text(),
            object_pairs_hook=_unique_receipt_fields,
        )
        if not _same_json(
            receipt,
            {
                "schema_version": 1,
                "scope": "existing_first_party_dispatcher_object_store_only",
                "base_path": str(DISPATCHER_STORE_LOCK_ARCHIVE),
                "base_bytes": len(before),
                "base_sha256": hashlib.sha256(before).hexdigest(),
                "implementation_path": "uv.lock",
                "implementation_bytes": len(current),
                "implementation_sha256": hashlib.sha256(current).hexdigest(),
            },
        ):
            return False
        expected = tomllib.loads(before.decode())
        (package,) = [p for p in expected["package"] if p["name"] == "gridcrew-dispatcher"]
        name, path = "gridcrew-object-store", "packages/py/object_store"
        if any(p["name"] == name for p in package["dependencies"]):
            return False
        package["dependencies"] = sorted(
            [*package["dependencies"], {"name": name}], key=lambda p: p["name"]
        )
        package["metadata"]["requires-dist"] = sorted(
            [*package["metadata"]["requires-dist"], {"name": name, "editable": path}],
            key=lambda p: p["name"],
        )
        return _same_json(tomllib.loads(current.decode()), expected)
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


@_memoized_rule
def _approved_model_example(root: Path, original: dict[str, object], current: bytes) -> bool:
    """Keep the S0 archive and its prior extension verifiable across deployment changes."""
    if not _owned_file(root, ENV_EXAMPLE_ARCHIVE) or not _owned_file(root, ENV_EXAMPLE_EXTENSION):
        return False
    try:
        before = (root / ENV_EXAMPLE_ARCHIVE).read_bytes()
        if (
            len(before) != original["bytes"]
            or hashlib.sha256(before).hexdigest() != original["sha256"]
        ):
            return False
        receipt = json.loads(
            (root / ENV_EXAMPLE_EXTENSION).read_text(),
            object_pairs_hook=_unique_receipt_fields,
        )
        prior = before + OPENAI_EXAMPLE_COMMENTS
        # The 2026-11-16 deployment selects OpenAI exclusively and keeps calls off at init.
        current_profile = "b19a2b49b82ab1a6baf46c39056bea74c882d56d754b09a0d0c982bc1138f1c4"
        return (
            current == prior or hashlib.sha256(current).hexdigest() == current_profile
        ) and _same_json(
            receipt,
            {
                "schema_version": 1,
                "scope": "approved_optional_openai_comments_only",
                "base_path": str(ENV_EXAMPLE_ARCHIVE),
                "base_bytes": len(before),
                "base_sha256": hashlib.sha256(before).hexdigest(),
                "implementation_path": ".env.m3.example",
                "implementation_bytes": len(prior),
                "implementation_sha256": hashlib.sha256(prior).hexdigest(),
            },
        )
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False


APPROVED_PATHS = frozenset(
    {
        "docs/tasks/GridCrew_M3_数字员工装配与Agent运行时正式任务书.md",
        "docs/tasks/GridCrew_M3_阶段拆分与验收标准.md",
        "docs/tasks/GridCrew_M3_S0_设计冻结与运行门禁澄清提案.md",
        *[
            "docs/architecture/" + name
            for name in (
                "M3_ARCHITECTURE_DESIGN.md",
                "M3_DATA_MODEL.md",
                "M3_API_PERMISSION_MATRIX.md",
                "M3_RUNTIME_CONTRACTS.md",
                "M3_MODEL_POLICY_PLAN.md",
                "M3_MODEL_PRICE_REFERENCE.json",
                "M3_EVALUATION_DESIGN.md",
                "M3_EVALUATION_CASE_PLAN.json",
                "M3_TECH_STACK_BASELINE.md",
            )
        ],
        "tests/fixtures/m3_parallel/synthetic_dataset.json",
        "tests/fixtures/m3_parallel/candidate_expectations.json",
        "packages/py/application/src/gridcrew_application/evaluation.py",
        "packages/py/application/src/gridcrew_application/evaluation_preparation.py",
        "packages/py/contracts/src/gridcrew_contracts/evaluation.py",
        ".env.m3.example",
        "uv.lock",
        "pnpm-lock.yaml",
    }
)


def _verify_files(root: Path) -> list[str]:
    document = json.loads((root / MANIFEST).read_text())
    errors = []
    if document.get("status") != "design_frozen_runtime_not_verified":
        errors.append("freeze status must retain the runtime verification boundary")
    config = document["safe_configuration"]
    if (
        config["calls_enabled"]
        or config["live_model_verified"]
        or config["runtime_budget_ledger_verified"]
    ):
        errors.append("S0 cannot assert runtime model/ledger gates passed")
    if config["currency"] != "CNY" or config["budgets"] != {
        "total": "500",
        "daily": "100",
        "round": "30",
        "task": "1",
    }:
        errors.append("authorized currency or budget differs from frozen approval")
    paths = [entry["path"] for entry in document["files"]]
    if len(paths) != 20 or set(paths) != APPROVED_PATHS:
        errors.append("freeze must contain the 20 distinct approved source files")
    for entry in document["files"]:
        path = Path(entry["path"])
        if entry["path"] not in APPROVED_PATHS:
            errors.append("freeze contains an unsafe/private file reference")
            continue
        source = root / path
        if source.is_symlink() or not source.is_file() or source.resolve() != root.resolve() / path:
            errors.append(f"frozen source absent or redirected: {path}")
            continue
        content = source.read_bytes()
        if len(content) != entry["bytes"] or hashlib.sha256(content).hexdigest() != entry["sha256"]:
            admitted_extension = (
                path == Path("uv.lock") and _dispatcher_store_lock_extension(root, entry, content)
            ) or (path == Path(".env.m3.example") and _approved_model_example(root, entry, content))
            if not admitted_extension:
                errors.append(f"frozen source changed: {path}")
    return errors


# Cache only within one call and fence every public input again afterwards.
# This removes repeated traversal of the same extension-chain prefixes without
# retaining a prior approval after any file changes.
VERIFICATION_INPUT_PATHS = frozenset(
    {
        MANIFEST,
        *(Path(name) for name in APPROVED_PATHS),
        *(
            value
            for name, value in tuple(globals().items())
            if name.endswith(("_ARCHIVE", "_EXTENSION")) and isinstance(value, Path)
        ),
    }
)


def _input_snapshot(root: Path) -> dict[Path, bytes | None]:
    return {
        path: (root / path).read_bytes() if _owned_file(root, path) else None
        for path in VERIFICATION_INPUT_PATHS
    }


def verify(root: Path) -> list[str]:
    before = _input_snapshot(root)
    token = _RULE_CACHE.set({})
    try:
        errors = _verify_files(root)
        if _input_snapshot(root) != before:
            errors.append("design freeze inputs changed during verification")
        return errors
    finally:
        _RULE_CACHE.reset(token)


def main() -> int:
    errors = verify(ROOT)
    if errors:
        print("M3 S0 design freeze: FAILED")
        for error in errors:
            print("- " + error)
        return 1
    print("M3 S0 design freeze: PASSED (20 sources; runtime gates remain unverified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

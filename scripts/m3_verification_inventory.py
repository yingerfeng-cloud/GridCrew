"""Complete M0-M3 integration routing, without running a service or claiming S7.

M3 PostgreSQL and HTTP protocol modules need their own actual fixtures. Routing
them into the legacy platform group would silently lack the required M3 database.
"""

from __future__ import annotations

from pathlib import Path

from scripts.m2_verification_results import HISTORICAL_DIAGNOSTIC
from scripts.m2_verification_results import integration_groups as legacy_groups
from scripts.m3_database_support import DATABASE_MODULES

HTTP_MODULES = tuple(
    "tests/integration/test_m3_" + name + ".py"
    for name in (
        "connector_process_credentials_http",
        "evaluation_journal_closings_http",
        "evaluation_journal_fences_http",
        "evaluation_journal_opening_http",
        "evaluation_journal_reconciliation_http",
        "persistent_document_service",
        "publication_protocol",
        "service_fences_http",
        "service_journal_http",
    )
)


def integration_groups(root: Path) -> dict[str, tuple[str, ...]]:
    """Every current module routes exactly once; new M3 coverage fails closed."""
    paths = tuple((root / "tests/integration").glob("test_*.py"))
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise RuntimeError("M3 integration inventory requires regular source files")
    actual = {str(path.relative_to(root)) for path in paths}
    declared = set(DATABASE_MODULES) | set(HTTP_MODULES)
    if len(declared) != len(DATABASE_MODULES) + len(HTTP_MODULES):
        raise RuntimeError("M3 integration fixture groups overlap")
    observed = {path for path in actual if Path(path).name.startswith("test_m3_")}
    if observed != declared:
        raise RuntimeError("M3 integration inventory has missing or unregistered modules")
    result = {
        name: tuple(path for path in group if path not in declared)
        for name, group in legacy_groups(root).items()
    }
    result.update(m3_database=DATABASE_MODULES, m3_http=HTTP_MODULES)
    routed = [path for group in result.values() for path in group]
    expected = actual - {"tests/integration/" + HISTORICAL_DIAGNOSTIC}
    if len(routed) != len(set(routed)) or set(routed) != expected:
        raise RuntimeError("M0–M3 integration inventory lost or duplicated source coverage")
    return result

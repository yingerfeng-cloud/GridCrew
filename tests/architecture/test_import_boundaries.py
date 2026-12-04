"""Executable M0 dependency rules for core Python packages."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY_ROOT = ROOT / "packages/py"


def imports_under(path: Path) -> set[str]:
    imported: set[str] = set()
    for source in path.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
    return imported


def test_domain_has_no_framework_dependencies() -> None:
    forbidden = {
        "gridcrew_tool_gateway",
        "gridcrew_model_gateway",
        "authlib",
        "boto3",
        "fastapi",
        "httpx",
        "httpx2",
        "joserfc",
        "pydantic",
        "pydantic_settings",
        "sqlalchemy",
        "temporalio",
    }
    assert imports_under(PY_ROOT / "domain/src").isdisjoint(forbidden)


def test_application_has_no_adapter_dependencies() -> None:
    forbidden = {
        "gridcrew_tool_gateway",
        "gridcrew_model_gateway",
        "asyncpg",
        "authlib",
        "boto3",
        "fastapi",
        "httpx",
        "httpx2",
        "joserfc",
        "sqlalchemy",
        "temporalio",
    }
    assert imports_under(PY_ROOT / "application/src").isdisjoint(forbidden)


def test_workflows_have_no_external_io_dependencies() -> None:
    forbidden = {
        "asyncpg",
        "boto3",
        "fastapi",
        "httpx",
        "pathlib",
        "requests",
        "sqlalchemy",
        "gridcrew_tool_gateway",
        "gridcrew_model_gateway",
    }
    assert imports_under(PY_ROOT / "temporal_workflows/src").isdisjoint(forbidden)


def test_core_packages_have_no_vendor_or_scenario_sdk() -> None:
    forbidden = {
        "anthropic",
        "dify",
        "fastgpt",
        "langchain",
        "langchain_core",
        "langgraph",
        "langsmith",
        "openai",
    }
    for package in PY_ROOT.iterdir():
        if package.is_dir():
            disallowed = (
                forbidden - {"langgraph", "langchain_core", "langsmith"}
                if package.name == "agent_runtime"
                else forbidden
            )
            assert imports_under(package / "src").isdisjoint(disallowed), package.name


def test_agent_runtime_uses_ports_without_direct_model_tool_or_lifecycle_io() -> None:
    forbidden = {
        "gridcrew_persistence",
        "gridcrew_tool_gateway",
        "gridcrew_model_gateway",
        "temporalio",
        "sqlalchemy",
        "asyncpg",
        "httpx",
        "requests",
        "boto3",
        "socket",
    }
    assert imports_under(PY_ROOT / "agent_runtime/src").isdisjoint(forbidden)


def test_core_package_names_are_platform_neutral() -> None:
    scenario_terms = {"dispatch", "forecast", "optimization", "ticket", "work_order"}
    names = {path.name.lower() for path in PY_ROOT.iterdir() if path.is_dir()}
    assert names.isdisjoint(scenario_terms)

"""The preserved commands must load repository plugins before pytest starts."""

import argparse
import sys

import pytest

from scripts import gridcrew


@pytest.mark.parametrize("command", ["test", "check"])
def test_repository_commands_invoke_pytest_as_a_python_module(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    invocations: list[list[str]] = []
    monkeypatch.setattr(gridcrew, "run", lambda args: invocations.append(list(args)))
    gridcrew.COMMANDS[command](argparse.Namespace())
    python_tests = [args for args in invocations if "pytest" in args]
    assert python_tests == [
        ["uv", "run", "python", "-m", "pytest", "-m", "not integration and not e2e"]
    ]


def test_unified_m2_command_invokes_the_real_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    invocations: list[list[str]] = []
    monkeypatch.setattr(gridcrew, "run", lambda args: invocations.append(list(args)))
    gridcrew.COMMANDS["verify-m2"](argparse.Namespace())
    assert invocations == [[sys.executable, "scripts/verify_m2.py"]]


def test_unified_entry_forwards_explicit_owned_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    invocations: list[list[str]] = []
    monkeypatch.setattr(gridcrew, "run", lambda args: invocations.append(list(args)))
    gridcrew.verify_m2(argparse.Namespace(resume_owned_attempt="/private/owned-attempt"))
    assert invocations == [
        [sys.executable, "scripts/verify_m2.py", "--resume-owned-attempt", "/private/owned-attempt"]
    ]

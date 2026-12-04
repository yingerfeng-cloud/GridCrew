"""The installed scorer pin changes when new delivery observation/producer code changes."""

from importlib.resources import files as original_files
from importlib.resources.abc import Traversable
from types import SimpleNamespace
from typing import cast

import pytest
from gridcrew_application import evaluation_case_judgments as judgments


@pytest.mark.parametrize(
    ("package", "name"),
    [
        ("gridcrew_application", "historical_task_delivery_authorization.py"),
        ("gridcrew_application", "evaluation_delivery_authorizations.py"),
        ("gridcrew_contracts", "task_delivery_authorizations.py"),
        ("gridcrew_contracts", "evaluation_delivery_authorizations.py"),
        ("gridcrew_persistence", "task_delivery_authorizations.py"),
        ("gridcrew_persistence", "historical_task_delivery_authorizations.py"),
        ("gridcrew_persistence", "task_agent_delivery_publication.py"),
    ],
)
def test_delivery_source_change_invalidates_installed_scorer_pin(
    monkeypatch: pytest.MonkeyPatch, package: str, name: str
) -> None:
    before = judgments.case_judgment_verifier_checksum()

    def changed_files(selected: str) -> Traversable:
        root = original_files(selected)
        if selected != package:
            return root

        def changed_resource(filename: str) -> Traversable:
            original = root.joinpath(filename)
            if filename != name:
                return original
            return cast(
                Traversable,
                SimpleNamespace(
                    read_bytes=lambda: original.read_bytes() + b"\n# synthetic change\n"
                ),
            )

        return cast(Traversable, SimpleNamespace(joinpath=changed_resource))

    monkeypatch.setattr(judgments, "files", changed_files)
    assert judgments.case_judgment_verifier_checksum() != before

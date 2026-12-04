"""Actual local logging subprocesses; no API listener or complete-window claim."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_observability.logging_config import uvicorn_log_config_path

from scripts.m3_application_support import api_command
from scripts.m3_database_support import ROOT, source_fingerprint
from scripts.m3_runtime_support import RuntimePack

MARKER = "m3-synthetic-uvicorn-private-body"
RUN_ID = "21000000-0000-4000-8000-000000000001"
COMMON = f"""
import asyncio
import json
import logging
import uvicorn
from gridcrew_observability.logging_config import uvicorn_log_config_path
from gridcrew_observability.runtime import _configure_logging
MARKER = {MARKER!r}
RUN_ID = {RUN_ID!r}

def server():
    return uvicorn.Config(
        'unused:app', log_config=str(uvicorn_log_config_path()), access_log=False
    )

class ProtectedArgument:
    def __str__(self):
        raise AssertionError(MARKER + '-argument-was-formatted')

def emit():
    for name in ('uvicorn', 'uvicorn.error', 'uvicorn.protocols.http'):
        logger = logging.getLogger(name)
        logger.error(MARKER + '-message')
        logger.error('unsafe argument %s', ProtectedArgument(), stack_info=True)
        try:
            raise RuntimeError(MARKER + '-exception')
        except RuntimeError as original:
            logger.error(
                'Exception in ASGI application\\n',
                exc_info=True,
                extra={{'body': MARKER, 'temporal_activity': {{
                    'run_id': RUN_ID, 'body': MARKER,
                }}}},
            )
            assert str(original) == MARKER + '-exception'
"""


def run_probe(code: str, *, expected_exit: int = 0) -> list[dict[str, Any]]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "SYSTEMROOT", "TMPDIR", "LANG", "VIRTUAL_ENV"}
    }
    environment["GRIDCREW_ENV_FILE"] = "/private/tmp/gridcrew-m3-log-export-no-env"
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and repository-owned synthetic probes.
        [sys.executable, "-c", COMMON + "\n" + code],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert completed.returncode == expected_exit, "Unexpected synthetic logging subprocess exit"
    output = completed.stdout + completed.stderr
    assert MARKER.encode() not in output
    assert b"Traceback (most recent call last)" not in output
    assert b"Stack (most recent call last)" not in output
    rows = [json.loads(line) for line in output.splitlines()]
    assert rows and all(isinstance(row, dict) for row in rows)
    return rows


@pytest.mark.parametrize(
    "steps",
    [
        ("server()",),
        ("server()", "_configure_logging('INFO')"),
        ("_configure_logging('INFO')", "server()"),
        ("server()", "_configure_logging('INFO')", "server()"),
    ],
    ids=["startup", "server-runtime", "runtime-server", "server-reconfiguration"],
)
def test_real_process_keeps_server_logs_private_at_each_actual_configuration_boundary(
    steps: tuple[str, ...],
) -> None:
    rows = run_probe("\n".join(step + "\nemit()" for step in steps))
    assert len(rows) == 9 * len(steps)
    for row in rows:
        assert row["source"] == "uvicorn" and row["level"] == "error"
        assert row["timestamp"]
        assert set(row) <= {
            "event",
            "source",
            "level",
            "timestamp",
            "error_type",
            "exception_observed",
            "temporalRunID",
        }
    failures = [row for row in rows if row["event"] == "uvicorn_application_failed"]
    assert len(failures) == 3 * len(steps)
    assert all(
        row["error_type"] == "RuntimeError"
        and row["exception_observed"] is True
        and row["temporalRunID"] == RUN_ID
        for row in failures
    )


def test_runtime_also_repairs_existing_default_server_handlers() -> None:
    # Compatibility for a preconfigured server: emission starts only after the
    # runtime repair. Official entry points already use the safe startup asset.
    rows = run_probe(
        "uvicorn.Config('unused:app', access_log=False)\n_configure_logging('INFO')\nemit()"
    )
    assert len(rows) == 9 and all(row["source"] == "uvicorn" for row in rows)


@pytest.mark.parametrize("phase", ["startup", "shutdown"])
@pytest.mark.parametrize("runtime_first", [False, True])
def test_actual_uvicorn_lifespan_failure_does_not_export_application_body(
    phase: str,
    runtime_first: bool,
) -> None:
    code = f"""
from uvicorn.lifespan.on import LifespanOn
if {runtime_first!r}:
    _configure_logging('INFO')

async def application(scope, receive, send):
    assert scope['type'] == 'lifespan'
    assert (await receive())['type'] == 'lifespan.startup'
    if {phase!r} == 'startup':
        raise RuntimeError(MARKER)
    await send({{'type': 'lifespan.startup.complete'}})
    assert (await receive())['type'] == 'lifespan.shutdown'
    await send({{'type': 'lifespan.shutdown.failed', 'message': MARKER}})

async def check():
    config = uvicorn.Config(
        application, lifespan='on', log_config=str(uvicorn_log_config_path()),
        access_log=False,
    )
    lifecycle = LifespanOn(config)
    await lifecycle.startup()
    if {phase!r} == 'startup':
        assert lifecycle.error_occured and lifecycle.should_exit
    else:
        await lifecycle.shutdown()
        assert lifecycle.shutdown_failed and lifecycle.should_exit

asyncio.run(check())
"""
    rows = run_probe(code)
    assert any(row["event"] == "uvicorn_" + phase + "_failed" for row in rows)
    if phase == "startup":
        assert any(row.get("error_type") == "RuntimeError" for row in rows)


def test_console_entry_passes_the_installed_safe_configuration_to_actual_uvicorn_config() -> None:
    rows = run_probe("""
from gridcrew_api.main import run
def configure_only(application, **kwargs):
    assert application == 'gridcrew_api.app:create_app'
    assert kwargs['factory'] is True and kwargs['access_log'] is False
    assert kwargs['log_config'] == str(uvicorn_log_config_path())
    uvicorn.Config(application, **kwargs)
    emit()
uvicorn.run = configure_only
run()
""")
    assert len(rows) == 9


def test_actual_uvicorn_factory_fatal_exit_is_private_before_runtime_initialization() -> None:
    rows = run_probe(
        """
import sys
from gridcrew_observability.privacy import safe_process_exception
assert sys.excepthook is sys.__excepthook__
cause = ValueError(MARKER + '-cause')
original = RuntimeError(MARKER + '-fatal')
original_args = original.args
def factory():
    exec(compile('raise original from cause', MARKER + '-private-path.py', 'exec'))
config = uvicorn.Config(
    factory, factory=True, log_config=str(uvicorn_log_config_path()), access_log=False
)
assert sys.excepthook is safe_process_exception
installed_hook = sys.excepthook
def observe_original(error_class, error, traceback):
    assert error_class is RuntimeError and error is original
    assert error.args is original_args and error.__cause__ is cause
    installed_hook(error_class, error, traceback)
    assert error is original and error.args is original_args and error.__cause__ is cause
    assert str(error) == MARKER + '-fatal' and str(cause) == MARKER + '-cause'
    print(json.dumps({'original_error_preserved': True, 'original_chain_preserved': True}))
sys.excepthook = observe_original
config.load()
""",
        expected_exit=1,
    )
    assert {"original_error_preserved": True, "original_chain_preserved": True} in rows
    failures = [row for row in rows if row.get("event") == "unhandled_process_error"]
    assert len(failures) == 1
    assert failures[0]["error_type"] == "RuntimeError"
    assert failures[0]["exception_observed"] is True


def test_m3_source_bound_foreground_command_uses_the_same_logging_asset() -> None:
    command = api_command(cast(RuntimePack, SimpleNamespace(plan={"ports": {"api": 36556}})))
    assert command[:3] == [str(ROOT / ".venv/bin/python"), "-m", "uvicorn"]
    assert command[command.index("--workers") + 1] == "1"
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert "--no-access-log" in command and "--no-server-header" in command
    assert Path(command[command.index("--log-config") + 1]).samefile(uvicorn_log_config_path())


def test_application_source_fingerprint_includes_the_new_logging_asset(tmp_path: Path) -> None:
    for name in ("pyproject.toml", "uv.lock", "infra/compose/compose.yaml"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture")
    asset = tmp_path / uvicorn_log_config_path().relative_to(ROOT)
    asset.parent.mkdir(parents=True)
    asset.write_bytes(uvicorn_log_config_path().read_bytes())
    before = source_fingerprint(tmp_path)
    asset.write_text(asset.read_text() + "\n")
    assert source_fingerprint(tmp_path) != before

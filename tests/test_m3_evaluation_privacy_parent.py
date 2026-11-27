"""Actual owned local Python/pipe/waitpid smoke; no GridCrew service or model.

Four short-lived protocol children represent the fixed roles only for this
software check. Their real producer/OS originals are not live M3 qualification.
"""

import asyncio
import base64
import copy
import json
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_worker_agent import evaluation_privacy_parent as m

from tests.test_m3_privacy_openings import prepare

CHILD = r"""
import base64
import hashlib
import json
import os
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from gridcrew_observability import privacy_process as source

script, role, plan_path, ready_path, final_path = sys.argv
plan = json.loads(Path(plan_path).read_bytes())
rows, lock, http_rows = [], threading.Lock(), []
def sink(kind, row, raw=b''):
    with lock:
        rows.append((kind, json.loads(json.dumps(row)), base64.b64encode(raw).decode()))
os.write(1, b'outer-private-bootstrap')
binding = source.StartupBinding(role, str(Path(source.__file__).parent),
    hashlib.sha256(Path(source.__file__).read_bytes()).hexdigest(),
    hashlib.sha256(Path(script).read_bytes()).hexdigest())
capture = source.ProcessOutputCapture(binding, sink, enabled=True)
capture.start()
os.write(1, b'inner-private-bootstrap')
if role == 'api':
    from fastapi import FastAPI
    from gridcrew_api.privacy_http_inventory import route_inventory
    from gridcrew_observability.privacy_http import PrivacyHTTP
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    @app.get('/protocol-original', operation_id='protocol_original')
    async def endpoint():
        return {'value': 'software-only'}
    @contextmanager
    def observer():
        yield None
    http = PrivacyHTTP(app, lambda kind,row,raw: http_rows.append(
        (kind, row, base64.b64encode(raw).decode())), observer,
        inventory_reader=route_inventory, epoch=capture.epoch,
        source_checksum=binding.source_checksum, descriptor_checksum=binding.descriptor_checksum,
        enabled=True)
    http.open_window(plan['run_id'], plan['checksum'], plan['scope_checksum'])
Path(ready_path).write_text(json.dumps({'process': rows[0], 'http': http_rows}))
if sys.stdin.buffer.readline() != b'GO\n':
    raise RuntimeError('owned protocol command absent')
capture.open_window(plan['run_id'], plan['checksum'], plan['scope_checksum'])
os.write(1, b'business-out')
os.write(2, b'business-err')
capture.stop(timeout=3)
capture.close_window()
Path(final_path).write_text(json.dumps(rows))
os.write(1, b'parent-tail-out')
os.write(2, b'parent-tail-err')
"""


def decode(rows: list[Any]) -> list[Any]:
    return [(kind, metadata, base64.b64decode(raw)) for kind, metadata, raw in rows]


def test_actual_four_owned_children_opening_capability_and_all_final_tail_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = asyncio.run(prepare())
    snapshot = x.snapshot.model_copy(
        update={
            "rules": x.snapshot.rules.model_copy(
                update={"privacy_witness_verifier_checksum": privacy_witness_verifier_checksum()}
            )
        }
    )
    plan = compile_run_privacy_plan(snapshot)
    payload = plan.model_dump(mode="json")
    from gridcrew_domain.assembly import payload_checksum

    payload["scope_checksum"] = payload_checksum(plan.scope.model_dump(mode="json"))
    script, plan_path = tmp_path / "protocol.py", tmp_path / "plan.json"
    script.write_text(CHILD)
    plan_path.write_text(json.dumps(payload))
    children: list[Any] = []
    caps, originals, route_records = [], [], []
    try:
        for role in ("api", "agent", "tool", "artifact"):
            ready, final = tmp_path / f"{role}-ready.json", tmp_path / f"{role}-final.json"
            child = subprocess.Popen(  # noqa: S603 -- fixed owned software child, no credentials
                [sys.executable, str(script), role, str(plan_path), str(ready), str(final)],
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C",
                    "LC_ALL": "C",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            children.append(child)
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                if child.poll() is not None:
                    assert child.stderr is not None
                    raise AssertionError(child.stderr.read().decode(errors="replace"))
                time.sleep(0.005)
            assert ready.exists(), "owned child did not publish its actual opening"
            startup = json.loads(ready.read_bytes())
            opening = decode([startup["process"]])[0]
            bad = copy.deepcopy(opening[1])
            bad["identity"]["ppid"] = os.getpid() + 1
            with pytest.raises(ValueError, match="parent"):
                m.bind_owned_process(
                    child, (opening[0], bad, opening[2]), producer_instance_id=uuid4()
                )
            cap = m.bind_owned_process(child, opening, producer_instance_id=uuid4())
            caps.append(cap)
            originals.append(final)
            route_records.extend(decode(startup["http"]))
        owned = m.bind_owned_opening(plan, caps, route_records)
        roster, routes = m.verify_owned_opening(owned, plan)
        # Fork diagnostics precede ps execution and leave the opened identities intact.
        run = subprocess.run

        def noisy_fork(argv: list[str], **kwargs: Any) -> Any:
            return run(
                ["/bin/sh", "-c", 'echo fork-diagnostic >&2\nexec "$@"', "fork-test", *argv],
                **kwargs,
            )

        monkeypatch.setattr(subprocess, "run", noisy_fork)
        assert m.verify_owned_opening(owned, plan) == (roster, routes)
        assert {row["role"] for row in roster} == {"api", "agent", "tool", "artifact"}
        assert {row["identity"]["pid"] for row in roster} == {child.pid for child in children}
        assert all(row["identity"]["ppid"] == os.getpid() for row in roster)
        assert len(routes) == 1 and routes[0]["inventory_raw_sha256"]
        with pytest.raises(TypeError):
            pickle.dumps(owned)
        with pytest.raises(TypeError):
            pickle.dumps(caps[0])
        with pytest.raises(ValueError):
            m.verify_owned_opening({"processes": roster}, plan)
        with pytest.raises(ValueError):
            m.verify_owned_opening(owned, plan.model_copy(update={"run_id": uuid4()}))
        metadata = {"run_id": str(plan.run_id), "task_id": str(plan.assignments[0].task_id)}
        with pytest.raises(ValueError, match="EOF"):
            caps[1].sealed_task_starts()
        with pytest.raises(ValueError, match="live window"):
            caps[0].record_task_start(metadata, b"api-has-no-worker-source")
        with pytest.raises(ValueError, match="live window"):
            caps[1].record_task_start({**metadata, "run_id": str(uuid4())}, b"wrong-run")
        caps[1].record_task_start(metadata, b"software-database-row")
        first_task = plan.assignments[0].task_id
        assert caps[1].observed_task_starts(plan.run_id, first_task) == (
            ("runtime_native_task_start", metadata, b"software-database-row"),
        )
        assert caps[1].observed_task_starts(plan.run_id, plan.assignments[1].task_id) == ()
        with pytest.raises(ValueError):
            caps[1].observed_task_starts(uuid4(), first_task)
        with pytest.raises(ValueError):
            caps[1].observed_task_starts(plan.run_id, uuid4())
        for child in children:
            child.stdin.write(b"GO\n")
            child.stdin.flush()
        for child, cap, final in zip(children, caps, originals, strict=True):
            deadline = time.monotonic() + 5
            while not final.exists() and time.monotonic() < deadline:
                time.sleep(0.005)
            records = decode(json.loads(final.read_bytes()))
            result = cap.seal(records, timeout_seconds=5)
            with pytest.raises(ValueError):
                cap.observed_task_starts(plan.run_id, first_task)
            seal, stdout, stderr = result
            assert [event[0] for event in result] == [
                "process_seal",
                "process_run_stdout",
                "process_run_stderr",
            ]
            assert stdout[2] == b"business-outparent-tail-out"
            assert stderr[2] == b"business-errparent-tail-err"
            assert b"bootstrap" not in stdout[2] + stderr[2]
            assert child.returncode == 0 and seal[1]["parent_waitpid"]["pid"] == child.pid
            assert seal[1]["parent_waitpid"]["parent_pid"] == os.getpid()
            assert seal[1]["parent_waitpid"]["wait_status"] == 0 and not seal[1]["gaps"]
            assert seal[1]["streams"]["stdout"]["parent_tail_bytes"] == len(b"parent-tail-out")
            assert seal[1]["streams"]["stderr"]["parent_eof_at"]
            assert cap.seal(records) == result
            expected = (
                (("runtime_native_task_start", metadata, b"software-database-row"),)
                if cap is caps[1]
                else ()
            )
            assert cap.sealed_task_starts() == expected
            with pytest.raises(ValueError, match="live window"):
                cap.record_task_start(metadata, b"late")
        with pytest.raises(ValueError):
            m.verify_owned_opening(owned, plan)  # Closed PIDs cannot reissue a live opening.
    finally:
        for child in children:
            if child.returncode is None:
                child.kill()
                child.wait(timeout=5)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()

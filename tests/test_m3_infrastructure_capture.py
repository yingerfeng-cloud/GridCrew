"""Actual owned Python/pipe/ps facts with explicit software container epochs.

No Docker, original application, SQL or model is contacted. Synthetic container
facts never become native provenance; only the temporary follower is real.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from gridcrew_observability.privacy_infrastructure_streams import ContainerStreamEvidence

from scripts import m3_infrastructure_capture as m

PREFIX = {"stdout": b"software-bootstrap-out\n", "stderr": b"software-bootstrap-err\n"}
SUFFIX = {"stdout": b"actual-child-run\x00\xff\n", "stderr": b"actual-child-error\n"}
LIMIT = 128 * 1024 * 1024


def epoch() -> m.Epoch:
    return m.Epoch(
        "a" * 64,
        "sha256:" + "b" * 64,
        "2026-11-02T01:00:00Z",
        "0001-01-01T00:00:00Z",
        True,
        os.getpid(),
        0,
        False,
        0,
        False,
        {"Type": "local", "Config": {}},
    )


@pytest.mark.parametrize(
    ("code", "stdout", "stderr"),
    [(1, b"", b"connection unavailable"), (0, b"{}", b"diagnostic")],
)
def test_failed_native_inspect_preserves_bounded_originals(
    monkeypatch: pytest.MonkeyPatch, code: int, stdout: bytes, stderr: bytes
) -> None:
    binary = Path(sys.executable).resolve()
    port = m.PinnedDockerCLI(binary, m.sha(binary.read_bytes()), "unix:///unused")
    result = subprocess.CompletedProcess(["inspect"], code, stdout, stderr)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    with pytest.raises(m.NativeInspectionUnavailable) as error:
        port.inspect(epoch().id)
    assert (error.value.identity, error.value.exit_code) == (epoch().id, code)
    assert (error.value.stdout, error.value.stderr) == (stdout, stderr)
    result.stderr = b"x" * 32769
    with pytest.raises(ValueError, match="exceeds") as oversized:
        port.inspect(epoch().id)
    assert not isinstance(oversized.value, m.NativeInspectionUnavailable)


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin native process launch")
def test_native_reader_execs_with_unchanged_stdio_and_closes_inherited_fds(tmp_path: Path) -> None:
    inherited = tmp_path / "private-fd"
    probe = (
        "import os, sys\n"
        "try: leaked = os.path.samestat(os.stat(sys.argv[1]), os.fstat(int(sys.argv[2])))\n"
        "except OSError: leaked = False\n"
        "os.write(1, b'original stdout'); os.write(2, b'original stderr')\n"
        "sys.exit(9 if leaked else 0)"
    )
    with inherited.open("wb") as stream:
        os.set_inheritable(stream.fileno(), True)
        command = [sys.executable, "-I", "-S", "-c", probe, str(inherited), str(stream.fileno())]
        argv, close_fds = m._read_command(command)
        with patch.object(os, "posix_spawn", wraps=os.posix_spawn) as native_spawn:
            result = subprocess.run(  # noqa: S603 -- local isolated descriptor probe
                argv, close_fds=close_fds, capture_output=True, timeout=3, check=False
            )
        native_spawn.assert_called_once()
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        b"original stdout",
        b"original stderr",
    )


class SoftwarePort:
    def __init__(
        self,
        *,
        stream_prefix: dict[str, bytes] = PREFIX,
        snapshot_B: dict[str, bytes] = PREFIX,
        partial_B_bytes: int | None = None,
        exit_code: int = 0,
        keep_stdout: bool = False,
        bulk_bytes: int | None = None,
    ) -> None:
        self.before, self.terminal = epoch(), False
        self.child: subprocess.Popen[bytes] | None = None
        self.snapshot_B = snapshot_B
        first = (
            stream_prefix["stdout"]
            if partial_B_bytes is None
            else stream_prefix["stdout"][:partial_B_bytes]
        )
        rest = stream_prefix["stdout"][len(first) :]
        if bulk_bytes is None:
            initial_stdout = f"os.write(1, {first!r})"
        else:
            initial_stdout = f"""
remaining = {bulk_bytes}
block = b'X' * 65536
while remaining:
    sent = os.write(1, block[:min(remaining, len(block))])
    remaining -= sent
"""
        self.command_value = [
            sys.executable,
            "-u",
            "-c",
            f"""
import os, sys
{initial_stdout}
os.write(2, {stream_prefix["stderr"]!r})
if {bool(rest)!r}:
    sys.stdin.buffer.readline()
    os.write(1, {rest!r})
sys.stdin.buffer.readline()
os.write(1, {SUFFIX["stdout"]!r})
os.write(2, {SUFFIX["stderr"]!r})
if {keep_stdout!r}:
    if os.fork() == 0:
        os.close(2)
        sys.stdin.buffer.readline()
        os._exit(0)
os._exit({exit_code!r})
""",
        ]

    def inspect(self, identity: str) -> bytes:
        assert identity == self.before.id
        observed = (
            replace(self.before, running=False, container_pid=0, finished_at="2026-11-02T02:00:00Z")
            if self.terminal
            else self.before
        )
        return json.dumps(asdict(observed)).encode()

    def command(self, identity: str) -> list[str]:
        assert identity == self.before.id
        return list(self.command_value)

    def snapshot(self, observed: m.Epoch) -> m.LogSnapshot:
        assert observed.id == self.before.id
        return m.software_snapshot(self, observed, dict(self.snapshot_B))

    def spawn(self, command: list[str]) -> subprocess.Popen[bytes]:
        assert command == self.command_value
        self.child = subprocess.Popen(  # noqa: S603 -- exact owned temporary Python fixture
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        return self.child

    def actual_child(self) -> subprocess.Popen[bytes]:
        assert self.child is not None
        return self.child

    def send(self, command: bytes) -> None:
        child = self.actual_child()
        assert child.stdin is not None
        child.stdin.write(command)
        child.stdin.flush()

    def normal_end(self) -> None:
        self.terminal = True
        self.send(b"stop\n")


class CaptureFactory:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.values: list[tuple[m.ContainerLogCapture, SoftwarePort]] = []

    def __call__(
        self, *, prefix: dict[str, bytes] = PREFIX, limit: int = LIMIT, **kwargs: Any
    ) -> tuple[m.ContainerLogCapture, SoftwarePort]:
        port = SoftwarePort(**kwargs)
        capture = m.ContainerLogCapture(
            port,
            epoch(),
            m.software_snapshot(port, epoch(), dict(prefix)),
            self.directory / ("capture-" + str(len(self.values))),
            max_stream_bytes=limit,
        )
        self.values.append((capture, port))
        return capture, port

    def cleanup(self) -> None:
        for capture, port in self.values:
            if port.child is None:
                continue
            child = port.child
            if child.stdin is not None and not child.stdin.closed:
                try:
                    child.stdin.write(b"cleanup\n")
                    child.stdin.flush()
                except BrokenPipeError:
                    pass
                finally:
                    try:
                        child.stdin.close()
                    except BrokenPipeError:
                        pass
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()  # Only this exact owned temporary follower.
                child.wait(timeout=2)
            for thread in capture.threads:
                thread.join(2)
            for pipe in (child.stdout, child.stderr):
                if pipe is not None:
                    pipe.close()


@pytest.fixture
def captures(tmp_path: Path) -> Iterator[CaptureFactory]:
    factory = CaptureFactory(tmp_path)
    try:
        yield factory
    finally:
        factory.cleanup()


def test_actual_split_owned_wait_both_eofs_and_raw_evidence(captures: CaptureFactory) -> None:
    capture, port = captures()
    capture.start()
    assert capture.wait_attached(3)
    child = port.actual_child()
    assert capture.identity is not None
    assert capture.identity["pid"] == child.pid and capture.identity["ppid"] == os.getpid()
    assert capture.identity["uid"] == os.getuid()
    port.normal_end()
    result = capture.finish(3)
    assert result["status"] == "closed_stream_evidence"
    assert result["source_kind"] == "explicit_software_port"
    assert result["privacy_claim"] == "not_established" and result["unavailable_codes"] == []
    assert result["native_wait"] == (child.pid, 0)
    for name in PREFIX:
        body = (capture.directory / (name + ".bin")).read_bytes()
        assert body == PREFIX[name] + SUFFIX[name]
        assert result["streams"][name]["sha256"] == m.sha(body)
        assert result["streams"][name]["eof_at"]
        assert (capture.directory / (name + ".bin")).stat().st_mode & 0o777 == 0o600
    report_path = capture.directory / "result.json"
    original = json.dumps(json.loads(report_path.read_bytes()), indent=2).encode() + b"\n"
    report_path.write_bytes(original)
    evidence = m.read_capture_evidence(capture)
    assert isinstance(evidence, ContainerStreamEvidence)
    assert evidence.report_raw == original and "result.json" not in evidence.files
    assert evidence.report["source_kind"] == "explicit_software_port"
    assert evidence.files["stdout.bin"] == PREFIX["stdout"] + SUFFIX["stdout"]


def test_A_B_growth_remains_in_suffix_cut_at_A(captures: CaptureFactory) -> None:
    B = {name: body + b"between-A-B\n" for name, body in PREFIX.items()}
    capture, port = captures(snapshot_B=B, stream_prefix=B)
    capture.start()
    assert capture.wait_attached(3)
    port.normal_end()
    result = capture.finish(3)
    assert result["status"] == "closed_stream_evidence"
    for name, A in PREFIX.items():
        row = result["streams"][name]
        suffix = (capture.directory / row["run_suffix_file"]).read_bytes()
        assert suffix == B[name][len(A) :] + SUFFIX[name]
        assert row["run_suffix_offset"] == len(A)
        assert row["pre_follow_growth_bytes"] == len(B[name]) - len(A)


def test_attachment_waits_for_all_B_bytes(captures: CaptureFactory) -> None:
    B = {name: body + b"full-B-growth\n" for name, body in PREFIX.items()}
    partial = len(PREFIX["stdout"]) + 1
    capture, port = captures(snapshot_B=B, stream_prefix=B, partial_B_bytes=partial)
    capture.start()
    outcome: list[bool] = []
    done = threading.Event()

    def attach() -> None:
        outcome.append(capture.wait_attached(3))
        done.set()

    waiter = threading.Thread(target=attach)
    waiter.start()
    with capture.condition:
        assert capture.condition.wait_for(
            lambda: capture.streams["stdout"]["observed_bytes"] >= partial, 3
        )
        assert capture.streams["stdout"]["prefix_matched"] is False
    assert not done.wait(0.05)
    port.send(b"release-rest-B\n")
    assert done.wait(3)
    waiter.join(3)
    assert outcome == [True]
    port.normal_end()
    assert capture.finish(3)["status"] == "closed_stream_evidence"


@pytest.mark.parametrize("defect", ["wrong_prefix", "nonzero", "missing_EOF", "manual_abort"])
def test_failed_native_follower_never_becomes_closed_proof(
    captures: CaptureFactory, defect: str
) -> None:
    cases: dict[str, dict[str, Any]] = {
        "wrong_prefix": {
            "stream_prefix": {"stdout": b"changed-prefix\n", "stderr": PREFIX["stderr"]}
        },
        "nonzero": {"exit_code": 2},
        "missing_EOF": {"keep_stdout": True},
        "manual_abort": {},
    }
    capture, port = captures(**cases[defect])
    capture.start()
    attached = capture.wait_attached(3)
    assert attached is (defect != "wrong_prefix")
    if defect == "manual_abort":
        capture.abort_follower()
    else:
        port.normal_end()
    result = capture.finish(0.2 if defect == "missing_EOF" else 3)
    assert result["status"] == "unavailable"
    expected = {
        "wrong_prefix": "bootstrap_prefix_mismatch",
        "nonzero": "follower_normal_wait_exit_zero_unavailable",
        "missing_EOF": "both_native_stream_EOFs_unavailable",
        "manual_abort": "follower_manually_terminated",
    }[defect]
    assert expected in result["unavailable_codes"]


@pytest.mark.parametrize("defect", ["empty_A", "restart", "nonblocking"])
def test_unsafe_prefix_or_epoch_profile_is_rejected_before_spawn(
    captures: CaptureFactory, defect: str
) -> None:
    capture, port = captures(
        prefix={"stdout": b"", "stderr": b""} if defect == "empty_A" else PREFIX
    )
    if defect == "restart":
        port.before = replace(port.before, restart_count=1)
    elif defect == "nonblocking":
        port.before = replace(
            port.before, logging={"Type": "local", "Config": {"mode": "non-blocking"}}
        )
    capture.start()
    assert not capture.wait_attached(0.1) and port.child is None
    assert capture.finish(0.1)["status"] == "unavailable"


def test_128MiB_profile_captures_93MiB_original_without_old_64MiB_limit(
    captures: CaptureFactory,
) -> None:
    size = 93 * 1024 * 1024
    A = {"stdout": b"X" * size, "stderr": PREFIX["stderr"]}
    capture, port = captures(
        prefix=A,
        snapshot_B=A,
        stream_prefix={"stdout": b"", "stderr": A["stderr"]},
        bulk_bytes=size,
    )
    assert capture.limit == LIMIT
    with pytest.raises(ValueError, match="bounded profile"):
        captures(limit=LIMIT + 1)
    capture.start()
    assert capture.wait_attached(10)
    port.normal_end()
    result = capture.finish(10)
    assert result["status"] == "closed_stream_evidence"
    assert result["streams"]["stdout"]["bytes"] == size + len(SUFFIX["stdout"])
    assert (capture.directory / "stdout.run-suffix.bin").read_bytes() == SUFFIX["stdout"]


def test_small_overflow_retains_original_prefix_and_remains_unavailable(
    captures: CaptureFactory,
) -> None:
    capture, port = captures(limit=len(PREFIX["stdout"]))
    capture.start()
    assert capture.wait_attached(3)
    port.normal_end()
    result = capture.finish(3)
    assert (
        result["status"] == "unavailable"
        and "stream_byte_bound_exceeded" in result["unavailable_codes"]
    )
    assert (capture.directory / "stdout.bin").read_bytes() == PREFIX["stdout"]

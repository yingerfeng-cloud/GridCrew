"""Finite owned Docker-log stream evidence, not a privacy or business-window proof.

No execution occurs on import. The real port only inspects and follows one exact
container; it never stops/restarts a container. Injected ports are labelled as
software evidence and cannot masquerade as the pinned Docker CLI port.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, SupportsIndex

from gridcrew_observability.privacy_infrastructure_streams import ContainerStreamEvidence

HEX = re.compile(r"[0-9a-f]{64}")
INSPECT = (
    '{"id":{{json .Id}},"image":{{json .Image}},'
    '"started_at":{{json .State.StartedAt}},"finished_at":{{json .State.FinishedAt}},'
    '"running":{{json .State.Running}},"container_pid":{{json .State.Pid}},'
    '"exit_code":{{json .State.ExitCode}},"oom":{{json .State.OOMKilled}},'
    '"restart_count":{{json .RestartCount}},"tty":{{json .Config.Tty}},'
    '"logging":{{json .HostConfig.LogConfig}}}'
)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def private_file(path: Path, raw: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class Epoch:
    id: str
    image: str
    started_at: str
    finished_at: str
    running: bool
    container_pid: int
    exit_code: int
    oom: bool
    restart_count: int
    tty: bool
    logging: dict[str, Any]

    @classmethod
    def from_raw(cls, raw: bytes) -> Epoch:
        value = json.loads(raw)
        if len(raw) > 32768 or set(value) != set(cls.__dataclass_fields__):
            raise ValueError("bounded exact native inspect projection required")
        return cls(**value)


def epoch_gap(expected: Epoch, observed: Epoch, *, terminal: bool) -> str | None:
    if (
        not HEX.fullmatch(expected.id)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", expected.image)
        or not expected.started_at
        or expected.started_at.startswith("0001-")
        or (observed.id, observed.image, observed.started_at)
        != (expected.id, expected.image, expected.started_at)
        or type(observed.restart_count) is not int
        or observed.restart_count != 0
        or expected.restart_count != 0
        or observed.tty is not False
        or observed.oom is not False
        or type(observed.exit_code) is not int
        or observed.logging.get("Type") != "local"
        or observed.logging.get("Config") not in ({}, {"mode": "blocking"})
        or observed.logging != expected.logging
    ):
        return "container_epoch_or_effective_logging_profile_unavailable"
    if terminal:
        if observed.running is not False or observed.finished_at.startswith("0001-"):
            return "container_not_natively_terminal"
        try:
            start = datetime.fromisoformat(observed.started_at.replace("Z", "+00:00"))
            end = datetime.fromisoformat(observed.finished_at.replace("Z", "+00:00"))
            if start.tzinfo is None or end.tzinfo is None or end <= start:
                raise ValueError
        except (ValueError, TypeError):
            return "container_terminal_time_unavailable"
    elif (
        observed.running is not True
        or type(observed.container_pid) is not int
        or observed.container_pid <= 0
    ):
        return "container_not_natively_running"
    return None


_NATIVE_SNAPSHOT = object()
_SOFTWARE_SNAPSHOT = object()


class LogSnapshot:
    """Nonserialized complete-snapshot receipt bound to its one port and epoch."""

    def __init__(
        self,
        issuer: object,
        port: Any,
        epoch: Epoch,
        streams: dict[str, bytes],
        facts: dict[str, Any],
        inspections: dict[str, bytes],
    ) -> None:
        if issuer not in (_NATIVE_SNAPSHOT, _SOFTWARE_SNAPSHOT):
            raise TypeError("snapshot producer required")
        self._issuer, self._port = issuer, port
        self._epoch = copy.deepcopy(asdict(epoch))
        self._streams = MappingProxyType(dict(streams))
        self._facts, self._inspections = copy.deepcopy(facts), dict(inspections)

    def __reduce_ex__(self, protocol: SupportsIndex) -> Any:
        raise TypeError("native snapshot receipt cannot be serialized")


def snapshot_originals(
    value: LogSnapshot, port: Any, epoch: Epoch
) -> tuple[dict[str, bytes], dict[str, Any], dict[str, bytes]]:
    if type(value) is not LogSnapshot or value._port is not port or value._epoch != asdict(epoch):
        raise ValueError("actual nonserialized port/epoch snapshot required")
    native = type(port) is PinnedDockerCLI
    if value._issuer is not (_NATIVE_SNAPSHOT if native else _SOFTWARE_SNAPSHOT):
        raise ValueError("snapshot native provenance differs")
    streams, facts = dict(value._streams), copy.deepcopy(value._facts)
    if set(streams) != {"stdout", "stderr"} or any(
        not isinstance(raw, bytes) or len(raw) > 134217728 for raw in streams.values()
    ):
        raise ValueError("complete bounded snapshot streams required")
    if facts["streams"] != {
        name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in streams.items()
    }:
        raise ValueError("snapshot original bytes differ")
    if facts["container_epoch"] != asdict(epoch) or set(value._inspections) != {"before", "after"}:
        raise ValueError("snapshot native epoch basis differs")
    for raw in value._inspections.values():
        if epoch_gap(epoch, Epoch.from_raw(raw), terminal=False):
            raise ValueError("snapshot inspect original differs")
    facts["source_kind"] = "pinned_docker_cli" if native else "explicit_software_port"
    if native:
        execution = facts["execution"]
        if (
            facts["command"] != [*port._base(), "logs", "--timestamps", epoch.id]
            or facts["binary_sha256"] != port.binary_sha256
            or facts["socket"] != port.socket
            or execution["exit_code"] != 0
            or execution["stdout_eof"] is not True
            or execution["stderr_eof"] is not True
        ):
            raise ValueError("snapshot fixed native command/exit basis differs")
    return streams, facts, dict(value._inspections)


def software_snapshot(port: Any, epoch: Epoch, streams: dict[str, bytes]) -> LogSnapshot:
    """Explicit nonnative test/source port; never issuable for PinnedDockerCLI."""
    if type(port) is PinnedDockerCLI:
        raise TypeError("software observations cannot become native")
    raw = json.dumps(asdict(epoch)).encode()
    facts = dict(
        source_kind="explicit_software_port",
        command=None,
        binary_sha256=None,
        socket=None,
        container_epoch=asdict(epoch),
        execution=None,
        streams={name: {"bytes": len(body), "sha256": sha(body)} for name, body in streams.items()},
    )
    return LogSnapshot(
        _SOFTWARE_SNAPSHOT, port, epoch, streams, facts, {"before": raw, "after": raw}
    )


class NativePort(Protocol):
    def inspect(self, identity: str) -> bytes: ...

    def snapshot(self, epoch: Epoch) -> LogSnapshot: ...

    def command(self, identity: str) -> list[str]: ...

    def spawn(self, command: list[str]) -> subprocess.Popen[bytes]: ...


class NativeInspectionUnavailable(ValueError):
    """A read-only CLI failure with its original bounded output and exact target."""

    def __init__(self, identity: str, result: subprocess.CompletedProcess[bytes]) -> None:
        super().__init__(f"native read-only inspect unavailable (exit {result.returncode})")
        self.identity = identity
        self.exit_code = result.returncode
        self.stdout = result.stdout
        self.stderr = result.stderr

    def consistent_with(self, expected: Epoch) -> bool:
        if self.identity != expected.id:
            return False
        if not self.stdout:
            return True
        try:
            observed = Epoch.from_raw(self.stdout)
        except (ValueError, TypeError):
            return False
        return observed == expected and epoch_gap(expected, observed, terminal=False) is None


def _read_command(command: list[str]) -> tuple[list[str], bool]:
    if sys.platform != "darwin":
        return command, True
    # CPython on macOS uses posix_spawn with close_fds=False. Starting a fresh
    # interpreter keeps the parent's gRPC fork handlers out of the evidence pipes.
    # Close every inherited descriptor except stdio before executing the pinned CLI.
    close_and_exec = (
        "import os, sys\n"
        "highest_fd = max(map(int, os.listdir('/dev/fd')))\n"
        "os.closerange(3, highest_fd + 1)\n"
        "os.execv(sys.argv[1], sys.argv[1:])"
    )
    return [sys.executable, "-I", "-S", "-c", close_and_exec, *command], False


@dataclass(frozen=True)
class PinnedDockerCLI:
    binary: Path
    binary_sha256: str
    socket: str

    def _base(self) -> list[str]:
        if (
            not self.binary.is_absolute()
            or sha(self.binary.read_bytes()) != self.binary_sha256
            or not self.socket.startswith("unix:///")
            or not HEX.fullmatch(self.binary_sha256)
        ):
            raise ValueError("pinned local Docker binary/socket required")
        return [str(self.binary), "--host", self.socket]

    def inspect(self, identity: str) -> bytes:
        if not HEX.fullmatch(identity):
            raise ValueError("exact native container ID required")
        argv, close_fds = _read_command([*self._base(), "inspect", "--format", INSPECT, identity])
        result = subprocess.run(
            argv,
            close_fds=close_fds,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
            env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
        )
        if max(len(result.stdout), len(result.stderr)) > 32768:
            raise ValueError("native inspect output exceeds its bounded projection")
        if result.returncode or result.stderr:
            raise NativeInspectionUnavailable(identity, result)
        return result.stdout

    def command(self, identity: str) -> list[str]:
        if not HEX.fullmatch(identity):
            raise ValueError("exact native container ID required")
        return [*self._base(), "logs", "--follow", "--timestamps", identity]

    def snapshot(self, epoch: Epoch) -> LogSnapshot:
        if not HEX.fullmatch(epoch.id):
            raise ValueError("exact native container ID required")
        before = self.inspect(epoch.id)
        if epoch_gap(epoch, Epoch.from_raw(before), terminal=False):
            raise ValueError("snapshot opening epoch differs")
        command = [*self._base(), "logs", "--timestamps", epoch.id]
        started = now()
        argv, close_fds = _read_command(command)
        child = subprocess.Popen(
            argv,
            close_fds=close_fds,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
        )
        try:
            stdout, stderr = child.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()  # This exact owned snapshot CLI, never a container lifecycle command.
            child.communicate()
            raise ValueError("bounded snapshot process timeout") from None
        ended = now()
        if child.returncode != 0 or max(len(stdout), len(stderr)) > 134217728:
            raise ValueError("complete bounded native bootstrap snapshot unavailable")
        after = self.inspect(epoch.id)
        if epoch_gap(epoch, Epoch.from_raw(after), terminal=False):
            raise ValueError("snapshot closing epoch differs")
        streams = {"stdout": stdout, "stderr": stderr}
        facts = dict(
            source_kind="pinned_docker_cli",
            command=command,
            binary_sha256=self.binary_sha256,
            socket=self.socket,
            container_epoch=asdict(epoch),
            execution=dict(
                pid=child.pid,
                parent_pid=os.getpid(),
                uid=os.getuid(),
                started_at=started,
                finished_at=ended,
                exit_code=child.returncode,
                stdout_eof=True,
                stderr_eof=True,
            ),
            streams={
                name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in streams.items()
            },
        )
        return LogSnapshot(
            _NATIVE_SNAPSHOT, self, epoch, streams, facts, {"before": before, "after": after}
        )

    def spawn(self, command: list[str]) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
            start_new_session=True,
        )


def process_identity(child: subprocess.Popen[bytes]) -> dict[str, Any]:
    arguments = child.args
    if not isinstance(arguments, (list, tuple)) or any(not isinstance(v, str) for v in arguments):
        raise ValueError("bounded original follower argv sequence required")
    argv = [str(value) for value in arguments]
    if len(argv) > 128 or sum(len(v.encode()) for v in argv) > 16384:
        raise ValueError("bounded original follower argv required")
    observed = subprocess.run(
        [
            "/bin/ps",
            "-p",
            str(child.pid),
            "-o",
            "uid=",
            "-o",
            "ppid=",
            "-o",
            "lstart=",
            "-o",
            "command=",
        ],
        capture_output=True,
        timeout=2,
        check=False,
        env={"LANG": "C", "LC_ALL": "C"},
    )
    parts = observed.stdout.decode().strip().split(None, 7)
    if (
        observed.returncode
        or observed.stderr
        or len(parts) != 8
        or (int(parts[0]), int(parts[1])) != (os.getuid(), os.getpid())
    ):
        raise ValueError("owned follower native identity unavailable")
    return dict(
        pid=child.pid,
        ppid=os.getpid(),
        uid=os.getuid(),
        native_started=" ".join(parts[2:7]),
        native_command=parts[7],
        argv=argv,
        ps_sha256=sha(observed.stdout),
        ps_stdout_hex=observed.stdout.hex(),
    )


class ContainerLogCapture:
    """One follower, two owned pipes, no container lifecycle mutations."""

    def __init__(
        self,
        port: NativePort,
        expected: Epoch,
        prefix: LogSnapshot,
        directory: Path,
        *,
        max_stream_bytes: int = 134217728,
        expected_exit_codes: tuple[int, ...] = (0,),
    ) -> None:
        self.port, self.expected, self.directory = port, expected, directory
        self.prefix, self.snapshot_A_facts, self.snapshot_A_inspections = snapshot_originals(
            prefix, port, expected
        )
        self.attachment_prefix = dict(self.prefix)
        self.snapshot_files: dict[str, Any] = {}
        self.observation_refs: dict[str, Any] = {}
        self.limit, self.expected_exit_codes = max_stream_bytes, expected_exit_codes
        if set(self.prefix) != {"stdout", "stderr"} or any(
            not isinstance(raw, bytes) for raw in self.prefix.values()
        ):
            raise ValueError("two original binary bootstrap prefixes required")
        if (
            not 1 <= max_stream_bytes <= 134217728
            or any(len(raw) > max_stream_bytes for raw in self.prefix.values())
            or not expected_exit_codes
            or any(code not in (0, 143) for code in expected_exit_codes)
        ):
            raise ValueError("fixed bounded profile and normal termination codes required")
        self.condition = threading.Condition()
        self.gaps: set[str] = set()
        self.streams: dict[str, dict[str, Any]] = {}
        self.threads: list[threading.Thread] = []
        self.observations: dict[str, Any] = {}
        self.child: subprocess.Popen[bytes] | None = None
        self.waited: tuple[int, int] | None = None
        self.identity: dict[str, Any] | None = None
        self.attached_at: str | None = None
        self._started = self._finished = False

    def _gap(self, code: str) -> None:
        with self.condition:
            self.gaps.add(code)
            self.condition.notify_all()

    def _inspect(self, phase: str, *, terminal: bool) -> Epoch:
        raw = self.port.inspect(self.expected.id)
        private_file(self.directory / (phase + ".inspect.json"), raw)
        observed = Epoch.from_raw(raw)
        with self.condition:
            self.observations[phase] = asdict(observed)
            self.observation_refs[phase] = dict(
                file=phase + ".inspect.json", bytes=len(raw), sha256=sha(raw)
            )
        gap = epoch_gap(self.expected, observed, terminal=terminal)
        if gap:
            self._gap(gap)
        if terminal and observed.exit_code not in self.expected_exit_codes:
            self._gap("container_normal_exit_unavailable")
        return observed

    def _save_snapshot(
        self,
        label: str,
        streams: dict[str, bytes],
        facts: dict[str, Any],
        inspections: dict[str, bytes],
    ) -> None:
        refs: dict[str, Any] = {"streams": {}, "native_inspect_files": {}}
        for name, raw in streams.items():
            file = name + (".prefix.bin" if label == "A" else ".snapshot-B.bin")
            private_file(self.directory / file, raw)
            refs["streams"][name] = dict(file=file, bytes=len(raw), sha256=sha(raw))
        for phase, raw in inspections.items():
            file = "snapshot-" + label + "-" + phase + ".inspect.json"
            private_file(self.directory / file, raw)
            refs["native_inspect_files"][phase] = dict(file=file, bytes=len(raw), sha256=sha(raw))
        file = "snapshot-" + label + "-facts.json"
        raw = json.dumps(facts, sort_keys=True).encode()
        private_file(self.directory / file, raw)
        refs["facts"] = dict(file=file, bytes=len(raw), sha256=sha(raw))
        self.snapshot_files[label] = refs

    def start(self) -> None:
        if self._started:
            raise ValueError("one immutable capture required")
        self._started = True
        self.directory.mkdir(mode=0o700)
        if (
            self.directory.is_symlink()
            or stat.S_IMODE(self.directory.stat().st_mode) != 0o700
            or self.directory.stat().st_uid != os.getuid()
        ):
            raise ValueError("new owned private directory required")
        self._save_snapshot("A", self.prefix, self.snapshot_A_facts, self.snapshot_A_inspections)
        if not any(self.prefix.values()):
            self._gap("nonempty_native_bootstrap_prefix_unavailable")
            return
        try:
            self._inspect("opening", terminal=False)
            if self.gaps:
                return
            snapshot = self.port.snapshot(self.expected)
            newer, facts, inspections = snapshot_originals(snapshot, self.port, self.expected)
            self._save_snapshot("B", newer, facts, inspections)
            if any(not newer[name].startswith(self.prefix[name]) for name in self.prefix):
                self._gap("snapshot_B_does_not_extend_original_A")
                return
            if any(len(raw) > self.limit for raw in newer.values()):
                self._gap("snapshot_B_byte_bound_exceeded")
                return
            self.attachment_prefix = newer
            command = self.port.command(self.expected.id)
            private_file(self.directory / "command.json", json.dumps(command).encode())
            self.child = self.port.spawn(command)
            for name in ("stdout", "stderr"):
                pipe = getattr(self.child, name)
                if pipe is None or not stat.S_ISFIFO(os.fstat(pipe.fileno()).st_mode):
                    raise ValueError("owned binary pipe required")
                self.streams[name] = dict(
                    bytes=0,
                    sha256=sha(b""),
                    observed_bytes=0,
                    observed_sha256=sha(b""),
                    prefix_bytes=len(self.prefix[name]),
                    prefix_sha256=sha(self.prefix[name]),
                    attachment_prefix_bytes=len(self.attachment_prefix[name]),
                    attachment_prefix_sha256=sha(self.attachment_prefix[name]),
                    pre_follow_growth_bytes=len(self.attachment_prefix[name])
                    - len(self.prefix[name]),
                    prefix_matched=not self.attachment_prefix[name],
                    eof_at=None,
                )
                thread = threading.Thread(target=self._drain, args=(name, pipe), daemon=True)
                self.threads.append(thread)
                thread.start()
            self.identity = process_identity(self.child)
            private_file(
                self.directory / "follower-identity.json", json.dumps(self.identity).encode()
            )
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            subprocess.SubprocessError,
        ):
            self._gap("native_start_or_identity_unavailable")

    def _drain(self, name: str, pipe: Any) -> None:
        digest, saved_digest, count = hashlib.sha256(), hashlib.sha256(), 0
        try:
            fd = os.open(
                self.directory / (name + ".bin"),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
            with os.fdopen(fd, "wb") as raw_file:
                while True:
                    raw = os.read(pipe.fileno(), 65536)
                    if not raw:
                        raw_file.flush()
                        os.fsync(raw_file.fileno())
                        # An early CLI EOF is never upgraded by a later stop.
                        self._inspect("eof-" + name, terminal=True)
                        with self.condition:
                            self.streams[name]["eof_at"] = now()
                            self.condition.notify_all()
                        return
                    prefix = self.attachment_prefix[name]
                    overlap = max(0, min(len(raw), len(prefix) - count))
                    if overlap and raw[:overlap] != prefix[count : count + overlap]:
                        self._gap("bootstrap_prefix_mismatch")
                    saved = raw[: max(0, self.limit - count)]
                    count += len(raw)
                    digest.update(raw)
                    if saved:
                        raw_file.write(saved)
                        raw_file.flush()
                        saved_digest.update(saved)
                    if count > self.limit:
                        self._gap("stream_byte_bound_exceeded")
                    with self.condition:
                        self.streams[name].update(
                            bytes=min(count, self.limit),
                            sha256=saved_digest.hexdigest(),
                            observed_bytes=count,
                            observed_sha256=digest.hexdigest(),
                            prefix_matched=count >= len(prefix),
                        )
                        self.condition.notify_all()
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            subprocess.SubprocessError,
        ):
            self._gap("stream_read_write_or_terminal_observation_unavailable")

    def wait_attached(self, timeout: float = 10) -> bool:
        if not 0 < timeout <= 30:
            raise ValueError("bounded attachment timeout required")
        with self.condition:
            ready = self.condition.wait_for(
                lambda: (
                    bool(self.gaps)
                    or (
                        len(self.streams) == 2
                        and all(v["prefix_matched"] for v in self.streams.values())
                    )
                ),
                timeout,
            )
            if not ready:
                self.gaps.add("bootstrap_attachment_timeout")
            if (
                self.gaps
                or self.identity is None
                or any(v["eof_at"] for v in self.streams.values())
            ):
                return False
        try:
            self._inspect("attached", terminal=False)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            subprocess.SubprocessError,
        ):
            self._gap("native_attachment_inspect_unavailable")
        with self.condition:
            if self.gaps or any(v["eof_at"] for v in self.streams.values()):
                return False
            self.attached_at = now()
            return True

    def finish(self, timeout: float = 10) -> dict[str, Any]:
        if self._finished or not 0 < timeout <= 60:
            raise ValueError("one bounded finish required")
        self._finished = True
        if self.attached_at is None:
            self._gap("attachment_not_established")
        try:
            self._inspect("closing", terminal=True)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            subprocess.SubprocessError,
        ):
            self._gap("native_terminal_inspect_unavailable")
        deadline = time.monotonic() + timeout
        if self.child is not None:
            while self.waited is None and time.monotonic() < deadline:
                try:
                    pid, status = os.waitpid(self.child.pid, os.WNOHANG)
                except ChildProcessError:
                    self._gap("exclusive_native_wait_unavailable")
                    break
                if pid:
                    self.waited = pid, status
                    self.child.returncode = os.waitstatus_to_exitcode(status)
                else:
                    with self.condition:
                        self.condition.wait(min(0.01, max(0, deadline - time.monotonic())))
            if (
                self.waited is None
                or not os.WIFEXITED(self.waited[1])
                or os.WEXITSTATUS(self.waited[1]) != 0
            ):
                self._gap("follower_normal_wait_exit_zero_unavailable")
        for thread in self.threads:
            thread.join(max(0, deadline - time.monotonic()))
        if (
            len(self.streams) != 2
            or any(thread.is_alive() for thread in self.threads)
            or any(v["eof_at"] is None for v in self.streams.values())
        ):
            self._gap("both_native_stream_EOFs_unavailable")
        if (
            len(self.streams) == 2
            and all(v["eof_at"] for v in self.streams.values())
            and not any(thread.is_alive() for thread in self.threads)
        ):
            for name, descriptor in self.streams.items():
                try:
                    fd = os.open(self.directory / (name + ".bin"), os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(stream.fileno())
                        if (
                            not stat.S_ISREG(info.st_mode)
                            or info.st_uid != os.getuid()
                            or stat.S_IMODE(info.st_mode) != 0o600
                        ):
                            raise ValueError("original stream file changed")
                        raw = stream.read(self.limit + 1)
                    if (
                        len(raw) != descriptor["bytes"]
                        or sha(raw) != descriptor["sha256"]
                        or not raw.startswith(self.attachment_prefix[name])
                    ):
                        raise ValueError("original stream bytes changed")
                    suffix = raw[len(self.prefix[name]) :]
                    file = name + ".run-suffix.bin"
                    private_file(self.directory / file, suffix)
                    descriptor.update(
                        run_suffix_file=file,
                        run_suffix_bytes=len(suffix),
                        run_suffix_sha256=sha(suffix),
                        run_suffix_offset=len(self.prefix[name]),
                    )
                except (OSError, ValueError):
                    self._gap("A_boundary_run_suffix_original_unavailable")
        with self.condition:
            result = dict(
                status="unavailable" if self.gaps else "closed_stream_evidence",
                source_kind="pinned_docker_cli"
                if type(self.port) is PinnedDockerCLI
                else "explicit_software_port",
                container_id=self.expected.id,
                container_started_at=self.expected.started_at,
                follower_identity=copy.deepcopy(self.identity),
                native_wait=self.waited,
                attached_at=self.attached_at,
                streams=copy.deepcopy(self.streams),
                native_observations=copy.deepcopy(self.observations),
                native_inspect_files=copy.deepcopy(self.observation_refs),
                snapshot_files=copy.deepcopy(self.snapshot_files),
                unavailable_codes=sorted(self.gaps),
                privacy_claim="not_established",
            )
        private_file(self.directory / "result.json", json.dumps(result, sort_keys=True).encode())
        return result

    def abort_follower(self) -> None:
        """Failure cleanup of this exact child only; never a container stop."""
        self._gap("follower_manually_terminated")
        if self.child is not None and self.waited is None:
            try:
                observed = process_identity(self.child)
                if self.identity is None or observed != self.identity:
                    self._gap("owned_follower_identity_changed")
                    return
                os.kill(self.child.pid, signal.SIGTERM)
            except (OSError, ValueError, subprocess.SubprocessError):
                self._gap("owned_follower_cleanup_unavailable")


def read_capture_evidence(capture: ContainerLogCapture) -> ContainerStreamEvidence:
    """Read this finished producer's originals without rewriting its native report.

    The returned bytes still require the independent stream and same-Run
    restoration validators. An unavailable/software capture stays so labelled.
    """
    if (
        type(capture) is not ContainerLogCapture
        or not capture._finished
        or any(thread.is_alive() for thread in capture.threads)
    ):
        raise ValueError("finished owned source capture required")
    directory = capture.directory
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("original owned private capture directory required")
    names = {"result.json", "command.json", "follower-identity.json"}
    names.update(
        phase + ".inspect.json"
        for phase in ("opening", "attached", "closing", "eof-stdout", "eof-stderr")
    )
    for label in ("A", "B"):
        names.add("snapshot-" + label + "-facts.json")
        names.update(
            "snapshot-" + label + "-" + phase + ".inspect.json" for phase in ("before", "after")
        )
    names.update(
        name + suffix
        for name in ("stdout", "stderr")
        for suffix in (".bin", ".prefix.bin", ".snapshot-B.bin", ".run-suffix.bin")
    )
    files = {}
    for path in sorted(directory.iterdir()):
        if path.name not in names:
            raise ValueError("unexpected member in owned source capture")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError("original owned600 source file required")
            limit = capture.limit if path.name.endswith(".bin") else 1048576
            body = stream.read(limit + 1)
        if len(body) > limit:
            raise ValueError("complete original source file exceeded profile")
        files[path.name] = body
    report_raw = files.pop("result.json")
    report = json.loads(report_raw)
    if (
        report.get("source_kind")
        != (
            "pinned_docker_cli"
            if type(capture.port) is PinnedDockerCLI
            else "explicit_software_port"
        )
        or report.get("container_id") != capture.expected.id
        or report.get("container_started_at") != capture.expected.started_at
    ):
        raise ValueError("original producer source/epoch differs")
    return ContainerStreamEvidence(MappingProxyType(report), MappingProxyType(files), report_raw)


class InitializerCapture:
    """Two original inspections of an already-finished initializer, never a run.

    This object performs no start, stop or log-follow operation. A native source
    label is issued only by the pinned Docker port; the independent seven-source
    verifier still checks the resource, epoch and actual Run opening boundary.
    """

    def __init__(self, port: NativePort, expected: Epoch, directory: Path) -> None:
        self.port, self.expected, self.directory = port, expected, directory
        self._opening_raw: bytes | None = None
        self._attempted = False
        self._finished = False

    @staticmethod
    def _require_terminal(expected: Epoch, observed: Epoch) -> None:
        if (
            epoch_gap(expected, observed, terminal=True)
            or observed.exit_code != 0
            or observed.container_pid != 0
            or observed != expected
        ):
            raise ValueError("unchanged successful original initializer epoch required")

    def start(self) -> None:
        if self._attempted:
            raise ValueError("one original initializer opening attempt required")
        self._attempted = True
        opening_raw = self.port.inspect(self.expected.id)
        self._require_terminal(self.expected, Epoch.from_raw(opening_raw))
        self.directory.mkdir(mode=0o700)
        private_file(self.directory / "opening.inspect.json", opening_raw)
        self._opening_raw = opening_raw

    def finish(self, run_opened_at: str) -> ContainerStreamEvidence:
        if self._opening_raw is None or self._finished:
            raise ValueError("one original initializer closing attempt after opening required")
        self._finished = True
        opened = datetime.fromisoformat(run_opened_at.replace("Z", "+00:00"))
        finished = datetime.fromisoformat(self.expected.finished_at.replace("Z", "+00:00"))
        if opened.tzinfo is None or finished.tzinfo is None or finished >= opened:
            raise ValueError("initializer must finish before the original Run opening")
        closing_raw = self.port.inspect(self.expected.id)
        self._require_terminal(self.expected, Epoch.from_raw(closing_raw))
        files = {"opening.inspect.json": self._opening_raw, "closing.inspect.json": closing_raw}
        report = {
            "container_id": self.expected.id,
            "container_started_at": self.expected.started_at,
            "source_kind": (
                "pinned_docker_cli"
                if type(self.port) is PinnedDockerCLI
                else "explicit_software_port"
            ),
            "native_observations": {
                phase: asdict(Epoch.from_raw(raw))
                for phase, raw in (("opening", self._opening_raw), ("closing", closing_raw))
            },
            "native_inspect_files": {
                phase: {
                    "file": phase + ".inspect.json",
                    "bytes": len(raw),
                    "sha256": sha(raw),
                }
                for phase, raw in (("opening", self._opening_raw), ("closing", closing_raw))
            },
        }
        report_raw = json.dumps(report, sort_keys=True, allow_nan=False).encode()
        private_file(self.directory / "closing.inspect.json", closing_raw)
        private_file(self.directory / "result.json", report_raw)
        return ContainerStreamEvidence(
            MappingProxyType(report), MappingProxyType(files), report_raw
        )

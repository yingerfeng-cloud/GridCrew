"""Process-owned health and draining; never a business execution authority."""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Literal, Protocol

from opentelemetry.metrics import CallbackOptions, Meter, Observation

from gridcrew_observability.owned_runtime_binding import open_owned_worker_sources
from gridcrew_observability.privacy_native_http import current_native_http_window

WorkerRole = Literal["agent", "tool", "artifact"]
Probe = Callable[[], Awaitable[bool]]


class ManagedWorker(Protocol):
    @property
    def is_running(self) -> bool: ...

    async def run(self) -> None: ...

    async def shutdown(self) -> None: ...


@dataclass(slots=True)
class WorkerHealth:
    """A fresh successful observation is required; process existence is insufficient."""

    freshness_seconds: float = 15
    phase: Literal["starting", "running", "draining", "failed", "stopped"] = "starting"
    observed_at: float | None = None
    dependencies_ready: bool = False

    @property
    def ready(self) -> bool:
        return (
            self.phase == "running"
            and self.dependencies_ready
            and self.observed_at is not None
            and monotonic() - self.observed_at <= self.freshness_seconds
        )

    def observe(self, ready: bool) -> None:
        self.dependencies_ready = ready
        self.observed_at = monotonic()

    def register_metrics(self, meter: Meter, role: WorkerRole) -> None:
        if role not in {"agent", "tool", "artifact"}:
            raise ValueError("Worker metrics require a bounded role")
        attributes = {"worker_role": role}

        def readiness(_: CallbackOptions) -> list[Observation]:
            return [Observation(int(self.ready), attributes)]

        def observation_age(_: CallbackOptions) -> list[Observation]:
            # Unknown is absent, not an invented zero-age successful observation.
            if self.observed_at is None:
                return []
            return [Observation(max(0, monotonic() - self.observed_at), attributes)]

        meter.create_observable_gauge(
            "gridcrew.worker.poll.ready",
            callbacks=[readiness],
            description="Fresh process-owned native queue and dependency readiness (0 or 1)",
        )
        meter.create_observable_gauge(
            "gridcrew.worker.poll.observation.age",
            unit="s",
            callbacks=[observation_age],
            description="Age of the last actual Worker readiness probe",
        )


class WorkerHealthServer:
    """Loopback-only, bounded GET endpoints; no credentials, identities or payloads."""

    def __init__(self, health: WorkerHealth, port: int) -> None:
        self.health = health
        self.port = port
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self._http_observer = current_native_http_window()
        if (
            self._http_observer is not None
            and self._http_observer.binding["profile"] != "worker_health"
        ):
            raise ValueError("Actual Worker health observer required")

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle, host="127.0.0.1", port=self.port, limit=2048, backlog=16
        )
        assert self._server.sockets is not None
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        for connection in tuple(self._connections):
            connection.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        observer = self._http_observer
        observation = observer.begin() if observer is not None else None
        if len(self._connections) >= 16:
            writer.close()
            if observer is not None:
                observer.end(observation)
            return
        current = asyncio.current_task()
        assert current is not None
        self._connections.add(current)
        observation_error = None
        try:
            async with asyncio.timeout(2):
                line = await reader.readline()
                total = len(line)
                while True:
                    header = await reader.readline()
                    total += len(header)
                    if total > 2048 or not header:
                        return
                    if header == b"\r\n":
                        break
                if line == b"GET /health/ready HTTP/1.1\r\n":
                    status = 200 if self.health.ready else 503
                elif line == b"GET /health/live HTTP/1.1\r\n":
                    status = 503 if self.health.phase in {"failed", "stopped"} else 200
                else:
                    status = 404
                body = json.dumps(
                    {"status": "ok" if status == 200 else "unavailable", "phase": self.health.phase}
                ).encode()
                reason = {200: "OK", 503: "Service Unavailable", 404: "Not Found"}[status]
                raw = (
                    f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                    + body
                )
                try:
                    writer.write(raw)
                except BaseException:
                    if observer is not None:
                        observer.write(observation, raw, False)
                    raise
                if observer is not None:
                    observer.write(observation, raw, True)
                await writer.drain()
                if observer is not None:
                    observer.drained(observation)
        except (TimeoutError, ValueError, ConnectionError):
            # No request content or underlying dependency errors are logged.
            observation_error = "health_transport_failed"
        except BaseException:
            observation_error = "health_handler_failed"
            raise
        finally:
            writer.close()
            try:
                async with asyncio.timeout(2):
                    await writer.wait_closed()
                if observer is not None and observation_error is None:
                    observer.drained(observation)
            except (TimeoutError, ConnectionError):
                observation_error = "health_close_failed"
            finally:
                self._connections.discard(current)
                if observer is not None:
                    observer.end(observation, error=observation_error)


async def run_owned_workers(
    workers: Sequence[ManagedWorker],
    *,
    stop: asyncio.Event | None = None,
    health_server: WorkerHealthServer | None = None,
    probe: Probe | None = None,
    probe_interval_seconds: float = 5,
    install_signals: bool = True,
    shutdown_timeout_seconds: float = 30,
) -> None:
    """Stop polling and drain all owned Workers, including on a sibling's fatal error.

    Signals are for exclusive process entry points, not shared service loops. An
    unsuccessful drain remains an error; it must never be reported as graceful.
    """
    if not workers or not 0 < probe_interval_seconds <= 30 or shutdown_timeout_seconds <= 0:
        raise ValueError("Owned Workers and bounded lifecycle intervals are required")
    if (health_server is None) != (probe is None):
        raise ValueError("Health server and actual dependency probe must be supplied together")
    stopped = stop if stop is not None else asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[
        tuple[signal.Signals, signal.Handlers | Callable[..., object] | int | None]
    ] = []
    tasks: list[asyncio.Task[None]] = []
    stop_task: asyncio.Task[bool] | None = None
    probe_task: asyncio.Task[None] | None = None
    drain_tasks: list[asyncio.Task[None]] = []
    cancelled_initializations: set[asyncio.Task[None]] = set()
    failure: BaseException | None = None

    async def observe() -> None:
        assert health_server is not None and probe is not None
        while True:
            try:
                async with asyncio.timeout(6):
                    ready = all(worker.is_running for worker in workers) and await probe()
            except Exception:
                ready = False
            health_server.health.observe(ready)
            await asyncio.sleep(probe_interval_seconds)

    try:
        if install_signals:
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous = signal.getsignal(signum)
                try:
                    loop.add_signal_handler(signum, stopped.set)
                except NotImplementedError:
                    continue
                installed.append((signum, previous))
        await open_owned_worker_sources()
        if health_server is not None:
            await health_server.start()
        tasks = [asyncio.create_task(worker.run()) for worker in workers]
        stop_task = asyncio.create_task(stopped.wait())
        if health_server is not None:
            health_server.health.phase = "running"
            probe_task = asyncio.create_task(observe())
        watched = [*tasks, stop_task]
        if probe_task is not None:
            watched.append(probe_task)
        finished, _ = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
        # A Worker failure concurrent with a stop signal must not be hidden.
        for task in tasks:
            if task in finished:
                task.result()
                raise RuntimeError("Worker exited before a managed drain")
        if probe_task in finished:
            assert probe_task is not None
            probe_task.result()
            raise RuntimeError("Worker health monitor exited unexpectedly")
    except BaseException as error:
        failure = error
    finally:
        if health_server is not None:
            health_server.health.phase = "failed" if failure is not None else "draining"
        if probe_task is not None:
            probe_task.cancel()
            await asyncio.gather(probe_task, return_exceptions=True)
        try:
            # The locked SDK validates BEFORE setting is_running. If a
            # sibling fails while another validate is pending, its shutdown
            # completion event can never be set. Cancel only that unstarted
            # run, without creating an eternally pending SDK shutdown. Running
            # Workers retain the normal native graceful-drain path.
            for worker, task in zip(workers, tasks, strict=False):
                if task.done():
                    continue
                if worker.is_running:
                    drain_tasks.append(asyncio.create_task(worker.shutdown()))
                else:
                    cancelled_initializations.add(task)
                    task.cancel()
            if tasks or drain_tasks:
                completed, pending = await asyncio.wait(
                    [*drain_tasks, *tasks], timeout=shutdown_timeout_seconds
                )
                for task in completed:
                    try:
                        task.result()
                    except BaseException as error:
                        if task in cancelled_initializations and isinstance(
                            error, asyncio.CancelledError
                        ):
                            continue
                        if failure is None:
                            failure = error
                if pending:
                    raise TimeoutError("Owned Worker drain exceeded its deadline")
        except BaseException as error:
            if failure is None:
                failure = error
            # Do not let a cancellation-resistant coroutine turn the soft
            # drain deadline into an unbounded await. The process supervisor
            # owns the hard termination deadline; that outcome is not graceful.
            for task in [*tasks, *drain_tasks]:
                task.cancel()
            if tasks or drain_tasks:
                completed, pending = await asyncio.wait([*tasks, *drain_tasks], timeout=2)
                await asyncio.gather(*completed, return_exceptions=True)
                if pending:
                    failure.add_note(
                        "Owned SDK cleanup did not finish; supervisor stop is required"
                    )
        finally:
            if stop_task is not None:
                stop_task.cancel()
                await asyncio.gather(stop_task, return_exceptions=True)
            if health_server is not None:
                health_server.health.phase = "failed" if failure is not None else "stopped"
                await health_server.close()
            for signum, previous in installed:
                loop.remove_signal_handler(signum)
                signal.signal(signum, previous)
    if failure is not None:
        raise failure

"""Bounded read recovery outside the version-locked business Workflow package."""

import asyncio
from contextvars import ContextVar
from typing import Any, cast

from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
from gridcrew_temporal_workflows.model_send_window_v2 import RemainingTemporalModelExecutionVerifier
from temporalio.client import Client, WorkflowHandle
from temporalio.service import RPCError, RPCStatusCode

# The installed SDK's old sticky route expires after ten seconds. Two-second
# read RPCs need a bounded window long enough to observe the server's fallback.
NATIVE_READ_ATTEMPTS = 5
NATIVE_READ_TIMEOUT_SECONDS = 12.0


class _ObservedReadHandle:
    def __init__(self, handle: WorkflowHandle[Any, Any], failure: ContextVar[bool | None]) -> None:
        self._handle, self._failure = handle, failure

    async def _read(self, name: str, *args: Any, **kwargs: Any) -> Any:
        try:
            return await getattr(self._handle, name)(*args, **kwargs)
        except RPCError as error:
            self._failure.set(
                error.status
                in {
                    # A remote read RPC can be cancelled by a stale Worker
                    # route. The base verifier rechecks actual Activity/Task
                    # cancellation before every observation and before a send.
                    RPCStatusCode.CANCELLED,
                    RPCStatusCode.UNAVAILABLE,
                    RPCStatusCode.DEADLINE_EXCEEDED,
                    RPCStatusCode.RESOURCE_EXHAUSTED,
                }
            )
            raise
        except (TimeoutError, asyncio.CancelledError):
            # External cancellation still propagates. Only the base verifier's
            # own bounded timeout turns this into native_unavailable below.
            self._failure.set(True)
            raise

    async def query(self, *args: Any, **kwargs: Any) -> Any:
        return await self._read("query", *args, **kwargs)

    async def describe(self, **kwargs: Any) -> Any:
        return await self._read("describe", **kwargs)


class _ObservedReadClient:
    def __init__(self, client: Client, failure: ContextVar[bool | None]) -> None:
        self._client, self._failure = client, failure

    @property
    def namespace(self) -> str:
        return self._client.namespace

    def get_workflow_handle(self, workflow_id: str, *, run_id: str) -> _ObservedReadHandle:
        # The original verifier still selects the exact fixed run and performs
        # all Query/Describe/native-context checks; no latest-run fallback.
        return _ObservedReadHandle(
            self._client.get_workflow_handle(workflow_id, run_id=run_id), self._failure
        )


class RestartTolerantModelExecutionVerifier(TemporalModelExecutionVerifier):
    def __init__(self, client: Client) -> None:
        self._read_failure: ContextVar[bool | None] = ContextVar(
            "gridcrew_model_admission_read_failure", default=None
        )
        super().__init__(cast(Client, _ObservedReadClient(client, self._read_failure)))

    async def _verify(
        self, binding: ModelExecutionBinding, request: ModelCallInputs | ModelCallRequest
    ) -> None:
        token = self._read_failure.set(None)
        try:
            async with asyncio.timeout(NATIVE_READ_TIMEOUT_SECONDS):
                for observation in range(NATIVE_READ_ATTEMPTS):
                    self._read_failure.set(None)
                    try:
                        # Re-enter the unchanged verifier, including cancellation,
                        # deadline, permissions, fixed-run Query and final Describe.
                        await super()._verify(binding, request)
                        return
                    except ModelExecutionProofRejected as error:
                        if (
                            str(error) != "model.execution.native_unavailable"
                            or self._read_failure.get() is not True
                            or observation + 1 == NATIVE_READ_ATTEMPTS
                        ):
                            raise
                    await asyncio.sleep(0.1 * (observation + 1))
        except TimeoutError:
            raise ModelExecutionProofRejected("model.execution.native_unavailable") from None
        finally:
            self._read_failure.reset(token)


class RestartTolerantRemainingModelExecutionVerifier(
    RestartTolerantModelExecutionVerifier, RemainingTemporalModelExecutionVerifier
):
    """The same read guard, retaining the explicit v2 remaining-time send window."""

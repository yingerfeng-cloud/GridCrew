"""Worker-owned real HTTP pools; original Gateway still owns every exchange and limit."""

from __future__ import annotations

from contextlib import AsyncExitStack

import httpx
from gridcrew_contracts.model_input_estimates import ModelPreparedInput
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_sending import CapturedModelExchange
from gridcrew_model_gateway.http_transport import (
    HttpModelTransport,
    ModelTimeoutObserver,
    ModelTransportInputError,
)
from opentelemetry import trace


class _BorrowedConnectionPool(httpx.AsyncBaseTransport):
    def __init__(self, pool: httpx.AsyncBaseTransport) -> None:
        self._pool = pool

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return await self._pool.handle_async_request(request)
        except httpx.HTTPError as error:
            # Export only existing finite exception types. No exception message,
            # request/response bytes, headers, endpoint or credential are observed.
            try:
                span = trace.get_current_span()
                if span.is_recording():
                    span.add_event(
                        "exception",
                        {
                            "exception.type": (
                                "ConnectError"
                                if isinstance(error, httpx.ConnectError)
                                else "ConnectionError"
                            ),
                            "exception.escaped": False,
                        },
                    )
            except BaseException:  # noqa: S110 -- passive diagnostics cannot replace the error.
                pass
            raise

    async def aclose(self) -> None:
        # The per-exchange Client does not own the process-lifetime pool.
        pass


class WorkerHttpModelTransport(HttpModelTransport):
    """Reuse established OpenAI proxy TLS connections without retrying an HTTP request.

    Each exchange delegates its entire validation, deadline, send window, single
    POST, body bound and receipt capture to the unchanged canonical adapter.
    Construction performs no network IO. Shutdown owns the real pool closure.
    """

    def __init__(
        self,
        *,
        openai_proxy_url: str,
        estimated_inputs_enabled: bool = False,
        observer: ModelTimeoutObserver | None = None,
    ) -> None:
        super().__init__(
            estimated_inputs_enabled=estimated_inputs_enabled,
            openai_proxy_url=openai_proxy_url,
            observer=observer,
        )
        self._pools: dict[str, httpx.AsyncBaseTransport] = {}
        self._resources = AsyncExitStack()
        self._closed = False

    async def exchange(
        self, prepared: ModelPreparedInput, send: ModelSendSnapshot
    ) -> CapturedModelExchange:
        if self._closed:
            raise ModelTransportInputError("worker_model_transport_closed")
        target = prepared.target
        if target.provider_profile != "openai_global_chat_v1":
            return await super().exchange(prepared, send)
        # Reject invalid bound inputs before constructing any network resource.
        self.validate(prepared)
        pool = self._pools.get(target.base_url)
        if pool is None:
            pool = httpx.AsyncHTTPTransport(
                retries=0,
                verify=True,
                trust_env=False,
                proxy=self._openai_proxy_url,
                limits=httpx.Limits(
                    max_connections=2,
                    max_keepalive_connections=2,
                    keepalive_expiry=120,
                ),
            )
            self._pools[target.base_url] = pool
            self._resources.push_async_callback(pool.aclose)
        adapter = HttpModelTransport(
            transport=_BorrowedConnectionPool(pool),
            estimated_inputs_enabled=self._estimated_inputs_enabled,
            openai_proxy_url=self._openai_proxy_url,
            observer=self._observer,
        )
        return await adapter.exchange(prepared, send)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pools.clear()
        await self._resources.aclose()

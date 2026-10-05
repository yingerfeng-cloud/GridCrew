"""Synthetic dependency probes, never Agent or milestone acceptance evidence."""

import argparse
import asyncio
import json
import socket
import sys
import warnings
from importlib.metadata import version
from typing import TypedDict

CONNECTIONS = []
AUDIT_CONNECTIONS = []
ORIGINAL_CONNECT = socket.socket.connect
ORIGINAL_CONNECT_EX = socket.socket.connect_ex


def allowed(address):
    if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
        raise RuntimeError("probe blocked non-loopback network connection")
    CONNECTIONS.append({"host": address[0], "port": address[1]})


def guarded_connect(sock, address):
    allowed(address)
    return ORIGINAL_CONNECT(sock, address)


def guarded_connect_ex(sock, address):
    allowed(address)
    return ORIGINAL_CONNECT_EX(sock, address)


socket.socket.connect = guarded_connect
socket.socket.connect_ex = guarded_connect_ex


def audit_connections(event, arguments):
    if event == "socket.connect":
        address = arguments[1]
        if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
            raise RuntimeError("probe audit hook blocked non-loopback connection")
        AUDIT_CONNECTIONS.append({"host": address[0], "port": address[1]})
    elif event == "socket.getaddrinfo" and arguments[0] not in {"127.0.0.1", "::1", None}:
        raise RuntimeError("probe audit hook blocked non-loopback name lookup")


sys.addaudithook(audit_connections)


class State(TypedDict):
    count: int


async def graph_checks():
    import langgraph_sdk  # Import compatibility only, no SDK client invocation.
    from langgraph.errors import GraphRecursionError
    from langgraph.graph import END, START, StateGraph
    from langsmith.utils import tracing_is_enabled

    assert langgraph_sdk is not None
    assert tracing_is_enabled() is False
    calls = []

    async def increment(state):
        calls.append(state["count"])
        return {"count": state["count"] + 1}

    builder = StateGraph(State)
    builder.add_node("increment", increment)
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    graph = builder.compile(checkpointer=None)
    result = await asyncio.wait_for(graph.ainvoke({"count": 1}, {"recursion_limit": 4}), 5)
    assert result == {"count": 2} and len(calls) == 1

    bounded_calls = []

    async def repeat(state):
        bounded_calls.append(state["count"])
        return {"count": state["count"] + 1}

    looping = StateGraph(State)
    looping.add_node("repeat", repeat)
    looping.add_edge(START, "repeat")
    looping.add_edge("repeat", "repeat")
    try:
        await asyncio.wait_for(
            looping.compile(checkpointer=None).ainvoke({"count": 0}, {"recursion_limit": 4}), 5
        )
    except GraphRecursionError:
        pass
    else:
        raise AssertionError("step cap did not stop recursive graph")
    assert 0 < len(bounded_calls) <= 4

    entered = asyncio.Event()
    cancelled = asyncio.Event()
    later_calls = []

    async def waiting(state):
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def later(state):
        later_calls.append(True)
        return {"count": 99}

    cancellation = StateGraph(State)
    cancellation.add_node("waiting", waiting)
    cancellation.add_node("later", later)
    cancellation.add_edge(START, "waiting")
    cancellation.add_edge("waiting", "later")
    cancellation.add_edge("later", END)
    task = asyncio.create_task(cancellation.compile(checkpointer=None).ainvoke({"count": 0}))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        try:
            await asyncio.wait_for(task, 5)
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("cancelled invocation returned a result")
        assert cancelled.is_set() and not later_calls
    finally:
        if not task.done():
            task.cancel()
    assert not CONNECTIONS and not AUDIT_CONNECTIONS, "graph probe attempted a network request"
    return {
        "linear_graph": "pass",
        "bounded_loop": "pass",
        "bounded_node_executions": len(bounded_calls),
        "cancellation_propagated": True,
        "post_cancel_node_executions": len(later_calls),
        "python_observed_network_attempts": 0,
        "tracing_enabled": False,
        "checkpointer": None,
        "model_or_tool_calls": 0,
    }


async def echo_app(scope, receive, send):
    if scope["type"] == "http":
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send(
            {"type": "http.response.body", "body": b'{"scope":"synthetic_dependency_probe"}'}
        )
    elif scope["type"] == "websocket":
        connect = await receive()
        assert connect["type"] == "websocket.connect"
        await send({"type": "websocket.accept"})
        while True:
            event = await receive()
            if event["type"] == "websocket.disconnect":
                return
            key = "text" if event.get("text") is not None else "bytes"
            await send({"type": "websocket.send", key: event[key]})


async def transport_checks():
    import httpx
    import uvicorn
    from websockets.asyncio.client import connect

    results = []
    for ws in ("auto", "websockets-sansio"):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        config = uvicorn.Config(
            echo_app,
            host="127.0.0.1",
            port=port,
            ws=ws,
            loop="asyncio",
            lifespan="off",
            access_log=False,
            log_level="error",
            ws_max_size=1024,
        )
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if serving.done():
                        await serving
                        raise AssertionError("server exited before startup")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                response = await client.get(f"http://127.0.0.1:{port}/health")
                assert response.status_code == 200
                assert response.json()["scope"] == "synthetic_dependency_probe"
            async with connect(
                f"ws://127.0.0.1:{port}/echo",
                proxy=None,
                open_timeout=5,
                close_timeout=2,
                max_size=1024,
            ) as client:
                for payload in ("GridCrew dependency probe", b"synthetic-binary"):
                    await client.send(payload)
                    assert await asyncio.wait_for(client.recv(), 5) == payload
                pong = await client.ping(b"probe")
                await asyncio.wait_for(pong, 5)
            results.append(
                {
                    "ws_configuration": ws,
                    "http_status": 200,
                    "text_echo": "pass",
                    "binary_echo": "pass",
                    "ping_pong": "pass",
                    "close": "pass",
                }
            )
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(serving, 5)
            finally:
                if not serving.done():
                    serving.cancel()
                listener.close()
    assert all(item["host"] in {"127.0.0.1", "::1"} for item in CONNECTIONS)
    return {
        "synthetic_uvicorn_transports": results,
        "python_guard_loopback_connections": len(CONNECTIONS),
        "python_audit_loopback_connections": len(AUDIT_CONNECTIONS),
        "non_loopback_connection_count": 0,
        "servers_closed": True,
        "guard_scope": "Python socket and audit observations, not OS-level isolation",
    }


async def main(mode):
    versions = {
        name: version(name)
        for name in (
            "langgraph",
            "langgraph-sdk",
            "websockets",
            "temporalio",
            "pydantic",
            "httpx",
            "uvicorn",
        )
    }
    expected = {
        "langgraph": "1.2.12",
        "langgraph-sdk": "0.4.5",
        "websockets": "16.1.1",
        "temporalio": "1.30.0",
        "pydantic": "2.13.5",
        "httpx": "0.28.1",
        "uvicorn": "0.35.0",
    }
    assert versions == expected
    result = {
        "scope": "isolated_synthetic_dependency_probe_not_business_acceptance",
        "versions": versions,
        "event_loop": type(asyncio.get_running_loop()).__name__,
        "mode": mode,
    }
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with asyncio.timeout(30):
            result["checks"] = await (graph_checks() if mode == "graph" else transport_checks())
        result["warnings"] = sorted({str(item.message) for item in caught})
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("graph", "transport"), required=True)
    parser.add_argument("--event-loop", choices=("asyncio", "uvloop"), default="asyncio")
    arguments = parser.parse_args()
    if arguments.event_loop == "uvloop":
        import uvloop

        uvloop.run(main(arguments.mode))
    else:
        asyncio.run(main(arguments.mode))

"""Only the owned native workflow dispatch can trigger a pending-start read."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from gridcrew_observability.privacy_task_starts import observe_task_starts, pending_start_observer
from gridcrew_worker_agent.evaluation_workflow_poll import (
    _LOCAL_HEADER,
    _METHODS,
    _dispatch,
    _upstream_metadata,
    observed_workflow_client,
)
from temporalio.api.workflowservice.v1 import (
    PollWorkflowTaskQueueRequest,
    PollWorkflowTaskQueueResponse,
    RespondWorkflowTaskCompletedRequest,
    RespondWorkflowTaskCompletedResponse,
)


@pytest.mark.parametrize("eager", [False, True])
def test_each_native_handoff_notifies_independently_of_its_history(eager: bool) -> None:
    method = "RespondWorkflowTaskCompleted" if eager else "PollWorkflowTaskQueue"
    request_type = RespondWorkflowTaskCompletedRequest if eager else PollWorkflowTaskQueueRequest
    request = request_type(namespace="owned", identity="worker").SerializeToString()
    task = PollWorkflowTaskQueueResponse(
        task_token=b"private", previous_started_event_id=11, started_event_id=18
    )
    task.workflow_execution.workflow_id, task.workflow_execution.run_id = "parent", str(uuid4())
    event = task.history.events.add(event_id=16)
    event.external_workflow_execution_cancel_requested_event_attributes.SetInParent()

    def read(namespace: str = "owned", identity: str = "worker") -> dict[str, Any] | None:
        response = RespondWorkflowTaskCompletedResponse(workflow_task=task) if eager else task
        return _dispatch(method, request, response.SerializeToString(), namespace, identity)

    assert read() == dict(
        kind="workflow",
        worker="worker",
        namespace="owned",
        workflow_id="parent",
        native_run_id=task.workflow_execution.run_id,
        sdk_started_event_id=18,
    )
    assert read("other") is None
    assert read(identity="another-worker") is None
    event.child_workflow_execution_canceled_event_attributes.SetInParent()
    assert read() is not None
    task.ClearField("history")
    assert read() is not None
    task.next_page_token = b"private-continuation"
    assert read() is not None
    parent = task.history.events.add(event_id=1).workflow_execution_started_event_attributes
    parent.parent_workflow_execution.workflow_id = "root"
    parent.parent_workflow_execution.run_id = str(uuid4())
    assert (read() or {})["parent_workflow_id"] == "root"
    assert (read() or {})["parent_run_id"] == parent.parent_workflow_execution.run_id
    task.query.query_type = "only-query"
    assert read() is None
    task.ClearField("query")
    task.queries["piggybacked"].query_type = "query-with-work"
    assert read() is not None
    task.started_event_id = 0
    assert read() is None
    task.started_event_id = 18
    task.task_token = b""
    assert read() is None
    assert _dispatch("DescribeNamespace", b"", b"", "owned", "worker") is None


def test_only_worker_methods_and_private_connection_capability_are_accepted() -> None:
    header = (_LOCAL_HEADER, "owned")
    metadata = [("client-version", "version"), header]
    assert _upstream_metadata(metadata, "owned") == [("client-version", "version")]
    assert _upstream_metadata([], "owned") is None
    assert _upstream_metadata(metadata, "another") is None
    assert _upstream_metadata([header, header], "owned") is None
    assert _upstream_metadata([(_LOCAL_HEADER, b"owned")], "owned") is None
    assert not {
        "StartWorkflowExecution",
        "ExecuteMultiOperation",
        "UpdateWorkflowExecution",
        "TerminateWorkflowExecution",
        "PollActivityTaskQueue",
    }.intersection(_METHODS)


@pytest.mark.asyncio
async def test_ordinary_client_stays_direct_and_owned_observer_rejects_other_endpoints() -> None:
    config = SimpleNamespace(
        target_host="qualification.example:7233",
        tls=False,
        api_key=None,
        rpc_metadata={},
        http_connect_proxy_config=None,
    )
    client = cast(Any, SimpleNamespace(service_client=SimpleNamespace(config=config)))
    async with observed_workflow_client(client) as active:
        assert active is client
    with observe_task_starts(lambda _: None):
        with pytest.raises(ValueError, match="local qualification"):
            async with observed_workflow_client(client):
                pytest.fail("Unowned target should be refused before binding")
        config.target_host, config.tls = "127.0.0.1:7233", True
        with pytest.raises(ValueError, match="local qualification"):
            async with observed_workflow_client(client):
                pytest.fail("A protected deployment should never enter the local observer")


def test_unassigned_workflow_arrival_opens_no_collector_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = uuid4()
    observe = pending_start_observer(uuid4(), {"owned"}, tenant)
    monkeypatch.setattr(
        "gridcrew_observability.privacy_task_starts.socket.socket",
        lambda *args: pytest.fail("Unassigned arrival reached the private socket"),
    )
    for workflow_id in ("unassigned-parent", f"gc-agent-approval-v1-{tenant.hex}-other"):
        observe(dict(kind="workflow", workflow_id=workflow_id))


def test_incremental_child_handoff_keeps_its_own_parent_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = uuid4()
    notify = pending_start_observer(uuid4(), {"assigned"}, tenant)
    connection = MagicMock()
    monkeypatch.setattr("gridcrew_observability.privacy_task_starts.socket.socket", connection)
    child = dict(
        kind="workflow",
        workflow_id=f"gc-agent-approval-v1-{tenant.hex}-x",
        native_run_id=str(uuid4()),
    )
    parent = dict(parent_workflow_id="assigned", parent_run_id=str(uuid4()))
    notify(child)
    notify({**child, **parent, "sdk_started_event_id": 3})
    notify({**child, "sdk_started_event_id": 7})
    notify({**child, "native_run_id": str(uuid4())})
    calls = connection.return_value.__enter__.return_value.sendall.call_args_list
    assert [json.loads(c.args[0]) for c in calls] == [
        {**child, **parent, "sdk_started_event_id": event} for event in (3, 7)
    ]

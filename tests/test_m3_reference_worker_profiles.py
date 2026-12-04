"""Profile compatibility on original queues; actual connections/processes are explicit ports."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_temporal_workflows.worker_profiles import (
    WorkerRole,
    has_profiled_native_poller,
    profiled_worker_instance,
    runtime_worker_identity,
)
from gridcrew_worker_artifact import main as artifact_main
from gridcrew_worker_artifact.reference_startup import load_reference_delivery_bindings
from gridcrew_worker_tool import main as tool_main
from gridcrew_worker_tool.reference_startup import load_reference_capability_bindings
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

from tests.test_m3_reference_worker_startup import prepared


@pytest.mark.parametrize("role", ["agent", "tool", "artifact"])
@pytest.mark.parametrize("usage_based", [False, True])
def test_identity_is_canonical_and_cannot_advertise_the_other_input_profile(
    role: WorkerRole, usage_based: bool
) -> None:
    identity = runtime_worker_identity("m3", role, usage_based=usage_based)
    assert identity is not None
    assert profiled_worker_instance(identity, role, usage_based=usage_based) is not None
    assert profiled_worker_instance(identity, role, usage_based=not usage_based) is None


@pytest.mark.parametrize("old_age", [0, 120])
def test_new_profile_readiness_rejects_a_live_incompatible_poller(old_age: int) -> None:
    new_identity = runtime_worker_identity("m3", "agent", usage_based=True)
    old_identity = runtime_worker_identity("m3", "agent")
    assert new_identity is not None and old_identity is not None
    current = PollerInfo(identity=new_identity)
    current.last_access_time.FromDatetime(datetime.now(UTC))
    old = PollerInfo(identity=old_identity)
    old.last_access_time.FromDatetime(datetime.now(UTC) - timedelta(seconds=old_age))
    response = DescribeTaskQueueResponse(pollers=[current, old])
    assert has_profiled_native_poller(response, "m3", "agent", usage_based=True) is (old_age != 0)


@pytest.mark.parametrize(
    "role,module,loader",
    [
        ("tool", tool_main, load_reference_capability_bindings),
        ("artifact", artifact_main, load_reference_delivery_bindings),
    ],
)
async def test_actual_role_entry_advertises_the_profile_of_its_read_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: WorkerRole, module: Any, loader: Any
) -> None:
    settings, _, _, _, engine = prepared(tmp_path, monkeypatch, role, False)
    bindings = await loader(settings, enabled=True)
    telemetry = Mock()
    monkeypatch.setattr(module, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(module, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(module, "verify_worker_collectors", AsyncMock())
    if role == "artifact":
        monkeypatch.setattr(module, "S3ObjectStore", lambda _: Mock())
    connect = AsyncMock(side_effect=RuntimeError("stop before a connection"))
    monkeypatch.setattr(module, "Client", SimpleNamespace(connect=connect))
    with pytest.raises(RuntimeError, match="stop before"):
        if role == "tool":
            await module.run_worker(settings, bindings=bindings)
        else:
            await module.run_worker(settings, delivery_bindings=bindings)
    identity = connect.call_args.kwargs["identity"]
    assert profiled_worker_instance(identity, role, usage_based=True) is not None
    assert profiled_worker_instance(identity, role, usage_based=False) is None
    telemetry.shutdown.assert_called_once()

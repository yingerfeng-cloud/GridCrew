"""HTTP → original 180-Task writer → exact profile/access/funding checks using explicit ports."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from gridcrew_api.runtime import InfrastructureRuntime
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.publication_funding import FundingLedgerFacts
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_suite_models import SuiteVersion
from gridcrew_persistence.models import Evidence, Task
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from gridcrew_temporal_workflows.constants import TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.worker_profiles import (
    WorkerRole,
    required_worker_queues,
    runtime_worker_identity,
    worker_profile_prefix,
)
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

from apps.api.tests.test_evaluation_start_routes import assert_no_assignments, client_for, post
from tests.fixtures.m3_evaluation_start import EvaluationStartFixture


class ReferenceStartFixture(EvaluationStartFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        snapshot = self.suite.snapshot.model_copy(
            update={
                "rules": pinned_evaluation_rules(usage_based=True),
                "model_settings": self.suite.snapshot.model_settings.model_copy(
                    update={"input_verification": "observed_usage_reference_v2"}
                ),
            }
        )
        self.suite = self.suite.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": payload_checksum(snapshot.model_dump(mode="json")),
            }
        )
        self.request_run = self.request_run.model_copy(
            update={"suite_checksum": self.suite.checksum}
        )
        self.service._current_rules = lambda: pinned_evaluation_rules(usage_based=True)
        stored_suite = self.rows[SuiteVersion][0]
        stored_suite.checksum = self.suite.checksum
        stored_suite.snapshot = snapshot.model_dump(mode="json")
        runtime = object.__new__(InfrastructureRuntime)
        runtime.__dict__.update(self.runtime.__dict__)
        runtime._usage_based = True
        self.runtime = cast(Any, runtime)
        self.funding = replace(self.funding, test_costs_enabled=True)
        self.rows[Evidence] = [
            r for r in self.rows[Evidence] if r.source_kind == "model_account_access_v1"
        ]
        self.bad: str | None = None
        roles: tuple[WorkerRole, ...] = ("agent", "tool", "artifact")
        self.roles = {
            queue: role for role in roles for queue, _ in required_worker_queues("m3", role)
        }
        self.identities = {
            role: runtime_worker_identity("m3", role, usage_based=True) for role in roles
        }
        self.identities["agent"] = (
            worker_profile_prefix("agent", usage_based=True) + self.inventory.binding_id.hex
        )

        async def funding(
            session: AsyncSession, tenant: UUID, *, test_costs_enabled: bool = False
        ) -> FundingLedgerFacts:
            assert session is cast(AsyncSession, self) and tenant == self.subject.tenant_id
            assert test_costs_enabled is True
            return self.funding

        monkeypatch.setattr(SqlPublicationFundingReader, "read_in_session", staticmethod(funding))

    async def describe(self, request: Any) -> DescribeTaskQueueResponse:
        queue = request.task_queue.name
        role = self.roles[queue]
        identity = self.identities[role]
        assert identity is not None
        poller = PollerInfo(identity=identity)
        poller.last_access_time.FromDatetime(datetime.now(UTC))
        if queue == TASK_TOOL_TASK_QUEUE:
            if self.bad == "missing":
                return DescribeTaskQueueResponse()
            if self.bad == "stale":
                poller.last_access_time.FromDatetime(datetime.now(UTC) - timedelta(minutes=2))
            if self.bad == "legacy":
                poller.identity = cast(str, runtime_worker_identity("m3", role))
            if self.bad == "mixed":
                old_identity = runtime_worker_identity("m3", role)
                assert old_identity is not None
                other = PollerInfo(identity=old_identity)
                other.last_access_time.FromDatetime(datetime.now(UTC))
                return DescribeTaskQueueResponse(pollers=[poller, other])
        if queue == COGNITIVE_TASK_QUEUE and self.bad == "binding":
            poller.identity = worker_profile_prefix("agent", usage_based=True) + uuid4().hex
        return DescribeTaskQueueResponse(pollers=[poller])


def test_matching_new_cohort_admits_original_180_tasks_without_account_bill_or_price_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ReferenceStartFixture(monkeypatch)
    client, path = client_for(f)
    with client:
        first = post(client, path, f)
        assert first.status_code == 202, first.text
        viewed = client.get(first.headers["Location"])
        assert viewed.status_code == 200, viewed.text
        f.dependencies.clear()
        second = post(client, path, f)
    assert first.json() == second.json() and len(f.rows[Task]) == 180
    assert viewed.json()["assessment"] == "not_scored"
    assert f.native.await_count == 20 and f.admissions == 2
    assert all(r.source_kind == "model_account_access_v1" for r in f.rows[Evidence])


def test_registration_captures_each_existing_queue_response_for_its_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ReferenceStartFixture(monkeypatch)
    capture = Mock()
    monkeypatch.setattr(
        "gridcrew_api.evaluation_start_admission.installed_m1_capture", lambda: capture
    )
    client, path = client_for(f)
    with client:
        accepted = post(client, path, f)
    assert accepted.status_code == 202, accepted.text
    calls = capture.runtime_pollers.call_args_list
    assert len(calls) == f.native.await_count == 20
    for read, saved in zip(f.native.await_args_list, calls, strict=True):
        (request,) = read.args
        run, namespace, queue, kind, raw = saved.args
        assert (str(run), namespace, queue, kind) == (
            accepted.json()["run_id"],
            request.namespace,
            request.task_queue.name,
            request.task_queue_type,
        )
        (poller,) = DescribeTaskQueueResponse.FromString(raw).pollers
        assert poller.identity == f.identities[f.roles[queue]] and poller.HasField(
            "last_access_time"
        )


@pytest.mark.parametrize(
    "fault", ["missing", "stale", "legacy", "mixed", "binding", "no_access", "funding_basis"]
)
def test_incompatible_worker_or_missing_source_creates_no_task_or_side_effect(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    f = ReferenceStartFixture(monkeypatch)
    f.bad = fault
    if fault == "no_access":
        f.rows[Evidence] = []
    if fault == "funding_basis":
        f.funding = replace(f.funding, test_costs_enabled=False)
    client, path = client_for(f)
    with client:
        result = post(client, path, f)
    assert result.status_code == 503, result.text
    assert_no_assignments(f)

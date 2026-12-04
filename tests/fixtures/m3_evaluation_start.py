"""Explicit SQL/IAM/native/funding ports for the real HTTP/writer/admission algorithm.

No model, bill, real PostgreSQL, Temporal RPC or object-storage proof is produced.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_api.evaluation_start_admission import require_evaluation_dispatch
from gridcrew_application.evaluation_runs import EvaluationRunSource
from gridcrew_application.publication_funding import FundingLedgerFacts
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts import DependencyName, DependencyStatus, ServiceStatus
from gridcrew_contracts.model_targets import ModelAccountAccessDocument, ModelAccountPriceDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_human_assignments import HumanAssignmentQueryFixture


class EvaluationStartFixture(HumanAssignmentQueryFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__()
        p = self.suite.snapshot.model_settings
        self.inventory = ModelTargetInventory(
            ModelGatewaySettings(
                paid_calls_authorized=True,
                egress_mode="synthetic_non_sensitive",
                calls_enabled=True,
                bailian_api_key=SecretStr("test-secret-bailian"),
                ark_api_key=SecretStr("test-secret-ark"),
                bailian_price_version=p.primary_price_version,
                ark_price_version=p.fallback_price_version,
            ),
            self.subject.tenant_id,
        )
        self.poller_identity = f"gridcrew-m3-agent:{self.inventory.binding_id.hex}"
        self.poller_age = 0
        self.dependencies = [
            DependencyStatus(name=n, status=ServiceStatus.OK)
            for n in (
                DependencyName.POSTGRESQL,
                DependencyName.TEMPORAL,
                DependencyName.S3,
                DependencyName.WORKER_AGENT,
                DependencyName.WORKER_TOOL,
                DependencyName.WORKER_ARTIFACT,
            )
        ]
        self.native = AsyncMock(side_effect=self.describe)
        self.runtime = SimpleNamespace(
            settings=generated_settings().model_copy(update={"runtime_profile": "m3"}),
            temporal_client=SimpleNamespace(
                namespace="software-admission",
                workflow_service=SimpleNamespace(describe_task_queue=self.native),
            ),
            dependencies=AsyncMock(side_effect=lambda: self.dependencies),
            evaluation_runs=self.writer,
            evaluation_run_queries=self.query_service,
        )
        self.funding = FundingLedgerFacts(
            self.subject.tenant_id, self.subject.principal_id, (), 0, 0, 0, datetime.now(UTC)
        )

        async def read(session: AsyncSession, tenant: UUID) -> FundingLedgerFacts:
            assert session is cast(AsyncSession, self) and tenant == self.subject.tenant_id
            return self.funding

        monkeypatch.setattr(SqlPublicationFundingReader, "read_in_session", staticmethod(read))
        self.admissions = 0

        async def admit(session: AsyncSession, source: EvaluationRunSource) -> None:
            self.admissions += 1
            await require_evaluation_dispatch(self.runtime, session, source)

        self.writer._admission = admit
        self.rows[Evidence] = []
        now = datetime.now(UTC)
        for target_key in (p.primary_target, p.fallback_target):
            target = self.inventory.descriptor_data(target_key)
            access = ModelAccountAccessDocument.model_validate(
                {
                    "profile": "gridcrew.model.account-access.v1",
                    "target": target,
                    "observed_at": now - timedelta(minutes=1),
                    "expires_at": now + timedelta(hours=2),
                    "provider_request_id": f"software:{target_key}",
                }
            )
            self.add_proof(access)
            self.add_proof(
                ModelAccountPriceDocument.model_validate(
                    {
                        "profile": "gridcrew.model.account-price.v1",
                        "target": target,
                        "access_evidence_checksum": payload_checksum(
                            access.model_dump(mode="json")
                        ),
                        "observed_at": now - timedelta(minutes=1),
                        "expires_at": now + timedelta(hours=2),
                        "quote_id": f"software-price:{target_key}",
                        "billing_model": target["model"],
                        "status": "account_quote_confirmed",
                        "currency": "CNY",
                        "unit": "per_1000000_tokens",
                        "input_tokens_lower_exclusive": 0,
                        "input_tokens_upper_inclusive": 32000,
                        "input_cny_per_million": "0.8",
                        "output_cny_per_million": "2.7",
                        "cache_discount_assumed": False,
                        "free_credit_assumed": False,
                        "batch_discount_assumed": False,
                    }
                )
            )

    def add_proof(self, document: ModelAccountAccessDocument | ModelAccountPriceDocument) -> None:
        from uuid import uuid4

        access = isinstance(document, ModelAccountAccessDocument)
        scope = self.suite.snapshot
        self.rows[Evidence].append(
            Evidence(
                id=uuid4(),
                tenant_id=scope.tenant_id,
                organization_id=scope.organization_id,
                workspace_id=scope.workspace_id,
                schema_version=1,
                verification_status="verified",
                source_kind="model_account_access_v1" if access else "model_account_price_v1",
                service_or_model_version=document.target.model,
                verification_details=document.model_dump(mode="json"),
                checksum=payload_checksum(document.model_dump(mode="json")),
                data_time=document.observed_at,
                request_id=document.provider_request_id
                if isinstance(document, ModelAccountAccessDocument)
                else document.quote_id,
                source=document.target.base_url
                if access
                else "gridcrew.server.model-account-price-mapping.v1",
            )
        )

    async def describe(self, request: Any) -> DescribeTaskQueueResponse:
        assert request.namespace == "software-admission"
        assert request.task_queue.name == COGNITIVE_TASK_QUEUE
        poller = PollerInfo(identity=self.poller_identity)
        poller.last_access_time.FromDatetime(datetime.now(UTC) - timedelta(seconds=self.poller_age))
        return DescribeTaskQueueResponse(pollers=[poller])

    async def scalars(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is Evidence:
            return list(self.rows[Evidence])
        return await super().scalars(query)

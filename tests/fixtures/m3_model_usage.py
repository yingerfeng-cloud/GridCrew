"""Actual response proof and usage writer; account proofs, SQL and blobs are explicit doubles."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.model_preparation import ModelPreparationDocument, ModelTargetQuotePin
from gridcrew_contracts.model_targets import ModelAccountAccessDocument, ModelAccountPriceDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_persistence.models import ActivityOperation, Evidence
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_observation_store import ObservationStoreFixture


class UsageFixture(ObservationStoreFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.fail_on: type[object] | None = None
        self.operation: ActivityOperation | None = None
        self.proof = SqlModelTransportObservations(
            cast(async_sessionmaker[AsyncSession], self),
            self.authorization,
            self.collector,
            self.blobs,
            normalize_transport_receipt,
            environment="test",
            usage_factory=SqlModelUsageEstimates,
        )
        r, send = self.context.request, self.context.send
        targets = (
            send.target,
            send.target.model_copy(
                update={
                    "target_key": "ark.cn.lite.260915",
                    "provider_profile": "ark_cn_chat_v3",
                    "model": "doubao-seed-2-1-lite-260915",
                    "credential_ref": "env:GRIDCREW_M3_ARK_API_KEY",
                    "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                }
            ),
        )
        pins = []
        for target in targets:
            access = ModelAccountAccessDocument(
                profile="gridcrew.model.account-access.v1",
                target=target,
                observed_at=send.sent_at - timedelta(seconds=30),
                expires_at=r.deadline + timedelta(seconds=30),
                provider_request_id="synthetic-access",
            )
            row = self.document(
                target.model,
                "model_account_access_v1",
                access.model_dump(mode="json"),
                target.base_url,
                access.provider_request_id,
                access.observed_at,
            )
            quote = ModelAccountPriceDocument(
                profile="gridcrew.model.account-price.v1",
                target=target,
                access_evidence_checksum=row.checksum,
                observed_at=access.observed_at,
                expires_at=access.expires_at,
                quote_id="synthetic-account-quote",
                billing_model=target.model,
                status="account_quote_confirmed",
                currency="CNY",
                unit="per_1000000_tokens",
                input_tokens_lower_exclusive=0,
                input_tokens_upper_inclusive=32000,
                input_cny_per_million=Decimal("1"),
                output_cny_per_million=Decimal("2"),
                cache_discount_assumed=False,
                free_credit_assumed=False,
                batch_discount_assumed=False,
            )
            price = self.document(
                target.model,
                "model_account_price_v1",
                quote.model_dump(mode="json"),
                "gridcrew.server.model-account-price-mapping.v1",
                quote.quote_id,
                quote.observed_at,
            )
            pins.append(
                ModelTargetQuotePin(
                    target=target,
                    access_evidence_id=row.id,
                    access_evidence_checksum=row.checksum,
                    price_evidence_id=price.id,
                    price_evidence_checksum=price.checksum,
                )
            )
        prepared = ModelPreparationDocument(
            tenant_id=r.context.scope.tenant_id,
            task_id=r.context.owner_id,
            operation_id=self.call.operation_id,
            request_hash=r.request_hash,
            reservation_id=r.budget_reservation_id,
            amount_cny=Decimal("0.1"),
            quote_pins=tuple(pins),
            messages_checksum="a" * 64,
            counter_profiles=("synthetic.v1", "synthetic.v1"),
            count_checksums=("b" * 64, "c" * 64),
        )
        self.operation = ActivityOperation(
            tenant_id=send.tenant_id,
            operation_id=self.call.operation_id,
            task_id=r.context.owner_id,
            request_hash=r.request_hash,
            operation_type="model_call",
            target_type="employee_release",
            target_id=r.context.release.object_id,
            external_receipt=prepared.model_dump(mode="json"),
            result_digest=payload_checksum(prepared.model_dump(mode="json")),
        )
        self.pins = tuple(pins)

    def document(
        self, model: str, kind: str, body: dict[str, Any], source: str, request_id: str, time: Any
    ) -> Evidence:
        row = Evidence(
            id=uuid4(),
            tenant_id=self.task.tenant_id,
            organization_id=self.task.organization_id,
            workspace_id=self.task.workspace_id,
            source_kind=kind,
            source=source,
            request_id=request_id,
            service_or_model_version=model,
            data_time=time,
            created_at=time,
            checksum=payload_checksum(body),
            verification_status="verified",
            verification_details=body,
            schema_version=1,
            actor_id=self.collector.principal_id,
        )
        self.evidence[row.id] = row
        return row

    async def get(self, model: type[Any], identity: Any) -> Any:
        if model is ActivityOperation:
            return self.operation
        return await super().get(model, identity)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        evidence, events, audit = (
            deepcopy(self.evidence),
            deepcopy(self.usage_events),
            list(self.audit),
        )
        try:
            yield self
        except BaseException:
            self.evidence, self.usage_events, self.audit = evidence, events, audit
            raise

    def add(self, row: Any) -> None:
        if type(row) is self.fail_on:
            raise RuntimeError("synthetic.usage.transaction")
        super().add(row)

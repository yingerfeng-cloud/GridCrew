"""Real sender/preparer, repair, validation and Gateway; infrastructure boundaries are doubles."""

import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.model_invocation import JournaledModelGateway
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import AssetKind
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_invocation import SqlModelInvocationStore
from gridcrew_persistence.model_repairs import SqlModelRepairs
from gridcrew_persistence.model_send_preparation import SqlModelSendPreparer
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_cognitive_invocation import SoftwareBody
from tests.fixtures.m3_model_failover import FailoverFixture


class RepairFixture(FailoverFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.d.m.autonomy_policy = self.d.policy
        self.primary_status = 200
        self.initial_text = '{"not_an_agent_decision":true}'
        self.repaired_text: str | None = None
        self.repair_error: Exception | None = None
        self.repair_status = 200
        self.payloads: list[dict[str, Any]] = []
        self.inventory = ModelTargetInventory(
            ModelGatewaySettings(
                paid_calls_authorized=True,
                egress_mode="synthetic_non_sensitive",
                calls_enabled=True,
                bailian_api_key=SecretStr("software-only-primary"),
                ark_api_key=SecretStr("software-only-fallback"),
                bailian_price_version="bailian-cn-flash-reference-20261012-v1",
                ark_price_version="ark-cn-lite-standard-reference-20261012-v1",
            ),
            self.call.tenant_id,
        )
        actual_targets = tuple(
            ModelTargetDescriptor.model_validate(self.inventory.descriptor_data(t.target_key))
            for t in self.targets
        )
        self.targets = (actual_targets[0], actual_targets[1])
        self.prepared = replace(
            self.prepared,
            target=self.targets[0],
            token_count=self.prepared.token_count.model_copy(update={"target": self.targets[0]}),
        )
        self.grant = replace(self.grant, verified_targets=self.targets)
        self.producer.configure_repairs(
            lambda source: SqlModelRepairs(source, self.inputs, self.authorization, self.collector)
        )
        self.repairs = cast(SqlModelRepairs, self.producer._repairs)
        sessions = cast(async_sessionmaker[AsyncSession], self)
        authority = self.journal._authority
        self.send_preparer = SqlModelSendPreparer(
            sessions,
            authority,
            cast(ArtifactService, self.d.artifacts),
            self,
            cast(
                RuntimePolicyService,
                SimpleNamespace(
                    get_object=AsyncMock(return_value=SimpleNamespace(status="active")),
                    get_version=AsyncMock(side_effect=self.policy_version),
                ),
            ),
            self.inventory,
            self.d.m.composer,
            self,
        )
        self.send_preparer.configure_repairs(self.repairs)
        self.inputs._preparer = self.send_preparer
        self.journal = SqlModelCallJournal(
            sessions, authority, inputs=self.inputs, repairs=self.repairs
        )
        self.store = SqlModelInvocationStore(
            sessions,
            authority,
            self.journal,
            self.proof,
            self.repairs,
            repair_windows=self.execution,
        )
        self.sender = JournaledModelSender(
            self.send_preparer,
            self.journal,
            HttpModelTransport(transport=httpx.MockTransport(self.reply)),
            self.proof,
            self.inputs,
        )
        self.gateway = JournaledModelGateway(self.store, self.sender)
        self.runtime = BoundedCognitiveRuntime(self.gateway, self.producer, repairs=self.gateway)

    async def policy_version(
        self, _subject: object, kind: AssetKind, *_: object
    ) -> RuntimePolicyVersionRecord:
        if kind == AssetKind.AUTONOMY_POLICY:
            assert self.d.m.autonomy_policy is not None
            return self.d.m.autonomy_policy
        return self.d.m.prompt

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        names = (
            "call",
            "reservation",
            "attempts",
            "bindings",
            "evidence",
            "receipts",
            "audit",
            "usage_events",
            "claim",
            "attempt",
        )
        before = deepcopy({name: getattr(self, name) for name in names})
        try:
            yield self
        except BaseException:
            for name, value in before.items():
                setattr(self, name, value)
            raise

    async def reply(self, request: httpx.Request) -> httpx.Response:
        self.posts += 1
        payload = json.loads(request.content)
        self.payloads.append(payload)
        is_repair = len(payload["messages"]) == 3
        model = payload["model"]
        self.sent_targets.append(model)
        if is_repair and self.repair_error is not None:
            raise self.repair_error
        if is_repair and self.repair_status != 200:
            status, body = self.repair_status, b'{"error":{"code":"Throttling.RateQuota"}}'
        elif model == self.targets[0].model and self.primary_status != 200:
            status, body = self.primary_status, self.primary_body
        else:
            wire = json.loads(self.body)
            wire["model"] = model
            wire["choices"][0]["message"]["content"] = (
                (
                    self.repaired_text
                    if self.repaired_text is not None
                    else json.dumps(self.d.decision)
                )
                if is_repair
                else self.initial_text
            )
            status, body = 200, json.dumps(wire).encode()
        return httpx.Response(
            status,
            stream=SoftwareBody(body),
            headers={"content-type": "application/json", "content-length": str(len(body))},
        )

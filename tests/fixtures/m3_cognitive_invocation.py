"""Durable Gateway/HTTP codec with explicit SQL, local token, service and native doubles."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.model_invocation import JournaledModelGateway
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_call_models import ModelCallAttempt, ModelCallStoredReceipt
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_invocation import SqlModelInvocationStore
from gridcrew_persistence.model_targets import SqlModelTargetProof
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_model_sending import software_native_window


class SoftwareBody(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        yield self._body


class CognitiveInvocationFixture(AgentEvidenceFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.call.state, self.call.fence, self.call.attempt_count = "registered", 0, 0
        self.grant = replace(
            self.grant,
            task_model_call_limit=6,
            model_policy_definition=ModelPolicyDefinition(name="software"),
            native_send_window=software_native_window(self.prepared.request),
        )
        self.posts = 0
        self.reply_error: Exception | None = None
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.reply))
        self.sender = JournaledModelSender(
            self,
            self.journal,
            HttpModelTransport(transport=httpx.MockTransport(self.reply)),
            self.proof,
            self.inputs,
        )
        self.store = SqlModelInvocationStore(
            cast(async_sessionmaker[AsyncSession], self),
            self,
            self.journal,
            self.proof,
        )
        self.gateway = JournaledModelGateway(self.store, self.sender)

    def restarted_reader(self) -> tuple[JournaledModelGateway, ModelTargetInventory, AsyncMock]:
        """Rebuild services over the same facts, with real authority and no new credentials.

        SQL, IAM qualification, export and exact token counting remain explicit doubles.
        The new target proof is concrete and its closed configuration cannot send.
        """
        request = self.prepared.request
        inventory = ModelTargetInventory(ModelGatewaySettings(), request.context.scope.tenant_id)
        self.grant = replace(self.grant, model_policy_reference=request.policy)
        authority = SqlModelCallAuthority(
            cast(SqlTaskModelBudgetAdmission, self),
            cast(ArtifactService, self.d.artifacts),
            self.producer._execution,
            SimpleNamespace(verify_export=AsyncMock()),
            SqlModelTargetProof(inventory),
            self.proof,
            (request.output_contract,),
        )
        sessions = cast(async_sessionmaker[AsyncSession], self)
        journal = SqlModelCallJournal(sessions, authority, inputs=self.inputs)
        store = SqlModelInvocationStore(sessions, authority, journal, self.proof)
        forbidden_send = AsyncMock(side_effect=AssertionError("recovery must never send"))
        return (
            JournaledModelGateway(
                store, cast(JournaledModelSender, SimpleNamespace(send=forbidden_send))
            ),
            inventory,
            forbidden_send,
        )

    async def reply(self, request: httpx.Request) -> httpx.Response:
        self.posts += 1
        assert request.method == "POST"
        if self.reply_error is not None:
            raise self.reply_error
        wire = json.loads(self.body)
        wire["model"] = self.prepared.target.model
        wire["choices"][0]["message"]["content"] = json.dumps(self.d.decision)
        body = json.dumps(wire).encode()
        return httpx.Response(
            200,
            stream=SoftwareBody(body),
            headers={
                "content-type": "application/json",
                "content-length": str(len(body)),
            },
        )

    async def scalar(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is ModelCallStoredReceipt:
            params = query.compile().params
            for row in self.receipts:
                if all(
                    getattr(row, key.rsplit("_", 1)[0]) == value for key, value in params.items()
                ):
                    return row
            return None
        if query.column_descriptions[0].get("entity") is None:
            return self.call.attempt_count
        return await super().scalar(query)

    async def scalars(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is ModelCallStoredReceipt:
            return tuple(self.receipts[:3])
        return await super().scalars(query)

    def add(self, row: Any) -> None:
        if isinstance(row, ModelCallAttempt):
            self.attempt = row
            self.claim = ModelAttemptClaim(
                row.tenant_id, row.call_id, row.number, row.fence, row.claim_handle, row.lease_until
            )
            return
        super().add(row)

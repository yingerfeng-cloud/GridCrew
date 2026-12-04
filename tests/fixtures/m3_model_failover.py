"""Concrete journal/authority/HTTP paths; SQL, IAM/native and token assets are doubles."""

import json
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.model_invocation import JournaledModelGateway
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim, PreparedModelExchange
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_call_models import (
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_invocation import SqlModelInvocationStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture, SoftwareBody
from tests.fixtures.m3_model_sending import prepared_exchange


class FailoverFixture(CognitiveInvocationFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        backup, _ = prepared_exchange(primary=False)
        self.targets = (self.prepared.target, backup.target)
        self.grant = replace(
            self.grant,
            allowed_model_targets=tuple(t.target_key for t in self.targets),
            verified_targets=self.targets,
            model_policy_reference=self.prepared.request.policy,
        )
        self.proof._rejection_classifier = is_unaccepted_model_request
        self.attempts: dict[int, ModelCallAttempt] = {}
        self.bindings: dict[int, ModelCallSendBinding] = {}
        self.sent_targets: list[str] = []
        self.extra_attempt_count = 0
        self.deny_target = self.deny_export = self.deny_day = False
        self.primary_status = 429
        self.primary_body = b'{"error":{"code":"Throttling.RateQuota"}}'
        self.backup_status = 200
        self.after_primary: Any = None
        authority = SqlModelCallAuthority(
            cast(SqlTaskModelBudgetAdmission, self),
            cast(ArtifactService, self.d.artifacts),
            self.execution,
            self,
            self,
            self.proof,
            (self.prepared.request.output_contract,),
        )
        sessions = cast(async_sessionmaker[AsyncSession], self)
        self.inputs._authority = authority
        self.journal = SqlModelCallJournal(sessions, authority, inputs=self.inputs)
        self.store = SqlModelInvocationStore(sessions, authority, self.journal, self.proof)
        self.sender = JournaledModelSender(
            self,
            self.journal,
            HttpModelTransport(transport=httpx.MockTransport(self.reply)),
            self.proof,
            self.inputs,
        )
        self.gateway = JournaledModelGateway(self.store, self.sender)

    async def verify_targets(self, *_: object) -> tuple[ModelTargetDescriptor, ...]:
        if self.deny_target:
            raise AuthorizationDenied("software-target-revoked")
        return self.targets

    async def verify_export(self, *_: object) -> None:
        if self.deny_export:
            raise AuthorizationDenied("software-export-revoked")

    async def verify_sending_day(self, *_: object) -> None:
        if self.deny_day:
            raise AuthorizationDenied("software-budget-day-changed")

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedModelExchange:
        assert request == self.prepared.request and claim == self.claim
        target = next(t for t in self.targets if t.target_key == self.attempt.target_key)
        self.prepared = replace(
            self.prepared,
            target=target,
            token_count=self.prepared.token_count.model_copy(update={"target": target}),
        )
        return self.prepared

    async def reply(self, request: httpx.Request) -> httpx.Response:
        self.posts += 1
        assert request.method == "POST"
        if self.reply_error is not None:
            raise self.reply_error
        model = json.loads(request.content)["model"]
        self.sent_targets.append(model)
        primary = model == self.targets[0].model
        if primary and self.primary_status != 200:
            status, body = self.primary_status, self.primary_body
        elif not primary and self.backup_status != 200:
            status, body = self.backup_status, self.primary_body
        else:
            status = 200
            wire = json.loads(self.body)
            wire["model"] = model
            wire["choices"][0]["message"]["content"] = json.dumps(self.d.decision)
            body = json.dumps(wire).encode()
        if primary and self.after_primary is not None:
            self.after_primary()
        return httpx.Response(
            status,
            stream=SoftwareBody(body),
            headers={"content-type": "application/json", "content-length": str(len(body))},
        )

    async def get(self, cls: type[Any], identity: object) -> object:
        if cls in (ModelCallAttempt, ModelCallSendBinding):
            tenant, call, number = cast(tuple[UUID, UUID, int], identity)
            assert (tenant, call) == (self.call.tenant_id, self.call.id)
            return (
                self.attempts.get(number) if cls is ModelCallAttempt else self.bindings.get(number)
            )
        return await super().get(cls, identity)

    async def scalar(self, query: Any) -> object:
        entity = query.column_descriptions[0].get("entity")
        if entity is None:
            return self.call.attempt_count + self.extra_attempt_count
        if entity is ModelCallAttempt:
            requested_target = query.compile().params.get("target_key_1")
            return next(
                (
                    a
                    for a in reversed(tuple(self.attempts.values()))
                    if a.number < self.call.attempt_count
                    and (requested_target is None or a.target_key == requested_target)
                    and a.sent_at is not None
                ),
                None,
            )
        if entity is ModelCallStoredReceipt:
            params = query.compile().params
            return next(
                (
                    row
                    for row in self.receipts
                    if all(
                        getattr(row, key.rsplit("_", 1)[0]) == value
                        for key, value in params.items()
                        if key != "param_1"
                    )
                ),
                None,
            )
        return await super().scalar(query)

    async def scalars(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is ModelCallStoredReceipt:
            params = query.compile().params
            return tuple(
                row
                for row in self.receipts
                if all(
                    getattr(row, key.rsplit("_", 1)[0]) == value
                    for key, value in params.items()
                    if key != "param_1"
                )
            )[:3]
        return await super().scalars(query)

    def add(self, row: Any) -> None:
        if isinstance(row, ModelCallAttempt):
            self.attempts[row.number] = row
        elif isinstance(row, ModelCallSendBinding):
            self.bindings[row.attempt_number] = row
        super().add(row)

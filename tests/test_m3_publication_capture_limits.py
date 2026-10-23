"""Publication capture has an explicit bound; existing model/tool bounds do not grow."""

from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationSnapshot,
    InvalidMutation,
    PolicyGrant,
    ResourceAttributes,
    ResourceScope,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.authorization_capture import (
    authorization_evaluator_checksum,
    capture_authorizations,
    record_authorization,
)
from gridcrew_application.policy import evaluate
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.publication_authorizations import PublicationAuthorizationInputs
from gridcrew_domain import ActorType


def original() -> tuple[AuthorizationSnapshot, AuthorizationRequest, ResourceAttributes]:
    tenant, actor = uuid4(), uuid4()
    actions, conditions = ("execution:read",), {"tenant": "actor"}
    context = ActorContext(
        actor,
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        tenant,
        uuid4(),
        frozenset(),
        frozenset(),
        correlation_id="synthetic-capture",
        trace_id="synthetic-capture",
    )
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        conditions,
        1,
        policy_checksum(effect="allow", actions=actions, conditions=conditions),
        ScopeType.TENANT,
    )
    return (
        AuthorizationSnapshot(context, (grant,)),
        AuthorizationRequest(
            "execution:read", "workflow_execution", uuid4(), ResourceScope(tenant)
        ),
        ResourceAttributes(),
    )


@pytest.mark.parametrize("expanded", [False, True])
def test_exact_capture_bound_preserves_every_check_without_expanding_model_contract(
    expanded: bool,
) -> None:
    snapshot, request, attributes = original()
    decision = evaluate(snapshot, request, attributes)
    assert decision.allowed
    manager = capture_authorizations(max_checks=4096) if expanded else capture_authorizations()
    with manager as capture:
        limit = 4096 if expanded else 2048
        for _ in range(limit):
            record_authorization(snapshot, request, attributes, decision)
        assert len(capture.checks) == limit and len(capture.snapshots) == 1
        with pytest.raises(InvalidMutation):
            record_authorization(snapshot, request, attributes, decision)
    values = {
        "evaluator_checksum": authorization_evaluator_checksum(),
        "snapshots": capture.snapshots,
        "checks": capture.checks,
    }
    assert len(PublicationAuthorizationInputs.model_validate(values).checks) == limit
    if expanded:
        with pytest.raises(ValueError):
            ModelAuthorizationEnvelope.model_validate(values)
    else:
        assert len(ModelAuthorizationEnvelope.model_validate(values).checks) == limit
    with capture_authorizations() as subsequent:
        assert subsequent.max_checks == 2048 and not subsequent.checks


@pytest.mark.parametrize(
    "value", [True, False, 4096.0, "4096", 8192.0, "8192", 0, 2049, 8193, None]
)
def test_only_explicit_integer_capture_limits_are_admitted(value: object) -> None:
    with pytest.raises(InvalidMutation), capture_authorizations(max_checks=cast(Any, value)):
        pytest.fail("invalid capture limit entered")
    with capture_authorizations() as capture:
        assert capture.max_checks == 2048


def test_delivery_capture_preserves_full_checks_without_expanding_other_decoders() -> None:
    snapshot, request, attributes = original()
    decision = evaluate(snapshot, request, attributes)
    with capture_authorizations(max_checks=8192) as capture:
        for _ in range(8192):
            record_authorization(snapshot, request, attributes, decision)
        assert len(capture.checks) == 8192 and len(capture.snapshots) == 1
        with pytest.raises(InvalidMutation):
            record_authorization(snapshot, request, attributes, decision)
    values = {
        "evaluator_checksum": authorization_evaluator_checksum(),
        "snapshots": capture.snapshots,
        "checks": capture.checks,
    }
    for decoder in (ModelAuthorizationEnvelope, PublicationAuthorizationInputs):
        with pytest.raises(ValueError):
            decoder.model_validate(values)
    with capture_authorizations() as subsequent:
        assert subsequent.max_checks == 2048 and not subsequent.checks

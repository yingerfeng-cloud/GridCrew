from uuid import uuid4

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceScope,
    ScopeType,
    evaluate,
    policy_checksum,
)
from gridcrew_application.access_control import BASELINE_ROLE_ACTIONS
from gridcrew_application.policy import M3_AUTHORING_ACTIONS, Action
from gridcrew_domain import ActorType


def test_default_roles_never_automatically_gain_new_m3_actions() -> None:
    for actions in BASELINE_ROLE_ACTIONS.values():
        assert not set(actions).intersection(M3_AUTHORING_ACTIONS)
    assert Action.ROLE_MANAGE.value in BASELINE_ROLE_ACTIONS["tenant_admin"]
    assert Action.TASK_CREATE.value in BASELINE_ROLE_ACTIONS["member"]


def test_historical_baseline_body_stays_valid_but_is_not_m3_admission() -> None:
    actions = (Action.ARTIFACT_READ.value, Action.MODEL_POLICY_MANAGE.value)
    context = ActorContext(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        uuid4(),
        uuid4(),
        correlation_id="unit",
        trace_id="a" * 32,
    )
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        {},
        1,
        policy_checksum(effect="allow", actions=actions, conditions={}),
        ScopeType.TENANT,
        automatic_baseline=True,
    )
    snapshot = AuthorizationSnapshot(context, (grant,))
    for action, expected in ((Action.ARTIFACT_READ, True), (Action.MODEL_POLICY_MANAGE, False)):
        request = AuthorizationRequest(
            action.value, "test", uuid4(), ResourceScope(context.tenant_id)
        )
        assert evaluate(snapshot, request).allowed is expected
    explicit = PolicyGrant(uuid4(), 1, "allow", actions, {}, 1, grant.checksum, ScopeType.TENANT)
    assert evaluate(
        AuthorizationSnapshot(context, (explicit,)),
        AuthorizationRequest(
            Action.MODEL_POLICY_MANAGE.value, "test", uuid4(), ResourceScope(context.tenant_id)
        ),
    ).allowed

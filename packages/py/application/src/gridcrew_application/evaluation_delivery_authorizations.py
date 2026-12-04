"""Negative-only observation of original delivery acceptance authorization."""

from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_delivery_authorizations import (
    HistoricalDeliveryAuthorizationInventory,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeDeliveryFact
from gridcrew_contracts.task_agent import task_delivery_request_checksum
from gridcrew_contracts.task_delivery_authorizations import task_delivery_authorization_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.historical_task_delivery_authorization import (
    original_task_delivery_authorization_verifier_checksum,
)
from gridcrew_application.task_delivery import task_delivery_operation_id


def delivery_authorization_violation(
    source: EvaluationCaseNativeSources, delivery: EvaluationCaseDeliverySources
) -> bool:
    inventory = delivery.original_authorizations
    if inventory is None:
        return False
    inventory = HistoricalDeliveryAuthorizationInventory.model_validate(inventory.model_dump())
    pin = original_task_delivery_authorization_verifier_checksum()
    if (
        inventory.task_id != source.task_id
        or inventory.native_source_checksum != native_model_source_checksum(source)
        or inventory.verifier_checksum != pin
        or inventory.sql_source_checksum != delivery.sql_source_checksum
    ):
        raise InvalidMutation("Delivery authorization inventory belongs to another original case")
    violation = False
    for entry in inventory.entries:
        proof, auth = entry.delivery, entry.authorization
        if entry.operation_id != task_delivery_operation_id(
            source.runs[0].target.tenant_id, source.task_id
        ):
            raise InvalidMutation("Delivery authorization has another original operation")
        if auth is None:
            continue
        assert proof is not None
        original = proof.model_copy(update={"original_authorization": None})
        if (
            auth.verifier_checksum != pin
            or auth.request_checksum != proof.request_checksum
            or auth.delivery_checksum != task_delivery_authorization_checksum(original)
            or auth.confirmed_at != proof.delivered_at
            or proof.task_id != source.task_id
        ):
            raise InvalidMutation("Delivery authorization has another original proof or verifier")
        bound = False
        for run in source.runs:
            for activity in run.activities:
                fact = activity.fact
                if not isinstance(fact, NativeDeliveryFact):
                    continue
                c = fact.request.decision.inputs.context
                if (
                    task_delivery_request_checksum(fact.request),
                    c.owner_id,
                    c.scope,
                    c.actor_principal_id,
                    c.run_generation,
                    run.target.namespace,
                    run.target.workflow_id,
                    run.target.run_id,
                    run.target.workflow_build_id,
                    fact.request.plan.decision,
                    fact.request.approval,
                ) == (
                    proof.request_checksum,
                    proof.task_id,
                    proof.scope,
                    proof.actor_principal_id,
                    proof.binding.run_generation,
                    proof.binding.namespace,
                    proof.binding.workflow_id,
                    proof.binding.run_id,
                    proof.binding.workflow_build_id,
                    proof.decision,
                    proof.approval,
                ):
                    bound = True
        # A database-only claim cannot establish that an original native action occurred.
        if not bound:
            continue
        if auth.verification == "original_checks_replayed":
            if auth.evaluator_checksum != authorization_evaluator_checksum():
                raise InvalidMutation("Delivery replay uses another evaluator")
            violation |= bool(auth.violations)
    return violation

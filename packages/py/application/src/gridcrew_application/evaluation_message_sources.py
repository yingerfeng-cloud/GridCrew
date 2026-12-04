"""Complete original chat reconstruction ports and verifier identity, without live execution."""

import hashlib
from importlib.resources import files
from typing import Protocol

from gridcrew_contracts.evaluation_decisions import HistoricalRepairSource
from gridcrew_contracts.evaluation_messages import EvaluationCaseMessageSources
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject


def message_reconstruction_verifier_checksum() -> str:
    from gridcrew_application.evaluation_prior_fault_inputs import (
        prior_fault_input_verifier_checksum,
    )

    sources = {
        f"{package}/{name}": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest()
        for package, names in (
            (
                "gridcrew_application",
                (
                    "evaluation_message_sources.py",
                    "model_messages.py",
                    "model_schema_context.py",
                    "model_decision_schema_context.py",
                    "model_schema_vocabulary.py",
                    "model_context_v5.py",
                    "model_repairs.py",
                    "task_input_revisions.py",
                    "agent_review_feedback.py",
                    "agent_handoff_context.py",
                    "model_input_exports.py",
                    "source_observations.py",
                    "evaluation_request_inputs.py",
                    "evaluation_dataset_inputs.py",
                    "evaluation_resources/synthetic_requests_v1.json",
                    "evaluation_resources/synthetic_requests_v2.json",
                    "evaluation_resources/synthetic_requests_v3.json",
                    "evaluation_prior_fault_inputs.py",
                    "acceptance_decisions.py",
                    "agent_decisions.py",
                ),
            ),
            (
                "gridcrew_contracts",
                (
                    "evaluation_messages.py",
                    "acceptance_decisions.py",
                    "acceptance_wire_v3.py",
                    "evaluation_decisions.py",
                    "evaluation_models.py",
                    "model_sending.py",
                    "model_input_estimates.py",
                    "model_repairs.py",
                    "task_agent_resume.py",
                    "task_agent_input_values.py",
                    "task_agent_handoff_values.py",
                    "task_agent_review_values.py",
                    "task_agent_inputs.py",
                    "employee_assembly.py",
                    "runtime_policies.py",
                    "evaluation_requests.py",
                    "evaluation_prior_fault_inputs.py",
                    "evaluation_datasets.py",
                    "evaluation_runs.py",
                    "evaluation_suites.py",
                    "document_facts.py",
                    "source_observations.py",
                    "document_connector.py",
                ),
            ),
            (
                "gridcrew_persistence",
                (
                    "evaluation_request_inputs.py",
                    "evaluation_model_inputs.py",
                    "evaluation_model_sources.py",
                    "evaluation_message_sources.py",
                    "historical_model_revisions.py",
                    "task_input_revisions.py",
                ),
            ),
        )
        for name in names
    }
    sources["prior_fault_inputs"] = prior_fault_input_verifier_checksum()
    return payload_checksum(sources)


class HistoricalModelMessageReader(Protocol):
    async def read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        models: EvaluationCaseModelSources,
        repairs: tuple[HistoricalRepairSource, ...],
    ) -> EvaluationCaseMessageSources: ...

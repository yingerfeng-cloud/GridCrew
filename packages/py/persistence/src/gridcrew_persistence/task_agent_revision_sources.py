"""Current human input facts remain required after a model envelope was captured."""

from gridcrew_application import AuthorizationService, AuthorizationSubject
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
from gridcrew_contracts.gateways import ModelCallInputs
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource


async def verify_current_revision_sources(
    session: AsyncSession,
    producer: SqlAgentDecisionEvidence,
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    inputs: ModelCallInputs,
) -> None:
    if inputs.context.input_revision == 1:
        return
    checker = producer._checker
    reader = SqlTaskInputRevisionReader(
        authorization,
        CheckedTaskAgentInputValues(
            checker._registry,
            checker._artifacts,
            tuple(checker._contracts.values()),
            checker._deployment,
            source=SqlTaskInputValueSource(producer._sessions),
        ),
        None,
    )
    await reader.read_for_preparation(session, subject, inputs)

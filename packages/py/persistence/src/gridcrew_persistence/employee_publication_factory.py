"""SQL-backed composition shared by publication transport and the native Activity host."""

from gridcrew_application import AuthorizationService, PlatformService
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.employee_publications import (
    EmployeePublicationAuthority,
    EmployeePublicationService,
)
from gridcrew_application.evaluation_comparisons import CurrentEvaluationComparisonReader
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_application.evaluation_results import EvaluationResultService
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.publication_funding import PublicationFundingService
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.evaluation_datasets import SqlEvaluationDatasetStore
from gridcrew_persistence.evaluation_queries import SqlEvaluationReadCatalog
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.evaluation_suites import SqlEvaluationSuiteStore
from gridcrew_persistence.knowledge import SqlKnowledgeStore
from gridcrew_persistence.platform import SqlPlatformStore
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore


class SqlPublicationComposition:
    def __init__(
        self,
        engine: AsyncEngine,
        authorization: AuthorizationService,
        catalog: DeploymentCatalog,
        targets: ConnectorTargetCatalog,
    ) -> None:
        self.engine, self.authorization = engine, authorization
        self.registry = RegistryService(
            authorization, SqlRegistryStore.from_engine(engine), catalog
        )
        self.policies = RuntimePolicyService(
            authorization, SqlRuntimePolicyStore.from_engine(engine)
        )
        self.environments = ConnectorEnvironmentService(
            authorization, SqlConnectorEnvironmentStore.from_engine(engine), self.registry, targets
        )
        self.assembly = AssemblyDraftService(
            authorization,
            SqlAssemblyDraftStore.from_engine(engine),
            self.registry,
            self.policies,
            catalog,
            KnowledgeService(authorization, SqlKnowledgeStore.from_engine(engine)),
            self.environments,
        )
        self.funding = PublicationFundingService(
            authorization, self.assembly, SqlPublicationFundingReader.from_engine(engine)
        )
        self.authority = EmployeePublicationAuthority(self.assembly, self.funding)
        self.store = SqlEmployeePublications.from_engine(
            engine, authorization, pinned_evaluation_rules
        )

    def service(self, results: EvaluationResultService) -> EmployeePublicationService:
        platform = PlatformService(self.authorization, SqlPlatformStore.from_engine(self.engine))
        proofs = SqlEvaluationSourceProofStore.from_engine(self.engine)
        datasets = EvaluationDatasetService(
            self.authorization,
            platform,
            EvaluationSourceReader(proofs, results._artifacts, self.environments),
            SqlEvaluationDatasetStore.from_engine(self.engine),
        )
        suites = EvaluationSuiteService(
            self.authorization,
            platform,
            datasets,
            self.policies,
            self.environments,
            proofs,
            SqlEvaluationSuiteStore.from_engine(self.engine),
            current_rules=pinned_evaluation_rules,
        )
        queries = EvaluationQueryService(
            results._access.queries,
            self.assembly,
            results,
            SqlEvaluationReadCatalog.from_engine(self.engine),
            None,
        )
        return EmployeePublicationService(
            self.assembly,
            self.funding,
            CurrentEvaluationComparisonReader(queries, suites, datasets),
            self.store,
            pinned_evaluation_rules,
        )

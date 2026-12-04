"""One SQL publication composition; the optional reference variant remains unregistered."""

from functools import partial

from gridcrew_application import AuthorizationService, InvalidMutation, PlatformService
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.employee_publications import (
    EmployeePublicationAuthority,
    EmployeePublicationService,
)
from gridcrew_application.evaluation_comparison_inputs import ComparisonPriorInputsReader
from gridcrew_application.evaluation_comparisons import CurrentEvaluationComparisonReader
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_observers import EvaluationRuleReader, pinned_evaluation_rules
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_application.evaluation_results import EvaluationResultService
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.publication_funding import PublicationFundingService
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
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
from gridcrew_persistence.prior_fault_readers import prior_fault_reader_from_engine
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
        self._configure(engine, authorization, catalog, targets, usage_based=False)

    def _configure(
        self,
        engine: AsyncEngine,
        authorization: AuthorizationService,
        catalog: DeploymentCatalog,
        targets: ConnectorTargetCatalog,
        *,
        usage_based: bool,
    ) -> None:
        self.engine, self.authorization = engine, authorization
        self._usage_based = usage_based is True
        self.rules: EvaluationRuleReader = (
            partial(pinned_evaluation_rules, usage_based=True)
            if self._usage_based
            else pinned_evaluation_rules
        )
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
            authorization,
            self.assembly,
            SqlPublicationFundingReader.from_engine(engine, test_costs_enabled=self._usage_based),
            test_costs_enabled=self._usage_based,
        )
        self.authority = EmployeePublicationAuthority(self.assembly, self.funding)
        self.store = SqlEmployeePublications.from_engine(
            engine, authorization, self.rules, allow_usage_based=self._usage_based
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
            current_rules=self.rules,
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
            CurrentEvaluationComparisonReader(
                queries,
                suites,
                datasets,
                input_proofs=ComparisonPriorInputsReader(
                    results._artifacts,
                    prior_fault_reader_from_engine(
                        self.engine,
                        GatewayPriorFaultSource(
                            RegistryDiagnosticAuthority(
                                self.authorization, self.registry, self.environments
                            ),
                            self.authorization,
                            self.environments,
                        ),
                        self.authorization,
                        results._artifacts,
                        platform,
                        self.environments,
                    ),
                ),
            ),
            self.store,
            self.rules,
            allow_usage_based=self._usage_based,
        )


class PreparedReferencePublicationComposition(SqlPublicationComposition):
    """Same publication authority, transactions and pool; unavailable unless explicitly selected."""

    def __init__(
        self,
        engine: AsyncEngine,
        authorization: AuthorizationService,
        catalog: DeploymentCatalog,
        targets: ConnectorTargetCatalog,
        *,
        enabled: bool = False,
    ) -> None:
        if enabled is not True:
            raise InvalidMutation("Prepared reference publication is disabled")
        self._configure(engine, authorization, catalog, targets, usage_based=True)

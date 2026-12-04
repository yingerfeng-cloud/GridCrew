"""Current enabled-worker account proofs and shared funds before new assignments.

The authorized N02 opening records its price basis within the Run creation transaction.
The ordinary Gateway still reserves and reauthorizes every actual request.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from uuid import UUID

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.evaluation_runs import EvaluationRunSource, EvaluationRunUnavailable
from gridcrew_application.publication_funding import assess_funding
from gridcrew_config.model_gateway import (
    ARK_BEIJING_URL,
    ARK_CREDENTIAL_REF,
    BAILIAN_BEIJING_URL,
    BAILIAN_CREDENTIAL_REF,
)
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.model_first_business import FirstBusinessApproval, FirstBusinessBasis
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument
from gridcrew_contracts.model_targets import (
    ModelAccountAccessDocument,
    ModelAccountPriceDocument,
    ModelTargetDescriptor,
)
from gridcrew_contracts.runtime_policies import APPROVED_MODEL_TARGET_PAIRS
from gridcrew_domain.model_prices import quote_reservation
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget_accounts import CALENDAR, policy_caps
from gridcrew_persistence.model_first_business import register_basis, validate_approval
from gridcrew_persistence.model_reference_quotes import PublicPriceCatalog
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader


async def require_evaluation_model_funds(
    session: AsyncSession,
    source: EvaluationRunSource,
    bindings: frozenset[UUID],
    *,
    usage_based: bool = False,
    reference_prices: PublicPriceCatalog | None = None,
    first_business: FirstBusinessApproval | None = None,
) -> None:
    """Every currently eligible cognition process must have both exact scoped proofs."""
    try:
        await _require(
            session,
            source,
            bindings,
            usage_based=usage_based,
            reference_prices=reference_prices,
            first_business=first_business,
        )
    except SQLAlchemyError:
        raise EvaluationRunUnavailable(
            "The database could not verify or persist the model admission evidence"
        ) from None
    except (InvalidMutation, ResourceNotFound, ValueError):
        raise EvaluationRunUnavailable(
            "Current model account, price or shared funding proof is unavailable"
        ) from None


async def _require(
    session: AsyncSession,
    source: EvaluationRunSource,
    bindings: frozenset[UUID],
    *,
    usage_based: bool = False,
    reference_prices: PublicPriceCatalog | None = None,
    first_business: FirstBusinessApproval | None = None,
) -> None:
    if not bindings or len(bindings) > 32 or any(b.version != 4 for b in bindings):
        raise InvalidMutation("Evaluation needs bounded current cognition inventory bindings")
    suite = source.suite.snapshot
    scope = AssetScopeContract(
        tenant_id=suite.tenant_id,
        organization_id=suite.organization_id,
        workspace_id=suite.workspace_id,
    )
    policy = suite.model_settings
    if type(usage_based) is not bool or (
        policy.uses_observed_usage != usage_based
        or suite.rules.uses_observed_usage != usage_based
        or (usage_based and reference_prices is None)
    ):
        raise InvalidMutation("Evaluation model, scoring and deployment profiles differ")
    if (policy.primary_target, policy.fallback_target) not in APPROVED_MODEL_TARGET_PAIRS:
        raise InvalidMutation("Evaluation model pair differs from the approved targets")
    deadline = datetime.now(UTC) + timedelta(seconds=suite.rules.automatic_case_hard_cap_seconds)
    if first_business is not None:
        if not usage_based or len(bindings) != 1:
            raise InvalidMutation("First business Run requires one current cognition inventory")
        validate_approval(first_business, source, scope)
    quotes = []
    for binding in sorted(bindings, key=str):
        for target_key, price_version in (
            (policy.primary_target, policy.primary_price_version),
            (policy.fallback_target, policy.fallback_price_version),
        ):
            target = ModelTargetDescriptor.model_validate(
                {
                    **_target_configuration(target_key),
                    "target_key": target_key,
                    "price_version": price_version,
                    "credential_binding_id": binding,
                }
            )
            access_doc: FirstBusinessBasis | ModelAccountAccessDocument
            try:
                access, access_doc = await SqlModelTargetProof.account_document(
                    session,
                    scope,
                    target,
                    "model_account_access_v1",
                    ModelAccountAccessDocument,
                    deadline=deadline,
                )
            except ResourceNotFound:
                if first_business is None:
                    raise
                access, access_doc = await register_basis(
                    session, source, first_business, target, deadline
                )
            price: ModelAccountPriceDocument | ModelReferencePriceDocument
            if usage_based:
                assert reference_prices is not None
                price = reference_prices.quote(
                    target, access.checksum, access_doc.observed_at, access_doc.expires_at
                )
            else:
                _, price = await SqlModelTargetProof.account_document(
                    session,
                    scope,
                    target,
                    "model_account_price_v1",
                    ModelAccountPriceDocument,
                    deadline=deadline,
                )
            if (
                price.access_evidence_checksum != access.checksum
                or price.target != target
                or price.input_tokens_upper_inclusive < policy.max_input_tokens
            ):
                raise InvalidMutation("Evaluation quote differs from the current access proof")
            quotes.append(
                quote_reservation(
                    input_tokens=policy.max_input_tokens,
                    output_tokens=policy.max_output_tokens,
                    attempts=policy.max_model_calls,
                    input_rate=price.input_cny_per_million,
                    output_rate=price.output_cny_per_million,
                )
            )
    task = max(quotes)
    caps = policy_caps(policy)
    with localcontext() as precision:
        precision.prec = 64
        round_amount, run_amount = task * 60, task * 180
    if task > caps["task"] or round_amount > caps["round"]:
        raise InvalidMutation("Confirmed model quotes cannot fit the frozen Task/round limits")
    facts = (
        await SqlPublicationFundingReader.read_in_session(
            session, suite.tenant_id, test_costs_enabled=True
        )
        if usage_based
        else await SqlPublicationFundingReader.read_in_session(session, suite.tenant_id)
    )
    status, reasons = assess_funding(facts, test_costs_enabled=usage_based)
    if (
        facts is None
        or status == "failed"
        or set(reasons)
        - {"funding_unused", "funding_accounts_missing", "funding_reservations_unresolved"}
    ):
        raise InvalidMutation("Current shared funding graph is unavailable")
    if facts.tenant_id != suite.tenant_id:
        raise InvalidMutation("Shared funding graph belongs to a different tenant")
    # A newly enrolled, unused root legitimately has no allocated total/day accounts.
    # Never interpret missing accounts as unused when any original reservation exists.
    if facts.reservation_count and "funding_accounts_missing" in reasons:
        raise InvalidMutation("Used shared funding root is missing its actual accounts")
    day = f"daily:{facts.observed_at.astimezone(CALENDAR).date().isoformat()}"
    for kind, bucket in (("total", "total"), ("daily", day)):
        account = next((a for a in facts.accounts if (a.kind, a.bucket) == (kind, bucket)), None)
        limit = min(caps[kind], account.limit) if account is not None else caps[kind]
        used = account.recomputed_held + account.recomputed_settled if account else Decimal(0)
        with localcontext() as precision:
            precision.prec = 64
            # ADR-014 admits complete Tasks against remaining total/day funds.
            # A forecast is not a whole-Run guarantee or an actual reservation.
            # Every physical request still needs the original atomic ledger check;
            # unresolved holds are already included in ``used`` above.
            required = task if usage_based else run_amount
            if required > limit - used:
                raise InvalidMutation("Shared funds cannot cover the required evaluation forecast")


def _target_configuration(target_key: str) -> dict[str, str]:
    """Provider identity follows the fixed target, independently of policy order."""
    if target_key in {"openai.global.luna6.v1", "openai.global.sol61.v1"}:
        return {
            "provider_profile": "openai_global_chat_v1",
            "model": "gpt-6-luna" if target_key == "openai.global.luna6.v1" else "gpt-6.1-sol",
            "base_url": "https://api.openai.com/v1",
            "credential_ref": "env:OPENAI_API_KEY",
            "region": "global",
            "thinking": "none" if target_key == "openai.global.luna6.v1" else "low",
        }
    if target_key in {"openai.global.terra61.v1", "openai.global.terra61.none.v1"}:
        return {
            "provider_profile": "openai_global_chat_v1",
            "model": "gpt-6.1-terra",
            "base_url": "https://api.openai.com/v1",
            "credential_ref": "env:OPENAI_API_KEY",
            "region": "global",
            "thinking": "none" if target_key == "openai.global.terra61.none.v1" else "low",
        }
    if target_key == "ark.cn.lite.260915":
        return {
            "provider_profile": "ark_cn_chat_v3",
            "model": "doubao-seed-2-1-lite-260915",
            "base_url": ARK_BEIJING_URL,
            "credential_ref": ARK_CREDENTIAL_REF,
        }
    models = {
        "bailian.cn.flash.20260715": "qwen3.7-flash-2026-07-15",
        "bailian.cn.qwen38flash.v1": "qwen3.8-flash",
    }
    if target_key not in models:
        raise InvalidMutation("Evaluation model target is outside the fixed catalog")
    return {
        "provider_profile": "bailian_cn_chat_v1",
        "model": models[target_key],
        "base_url": BAILIAN_BEIJING_URL,
        "credential_ref": BAILIAN_CREDENTIAL_REF,
    }

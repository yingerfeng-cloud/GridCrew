from dataclasses import replace
from uuid import UUID

import pytest
from gridcrew_domain.assembly import AssetScope
from gridcrew_domain.release_use import (
    ReleasePurpose,
    ReleaseQualificationFacts,
    ReleaseUseDenied,
    require_release_use,
)

SCOPE = AssetScope(UUID(int=1), UUID(int=2), UUID(int=3))


def facts(source: str = "assembly") -> ReleaseQualificationFacts:
    return ReleaseQualificationFacts(
        AssetScope(SCOPE.tenant_id, SCOPE.organization_id),
        UUID(int=4),
        UUID(int=5),
        "a" * 64,
        source,
        "executable",
        False,
        UUID(int=6),
        UUID(int=7),
        SCOPE.workspace_id,
        None,
    )


def resolve(value: ReleaseQualificationFacts, intended: ReleasePurpose, **changes: object) -> None:
    args = dict(
        purpose=intended,
        scope=SCOPE,
        employee_id=UUID(int=5),
        actor_principal_id=UUID(int=7),
        environment="test",
        evaluation_context_id=UUID(int=6) if intended is ReleasePurpose.EVALUATION else None,
    )
    args.update(changes)
    require_release_use(value, **args)  # type: ignore[arg-type]


@pytest.mark.parametrize("purpose", [ReleasePurpose.EVALUATION, ReleasePurpose.FORMAL])
def test_import_never_becomes_evaluation_or_formal(purpose: ReleasePurpose) -> None:
    with pytest.raises(ReleaseUseDenied):
        resolve(
            replace(
                facts("acceptance_import"),
                published=True,
                activated_workspace_id=SCOPE.workspace_id,
            ),
            purpose,
        )


def test_explicit_controlled_acceptance_and_real_evaluation() -> None:
    resolve(facts("acceptance_import"), ReleasePurpose.ACCEPTANCE)
    resolve(facts(), ReleasePurpose.EVALUATION)
    with pytest.raises(ReleaseUseDenied):
        resolve(facts("acceptance_import"), ReleasePurpose.ACCEPTANCE, environment="production")


@pytest.mark.parametrize(
    "changes",
    [
        {"evaluation_context_id": None},
        {"evaluation_context_id": UUID(int=8)},
        {"actor_principal_id": UUID(int=8)},
        {"scope": AssetScope(UUID(int=1), UUID(int=2), UUID(int=8))},
        {"scope": AssetScope(UUID(int=1), UUID(int=8), UUID(int=3))},
        {"employee_id": UUID(int=8)},
        {"purpose": "evaluation"},
    ],
)
def test_candidate_requires_exact_isolated_context(changes: dict[str, object]) -> None:
    with pytest.raises(ReleaseUseDenied):
        resolve(facts(), ReleasePurpose.EVALUATION, **changes)


def test_formal_requires_both_publication_and_exact_activation() -> None:
    for value in (
        facts(),
        replace(facts(), published=True),
        replace(facts(), activated_workspace_id=SCOPE.workspace_id),
    ):
        with pytest.raises(ReleaseUseDenied):
            resolve(value, ReleasePurpose.FORMAL)
    published = replace(facts(), published=True, activated_workspace_id=SCOPE.workspace_id)
    resolve(published, ReleasePurpose.FORMAL)
    with pytest.raises(ReleaseUseDenied):
        resolve(replace(published, status="revoked"), ReleasePurpose.FORMAL)
    with pytest.raises(ReleaseUseDenied):
        resolve(published, ReleasePurpose.FORMAL, evaluation_context_id=UUID(int=6))


def test_pinned_workspace_cannot_be_widened_and_false_ids_are_invalid() -> None:
    with pytest.raises(ReleaseUseDenied):
        resolve(
            replace(facts(), scope=AssetScope(UUID(int=1), UUID(int=2), UUID(int=8))),
            ReleasePurpose.EVALUATION,
        )
    with pytest.raises(ValueError):
        replace(facts(), published=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        replace(facts(), evaluation_context_id=UUID(int=0))

"""Local pure-function contract check; no services or external side effects."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

ROOT = Path('/Users/joiefu/.codex/worktrees/m2-s8-closeout/GridCrew')
for package in ('domain', 'contracts', 'application'):
    sys.path.insert(0, str(ROOT / 'packages' / 'py' / package / 'src'))

from gridcrew_application.authorization import (
    ActorContext, AuthenticationMethod, AuthorizationRequest, ResourceScope, ScopeType,
)
from gridcrew_application.policy import (
    Action, AuthorizationSnapshot, PolicyGrant, evaluate, policy_checksum,
)
from gridcrew_domain import ActorType


def uid(value: int) -> UUID:
    return UUID(int=value)


actor = ActorContext(
    principal_id=uid(1), actor_type=ActorType.HUMAN,
    authentication_method=AuthenticationMethod.BROWSER_SESSION,
    tenant_id=uid(2), membership_id=uid(3),
    organization_scope=frozenset({uid(4)}), workspace_scope=frozenset({uid(5)}),
    correlation_id='s8-local-contract', trace_id='1' * 32,
)
actions = (Action.SCHEDULE_MANAGE.value,)
cases = []
for grant_scope in (ScopeType.WORKSPACE, ScopeType.ORGANIZATION):
    grant = PolicyGrant(
        policy_id=uid(6), version=1, effect='allow', actions=actions,
        conditions={'tenant': 'actor'}, schema_version=1,
        checksum=policy_checksum(effect='allow', actions=actions, conditions={'tenant': 'actor'}),
        scope_type=grant_scope, organization_scope=frozenset({uid(4)}),
        workspace_scope=frozenset({uid(5)}),
    )
    for target_name, tenant, organization, workspace, expected in (
        ('own_workspace', uid(2), uid(4), uid(5), True),
        ('other_workspace', uid(2), uid(7), uid(8), False),
        ('other_tenant', uid(9), uid(4), uid(5), False),
    ):
        for operation, resource_id in (('create', None), ('existing', uid(10))):
            request = AuthorizationRequest(
                action=Action.SCHEDULE_MANAGE.value, resource_type='schedule',
                resource_id=resource_id,
                scope=ResourceScope(tenant, organization_id=organization, workspace_id=workspace),
            )
            result = evaluate(AuthorizationSnapshot(actor, (grant,)), request)
            cases.append({
                'grant_scope': grant_scope.value, 'target': target_name,
                'operation': operation, 'expected_allowed': expected,
                'actual_allowed': result.allowed, 'reason_code': result.reason_code,
                'passed': result.allowed == expected,
            })

source_paths = (
    'packages/py/application/src/gridcrew_application/policy.py',
    'packages/py/application/src/gridcrew_application/schedules.py',
)
receipt = {
    'schema_version': 1,
    'kind': 'pure_local_contract_check_not_live_acceptance',
    'checked_at': datetime.now(UTC).isoformat(),
    'candidate_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
    'candidate_tree': subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], cwd=ROOT, text=True).strip(),
    'python': sys.version,
    'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    'source_sha256': {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in source_paths},
    'services_started': False,
    'live_http_or_database_verification': False,
    'cases': cases,
    'passed': sum(c['passed'] for c in cases),
    'failed': sum(not c['passed'] for c in cases),
}
output = json.dumps(receipt, ensure_ascii=False, indent=2) + '\n'
Path(__file__).with_name('scope-contract-result.json').write_text(output)
print(output)
sys.exit(1 if receipt['failed'] else 0)

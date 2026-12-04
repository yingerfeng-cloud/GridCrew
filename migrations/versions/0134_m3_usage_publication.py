"""Apply the enrolled evaluation's funding basis at the publication commit."""

from importlib import import_module

revision = "0134_m3_usage_publication"
down_revision = "0133_m3_evidence_lookup"
branch_labels = None
depends_on = None

ORIGINAL = import_module("migrations.versions.0047_m3_employee_publication")
GUARD = import_module("migrations.versions.0062_m3_estimated_decision_graph")
FUNCTION = "gridcrew_publication_gate_source"

BASIS = """
        SELECT snapshot INTO enrolled FROM evaluation_runs
            WHERE tenant_id=NEW.tenant_id AND id=r.run_id AND checksum=r.run_checksum;
        IF NOT FOUND THEN RAISE EXCEPTION 'publication requires its enrolled run'; END IF;
        usage_based := enrolled#>>'{rules,profile}' IS NOT DISTINCT FROM
            'gridcrew.m3.evaluation.rules.v2';
        IF usage_based THEN
            IF r.summary->>'profile' IS DISTINCT FROM 'gridcrew.evaluation.run-judgment.v2'
               OR source->>'evaluation_basis' IS DISTINCT FROM 'observed_usage_reference_v2'
               OR source#>>'{funding,verification_basis}' IS DISTINCT FROM 'bounded_test_ledger'
            THEN RAISE EXCEPTION 'publication basis differs from the enrolled rules'; END IF;
        ELSIF COALESCE(enrolled#>>'{rules,profile}','gridcrew.m3.evaluation.rules.v1')
                    <> 'gridcrew.m3.evaluation.rules.v1'
           OR COALESCE(r.summary->>'profile','gridcrew.evaluation.run-judgment.v1')
                    <> 'gridcrew.evaluation.run-judgment.v1'
           OR source->>'evaluation_basis' IS NOT NULL
           OR source#>>'{funding,verification_basis}' IS NOT NULL THEN
            RAISE EXCEPTION 'publication basis differs from the enrolled rules';
        END IF;
"""

# Each of the fixed 20 cases for a position is bounded by one yuan. Round totals
# must reconcile to the individual observations even when supplier bills are absent.
USAGE_ROUNDS = """
        IF usage_based AND EXISTS (
            WITH totals AS (
                SELECT c.round_number, count(*) AS members,
                    count(*) FILTER (WHERE c.body->>'normal_routing_case'='true') AS normals,
                    count(*) FILTER (WHERE c.body->>'normal_routing_case'='true'
                        AND c.body->>'routing_correct'='true') AS correct,
                    sum((c.body->>'test_budget_exposure_ceiling_cny')::numeric) AS exposure,
                    bool_and(COALESCE(
                        c.body->>'profile'='gridcrew.evaluation.case-judgment.v2'
                        AND c.body->>'position_key'=enrolled->>'position_key'
                        AND jsonb_array_length(c.body->'assertions')=16
                        AND (c.body#>>'{decisions,unresolved}')::int=0
                        AND (c.body->>'model_send_count')::int BETWEEN
                            CASE WHEN c.body->>'normal_routing_case'='true' THEN 1 ELSE 0 END AND 6
                        AND (c.body->>'registered_tool_operations')::int BETWEEN 0 AND 4
                        AND (c.body->>'retained_unknown_cost_calls')::int >= 0
                        AND (c.body->>'test_budget_exposure_ceiling_cny')::numeric BETWEEN 0 AND 1,
                        false)) AS valid
                FROM evaluation_case_results c
                WHERE c.tenant_id=NEW.tenant_id AND c.result_id=r.id GROUP BY c.round_number
            )
            SELECT 1 FROM evaluation_round_results q LEFT JOIN totals u USING (round_number)
            WHERE q.tenant_id=NEW.tenant_id AND q.result_id=r.id AND NOT COALESCE(
                u.valid AND u.members=60 AND u.normals=10 AND u.correct>=9
                AND (q.body->>'normal_correct')::int=u.correct
                AND (q.body->>'normal_unknown')::int=0
                AND q.body->>'test_round_budget'='passed'
                AND q.body->>'test_position_budget'='passed'
                AND q.body->>'actual_round_budget' IN ('passed','unknown')
                AND q.body->>'actual_position_budget' IN ('passed','unknown')
                AND (q.body#>>'{cost,known_actual_cases}')::int BETWEEN 0 AND 60
                AND (q.body#>>'{cost,unknown_actual_cases}')::int =
                    60-(q.body#>>'{cost,known_actual_cases}')::int
                AND (q.body->>'test_budget_exposure_ceiling_cny')::numeric=u.exposure
                AND u.exposure<=30, false)
        ) THEN RAISE EXCEPTION 'publication requires complete bounded usage rounds'; END IF;
"""

RETAINED = """OR (usage_based AND source#>>'{funding,retained_reservations}' IS DISTINCT FROM
               CASE WHEN EXISTS (SELECT 1 FROM model_budget_reservations h
                   WHERE h.tenant_id=NEW.tenant_id AND h.state IN ('pending','held'))
               THEN 'present' ELSE 'absent' END)
           OR (usage_based AND EXISTS (
               SELECT 1 FROM model_budget_settlements s WHERE s.tenant_id=NEW.tenant_id
               GROUP BY s.reservation_id HAVING
                   sum(s.amount) FILTER (WHERE s.kind IN ('primary','additional')) >
                   sum(s.amount) FILTER (WHERE s.kind='test_calculation')))
           OR EXISTS (SELECT 1 FROM model_budget_reservations WHERE tenant_id=NEW.tenant_id AND
               state NOT IN ('settled','released')
               AND NOT (usage_based AND state IN ('pending','held')))"""

HELD = """a.held_amount <> CASE WHEN usage_based THEN COALESCE((
                    SELECT sum(h.amount) FROM model_budget_reservation_accounts l
                    JOIN model_budget_reservations h
                      ON h.tenant_id=l.tenant_id AND h.id=l.reservation_id
                    WHERE l.tenant_id=a.tenant_id AND l.account_id=a.id
                      AND h.state IN ('held','pending')),0) ELSE 0 END
               OR a.held_amount+a.settled_amount>a.limit_amount"""

SETTLED = """AND (s.kind IN ('primary','additional') OR
                        (usage_based AND s.kind='test_calculation' AND NOT EXISTS (
                            SELECT 1 FROM model_budget_settlements p WHERE p.tenant_id=s.tenant_id
                              AND p.reservation_id=s.reservation_id AND p.kind='primary'))))"""


def original_body() -> str:
    return (
        str(ORIGINAL.DDL)
        .split("CREATE FUNCTION " + FUNCTION + "()", 1)[1]
        .split("AS $$", 1)[1]
        .split("$$;", 1)[0]
    )


def updated_body() -> str:
    body = original_body()
    replacements = (
        (
            "previous uuid; source jsonb;",
            "previous uuid; source jsonb; enrolled jsonb; usage_based boolean;",
        ),
        ("IF NEW.decision='passed' THEN", "IF NEW.decision='passed' THEN" + BASIS + USAGE_ROUNDS),
        (
            "OR q.body#>>'{cost,known_actual_cases}'",
            "OR (NOT usage_based AND (q.body#>>'{cost,known_actual_cases}'",
        ),
        (
            "'{cost,unknown_actual_cases}' IS DISTINCT FROM '0'))",
            "'{cost,unknown_actual_cases}' IS DISTINCT FROM '0'))))",
        ),
        (
            "OR EXISTS (SELECT 1 FROM model_budget_reservations WHERE tenant_id=NEW.tenant_id AND\n"
            "    state NOT IN ('settled','released'))",
            RETAINED,
        ),
        ("a.held_amount<>0 OR a.settled_amount>a.limit_amount", HELD),
        ("AND s.kind IN\n    ('primary','additional'))", SETTLED),
    )
    for old, new in replacements:
        if body.count(old) != 1:
            raise ValueError("Unexpected source of the publication gate")
        body = body.replace(old, new)
    return body


def upgrade() -> None:
    GUARD._execute(GUARD.replacement_sql(FUNCTION, original_body(), updated_body()))


def downgrade() -> None:
    GUARD._execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM evaluation_gate_decisions WHERE decision='passed'
                  AND source->>'evaluation_basis'='observed_usage_reference_v2') THEN
                RAISE EXCEPTION 'observed-usage publication history prevents downgrade';
            END IF;
        END $$;
    """)
    GUARD._execute(GUARD.replacement_sql(FUNCTION, updated_body(), original_body()))

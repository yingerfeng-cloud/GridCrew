"""Authorize one full V59 cohort with the original scope, inputs and rules."""

# ruff: noqa: S608 -- only exact approved deployment identities are interpolated.
from importlib import import_module

revision = "0150_m3_v59_qualification"
down_revision = "0149_m3_v58_zero_send_retry"
branch_labels = None
depends_on = None

FORMAL = import_module("migrations.versions.0148_m3_formal_replacement")
BASE = FORMAL.BASE
STAGE = (
    "gridcrew.server.m3.adr017.rollout-qualification.v1",
    "rollout_qualification",
    "a2f5dbd2-c50e-54b0-98c5-521c71143035",
)
SOURCE, SLOT, RUN = STAGE
ORIGINAL = "c7b9b4e1-e5ae-5980-b596-e6af600ad908"
PREDECESSOR = ("gridcrew.server.m3.adr017.rollout-evaluation.v1", "rollout_evaluation", ORIGINAL)
KEY = "adr017-v59-complete-qualification-20261128"
IDS = ", ".join(f"'{identity}'" for identity in BASE.identities(SOURCE))
SLOTS = FORMAL.SLOTS.replace("\n$$;", ", " + BASE.slot_values(SOURCE, SLOT) + "\n$$;")
PREVIOUS_BASIS = FORMAL.PREVIOUS.SCOPED
ANCHOR = "AND r.snapshot->>'position_key'='file_verify'"
assert PREVIOUS_BASIS.count(ANCHOR) == 1
BASIS = PREVIOUS_BASIS.replace(
    ANCHOR,
    ANCHOR + f"\n          AND ((r.id='{RUN}')=(s.source='{SOURCE}'))",
    1,
)

REGISTRATION = f"""
CREATE FUNCTION gridcrew_m3_v59_full_registration() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM '{RUN}'::uuid
        OR NEW.request_key IS DISTINCT FROM '{KEY}'
        OR NEW.snapshot->'supplement' IS NOT NULL
        OR NEW.snapshot->>'complete_rounds' IS DISTINCT FROM '3'
        OR NOT EXISTS (
            SELECT 1 FROM evaluation_runs predecessor
            WHERE predecessor.id='{ORIGINAL}'
                AND (predecessor.tenant_id,predecessor.organization_id,predecessor.workspace_id,
                     predecessor.employee_id,predecessor.release_id,predecessor.evaluation_context_id,
                     predecessor.suite_id,predecessor.dataset_id,predecessor.dataset_version,
                     predecessor.requested_by)=
                    (NEW.tenant_id,NEW.organization_id,NEW.workspace_id,NEW.employee_id,
                     NEW.release_id,NEW.evaluation_context_id,NEW.suite_id,NEW.dataset_id,
                     NEW.dataset_version,NEW.requested_by)
                AND predecessor.snapshot->'candidate'=NEW.snapshot->'candidate'
                AND predecessor.snapshot->'cases'=NEW.snapshot->'cases'
                AND predecessor.snapshot->'execution_model'=NEW.snapshot->'execution_model'
        )
    THEN RAISE EXCEPTION 'V59 qualification differs from its approved full cohort'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER v59_full_registration BEFORE INSERT ON evaluation_runs FOR EACH ROW
    WHEN (NEW.id='{RUN}' OR NEW.request_key='{KEY}')
    EXECUTE FUNCTION gridcrew_m3_v59_full_registration();
"""


def upgrade() -> None:
    opening = import_module("migrations.versions.0130_m3_scope_retest").opening
    BASE.DDL._execute(f"""
        {SLOTS}
        {BASIS}
        {opening(STAGE, PREDECESSOR)}
        {REGISTRATION}
        CREATE TRIGGER trg_m3_rollout_qualification_immutable BEFORE UPDATE OR DELETE ON evidence
        FOR EACH ROW WHEN (OLD.id IN ({IDS})) EXECUTE FUNCTION gridcrew_first_business_immutable();
    """)


def downgrade() -> None:
    BASE.DDL._execute(f"""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM evidence WHERE id IN ({IDS}))
            OR EXISTS (SELECT 1 FROM evaluation_runs WHERE id='{RUN}') THEN
            RAISE EXCEPTION 'preserve the approved V59 qualification' USING ERRCODE='23514';
        END IF; END $$;
        DROP TRIGGER trg_m3_rollout_qualification_immutable ON evidence;
        DROP TRIGGER trg_m3_{SLOT} ON evidence;
        DROP TRIGGER v59_full_registration ON evaluation_runs;
        DROP FUNCTION gridcrew_m3_v59_full_registration();
        {PREVIOUS_BASIS}
        {FORMAL.SLOTS}
    """)

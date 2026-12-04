"""Bind ADR-016's one corrective result to the registered and reviewed sources."""

from alembic import op

revision = "0135_m3_result_correction"
down_revision = "0134_m3_usage_publication"
branch_labels = None
depends_on = None

RUN = "b480ad31-142f-57ce-a3bf-7bf0ebf25929"
RESULT = "ebc5b650-c8a9-529f-a70b-5c06b661ae6d"
RUN_CHECKSUM = "b9532d537f3bbc73eff806e7ce121134f7480adae91c42e4b67fbeb3b1880e8f"
RULES_CHECKSUM = "b18720fc48bda4ee720cb76c2f8d8f8ac2c80f88c7b9eec5495c63e3f85e7069"
ORIGINAL_CASE = "6018ca5af8291e78a99d91b27af2675ad4585a6fbba8bb57df031849d3dbd932"
REVIEW_CASE = "c7165acf6110eb8f29bfb6fd314b62093f646cc9d8f5e6171103c35f4382403f"

# The two manifests are stored outside the observer's own digest.
GUARD = f"""
CREATE FUNCTION gridcrew_result_correction_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT NEW.document ? 'correction' THEN
        IF NEW.run_id = '{RUN}' AND (NEW.id = '{RESULT}' OR
            NEW.document->>'verifier_checksum' IS DISTINCT FROM '{ORIGINAL_CASE}') THEN
            RAISE EXCEPTION 'this result requires its approved corrective source';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.id IS DISTINCT FROM '{RESULT}'::uuid OR NEW.run_id IS DISTINCT FROM '{RUN}'::uuid
        OR NEW.request_key IS DISTINCT FROM 'evaluation-correction-b480ad31142f57cea3bf7bf0ebf25929'
        OR NEW.tenant_id IS DISTINCT FROM 'ad104a6e-62b5-5382-b8d9-68acd5bf958c'::uuid
        OR NEW.created_by IS DISTINCT FROM '6c9c884b-a46a-5f69-b290-c8a293b48b86'::uuid
        OR NEW.journal_collection_id IS DISTINCT FROM '75ece8dc-7224-5c91-bec0-7a3ed9e42fff'::uuid
        OR NEW.run_checksum IS DISTINCT FROM '{RUN_CHECKSUM}'
        OR NEW.document->>'rules_checksum' IS DISTINCT FROM '{RULES_CHECKSUM}'
        OR NEW.document->>'verifier_checksum' IS DISTINCT FROM '{REVIEW_CASE}'
        OR jsonb_array_length(NEW.document->'segments') IS DISTINCT FROM 3
        OR NEW.document->'correction' IS DISTINCT FROM jsonb_build_object(
            'authority','ADR-016/V58/2026-11-24',
            'original_observer','26d51fd73591b039709cd6a856d1504a02f9617cfe685d699b6fc81665d64282',
            'original_privacy_verifier','7568b19feb9c2ba1b393fd93aad3cc8d85b8de241bf3b7361bf96837889ef61e',
            'original_case_verifier','{ORIGINAL_CASE}',
            'review_observer','877038549f161001a08a27ac942ccf677170e91607739bf11f9743803e30dd98',
            'review_privacy_verifier','b354ddb01d8884ae8e4d1adbbbe1a56a6e719dd1ad834f984f92f5fd529f8399',
            'review_rules_checksum','eebb40c108f196139687b0fb699462a502ccdae8e4aa46937fdc2509c02997a4')
    THEN RAISE EXCEPTION 'evaluation result differs from the single approved correction'; END IF;
    RETURN NEW;
END $$;
"""


def upgrade() -> None:
    op.execute(GUARD)
    op.execute("""
        CREATE TRIGGER evaluation_result_correction_source BEFORE INSERT ON evaluation_results
        FOR EACH ROW EXECUTE FUNCTION gridcrew_result_correction_source()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM evaluation_results WHERE document ? 'correction') THEN
                RAISE EXCEPTION 'retain the source constraint for an issued corrective result';
            END IF;
        END $$;
    """)
    op.execute("DROP TRIGGER evaluation_result_correction_source ON evaluation_results")
    op.execute("DROP FUNCTION gridcrew_result_correction_source()")

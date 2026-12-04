"""Keep global commit guards while avoiding repeated unindexed/startup-cost scans."""

from importlib import import_module

from alembic import op

revision = "0100_m3_commit_query_plans"
down_revision = "0099_m3_exact_args_suite"
branch_labels = None
depends_on = None

FUNCTION = "gridcrew_model_input_binding_graph"
OLD_OPEN = "IF EXISTS (\n        SELECT 1 FROM model_call_send_bindings b"
NEW_OPEN = "IF (\n        SELECT count(*) FROM model_call_send_bindings b"
OLD_CLOSE = "\n    ) THEN\n        RAISE EXCEPTION 'model send differs from captured input'"
NEW_CLOSE = "\n    ) > 0 THEN\n        RAISE EXCEPTION 'model send differs from captured input'"


def original_body() -> str:
    source = str(import_module("migrations.versions.0060_m3_estimated_input_graph").UPGRADE)
    body = source.split("AS $$", 1)[1].split("$$;", 1)[0]
    repairs = import_module("migrations.versions.0061_m3_estimated_repair_input")
    if body.count(repairs.OLD_MESSAGE_CHECK) != 1:
        raise ValueError("Unexpected original model input graph")
    return body.replace(repairs.OLD_MESSAGE_CHECK, repairs.NEW_MESSAGE_CHECK, 1)


def updated_body() -> str:
    body = original_body()
    if body.count(OLD_OPEN) != 1 or body.count(OLD_CLOSE) != 1:
        raise ValueError("Unexpected full model input consistency condition")
    # A violation still rejects the transaction across the entire original graph.
    # Counting makes PostgreSQL plan for the complete scan. EXISTS was choosing
    # low-startup nested loops, expecting an early violation in a valid database.
    return body.replace(OLD_OPEN, NEW_OPEN, 1).replace(OLD_CLOSE, NEW_CLOSE, 1)


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, original_body(), updated_body()))
    op.create_index(
        "ix_model_budget_links_account",
        "model_budget_reservation_accounts",
        ["tenant_id", "account_id", "reservation_id"],
    )
    op.create_index(
        "ix_model_budget_settlement_reservation_kind",
        "model_budget_settlements",
        ["tenant_id", "reservation_id", "kind"],
    )


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(helper.replacement_sql(FUNCTION, updated_body(), original_body()))
    op.drop_index("ix_model_budget_settlement_reservation_kind")
    op.drop_index("ix_model_budget_links_account")

"""Source shape and exact preserved parent graphs; no PostgreSQL execution claim."""

import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import cast

from gridcrew_persistence.formal_schedule_models import FormalScheduleOccurrenceSource
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.schema import CreateTable


def test_occurrence_source_has_only_existing_task_and_schedule_fact_references() -> None:
    table = FormalScheduleOccurrenceSource.metadata.tables[
        FormalScheduleOccurrenceSource.__tablename__
    ]
    sql = str(CreateTable(table).compile(dialect=cast(Callable[[], Dialect], PGDialect)()))
    for name in ("tasks", "schedule_occurrences", "formal_schedule_revision_bindings"):
        assert "REFERENCES " + name in sql
    assert "clock" not in table.columns and "next_run_at" not in table.columns


def test_migration_preserves_the_manual_task_graph_and_all_original_checks() -> None:
    name = "migrations/versions/0051_m3_schedule_occurrence.py"
    spec = importlib.util.spec_from_file_location("schedule_occurrence_migration", name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parent = Path("migrations/versions/0049_m3_formal_task_binding.py").read_text()
    start = parent.index("CREATE FUNCTION gridcrew_formal_task_graph()")
    end = parent.index("END $$;", start) + len("END $$;")
    original = parent[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    assert module.ORIGINAL_TASK_GRAPH.strip() == original
    actual = module._scheduled_task_graph()
    assert (
        "src.task_id IS NULL AND (a.release_id<>r.id OR a.revision<>b.activation_revision)"
        in actual
    )
    assert "src.task_id IS NOT NULL AND a.revision<b.activation_revision" in actual
    for fragment in (
        "formal_schedule_origin_checksum",
        "gridcrew_check_formal_schedule_occurrence",
        "formal Task requires all fixed inputs and original Temporal start intent",
    ):
        assert fragment in actual
    native = module._receipt_schedule_graph()
    owner_check = "OR d->>'owner_principal_id' IS DISTINCT FROM e.owner_principal_id::text"
    assert native.count(owner_check) == 1
    assert native.index(owner_check) > native.index("IF is_new_pin AND (")
    assert (
        "e.status<>'active' OR r.status<>'executable'\n"
        "        OR d->>'owner_principal_id' IS DISTINCT FROM e.owner_principal_id::text" in native
    )
    assert (
        "formal Schedule occurrence history prevents destructive downgrade"
        in Path(name).read_text()
    )

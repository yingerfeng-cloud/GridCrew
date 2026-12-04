"""Admit the historical document's data time and quantity as versioned request inputs."""

import hashlib
import json
from importlib import import_module

revision = "0117_m3_historical_source_fields"
down_revision = "0116_m3_repair_feedback"
branch_labels = None
depends_on = None

PRIOR = import_module("migrations.versions.0091_m3_prior_fault_inputs")
SUITE = import_module("migrations.versions.0116_m3_repair_feedback")
DDL = import_module("migrations.versions.0062_m3_estimated_decision_graph")
DATASETS, INPUTS, SUITES = PRIOR.FUNCTIONS
CHECKSUM = "2fc5cdc8bee6c6f83e4ad58110f6f15fcc21d41f017904ea9f63bce7737e8b47"


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def corrected_manifest() -> str:
    document = json.loads(PRIOR.MANIFEST_V3_JSON)
    case = next(row for row in document["cases"] if row["case_id"] == "source_cite-N08")
    (index,) = case["request_indices"]
    document["source_requests"][index]["locators"].extend(("data_time", "quantity"))
    raw = canonical(document)
    if hashlib.sha256(raw.encode()).hexdigest() != CHECKSUM:
        raise ValueError("Unexpected historical source request manifest")
    return raw


def corrected_static_goals() -> str:
    templates = json.loads(PRIOR.INPUT_TEMPLATES_JSON)
    frozen = json.loads(PRIOR.FROZEN_STATIC_JSON)
    for case_id in frozen:
        goal = templates[case_id]
        goal["request_manifest_checksum"] = CHECKSUM
        raw = canonical(goal).encode()
        frozen[case_id] = {"checksum": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}
    return canonical(frozen)


ORIGINAL = "$prior_manifest$" + PRIOR.MANIFEST_V3_JSON + "$prior_manifest$::jsonb"
CORRECTED = "$historical_fields$" + corrected_manifest() + "$historical_fields$::jsonb"


def replace_once(body: str, old: str, new: str) -> str:
    if body.count(old) != 1:
        raise ValueError("Unexpected predecessor guard for historical source fields")
    return body.replace(old, new, 1)


def original_body(name: str) -> str:
    return str(SUITE.updated_body() if name == SUITES else PRIOR.updated_body(name))


def updated_body(name: str) -> str:
    body = original_body(name)
    if name == DATASETS:
        field = "NEW.snapshot->'request_manifest'"
        old = field + " IS DISTINCT FROM " + ORIGINAL
        return replace_once(body, old, f"({old} AND {field} IS DISTINCT FROM {CORRECTED})")
    if name == SUITES:
        field = "d.snapshot->'request_manifest'"
        old = f"{field} IS DISTINCT FROM {ORIGINAL}\n               OR {SUITE.NEW_PRIOR_CHECK}"
        new = (
            f"({old}) AND ({field} IS DISTINCT FROM {CORRECTED}\n"
            f"               OR NEW.snapshot->'rules'->>'scoring_code_checksum' "
            f"IS DISTINCT FROM '{SUITE.NEW_CODE}')"
        )
        return replace_once(body, old, new)
    if name != INPUTS:
        raise ValueError("Unknown source input guard")

    # The same three prior-fault inputs still require their original database associations.
    body = replace_once(
        body, "DECLARE prior_record jsonb;", "DECLARE revised boolean; prior_record jsonb;"
    )
    old = f"    IF request_dataset->'request_manifest'={ORIGINAL} THEN"
    body = replace_once(
        body,
        old,
        f"    revised := request_dataset->'request_manifest'={CORRECTED};\n"
        f"    IF revised OR request_dataset->'request_manifest'={ORIGINAL} THEN",
    )
    old_static = "$prior_static$" + PRIOR.FROZEN_STATIC_JSON + "$prior_static$::jsonb"
    new_static = "$historical_static$" + corrected_static_goals() + "$historical_static$::jsonb"
    body = replace_once(
        body,
        "frozen := " + old_static + ";",
        f"frozen := CASE WHEN revised THEN {new_static} ELSE {old_static} END;",
    )
    attach_prior = "            prior_goal := jsonb_set(prior_goal,'{prior_observations}'"
    return replace_once(
        body,
        attach_prior,
        "            IF revised THEN\n"
        "                prior_goal := jsonb_set(prior_goal,'{request_manifest_checksum}',"
        f"to_jsonb('{CHECKSUM}'::text));\n            END IF;\n" + attach_prior,
    )


DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.dataset_versions
        WHERE snapshot->'request_manifest'=__CORRECTED__) THEN
        RAISE EXCEPTION 'Historical source request Dataset prevents downgrade'
            USING ERRCODE='23514';
    END IF;
END $$;
""".replace("__CORRECTED__", CORRECTED)


def upgrade() -> None:
    for name in PRIOR.FUNCTIONS:
        DDL._execute(DDL.replacement_sql(name, original_body(name), updated_body(name)))


def downgrade() -> None:
    DDL._execute(DOWNGRADE_GUARD)
    for name in reversed(PRIOR.FUNCTIONS):
        DDL._execute(DDL.replacement_sql(name, updated_body(name), original_body(name)))

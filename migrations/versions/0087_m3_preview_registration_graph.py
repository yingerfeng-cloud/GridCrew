"""Register reference-only publication previews against their original checked plan."""

from importlib import import_module

revision = "0087_m3_preview_registration"
down_revision = "0086_m3_openai_provider"
branch_labels = None
depends_on = None

FUNCTIONS = (
    "gridcrew_capability_registration_graph",
    "gridcrew_capability_operation_guard",
)

# This branch admits a registration, never a send. The existing producer still
# reconstructs parameters, bytes, target, current IAM and native Activity proof
# before and inside the registration transaction, and again before dispatch.
# Do not translate this request into the older direct Tool/Skill envelope.
PREVIEW_BRANCH = r"""
    IF TG_TABLE_NAME='tool_calls' AND (
        (NEW.snapshot ?| ARRAY['opening','requirement']::text[]) OR EXISTS (
            SELECT 1 FROM activity_operations o WHERE
                (o.tenant_id,o.operation_id)=(NEW.tenant_id,NEW.operation_id)
                AND o.operation_type='task_publication_preview'
        )
    ) THEN
        DECLARE
            opening jsonb := NEW.snapshot->'opening';
            decision jsonb := opening->'decision';
            frame jsonb := decision->'inputs'->'context';
            candidate jsonb := decision->'cognition'->'decision';
            invocation jsonb := decision->'cognition'->'invocation';
            requirement jsonb := NEW.snapshot->'requirement';
            capability jsonb := requirement->'capability';
            release_body jsonb;
            tool_body jsonb;
            tool_node jsonb;
            connector_node jsonb;
        BEGIN
            IF NEW.parent_skill_run_id IS NOT NULL OR NEW.tool_slot IS NOT NULL
                OR NEW.native_request_hash IS NOT NULL
                OR jsonb_typeof(NEW.snapshot) IS DISTINCT FROM 'object'
                OR (NEW.snapshot - ARRAY['opening','requirement']::text[]) <> '{}'::jsonb
                OR jsonb_typeof(opening) IS DISTINCT FROM 'object'
                OR jsonb_typeof(requirement) IS DISTINCT FROM 'object'
                OR octet_length(gridcrew_m3_canonical_json(NEW.snapshot))>18432
                OR NEW.request_hash IS DISTINCT FROM encode(sha256(convert_to(
                    gridcrew_m3_canonical_json(NEW.snapshot),'UTF8')),'hex')
                OR decision->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
                OR decision->>'task_id' IS DISTINCT FROM NEW.task_id::text
                OR frame->>'owner_type' IS DISTINCT FROM 'task'
                OR frame->>'owner_id' IS DISTINCT FROM NEW.task_id::text
                OR frame->>'actor_principal_id' IS DISTINCT FROM NEW.created_by::text
                OR frame->'scope'->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
                OR frame->'scope'->>'organization_id' IS DISTINCT FROM NEW.organization_id::text
                OR frame->'scope'->>'workspace_id' IS DISTINCT FROM NEW.workspace_id::text
                OR frame->'release'->>'kind' IS DISTINCT FROM 'employee_release'
                OR frame->'release'->>'object_id' IS DISTINCT FROM NEW.release_id::text
                OR capability->>'kind' IS DISTINCT FROM 'tool'
                OR capability->'scope'->>'tenant_id' IS DISTINCT FROM NEW.tenant_id::text
                OR capability->>'object_id' IS DISTINCT FROM NEW.capability_id::text
                OR (capability->>'version')::integer IS DISTINCT FROM NEW.capability_version
                OR requirement->>'binding_id' IS DISTINCT FROM
                    'gridcrew.m3.document.publish.tool.v1'
                OR decision->'inputs'->>'operation' IS DISTINCT FROM 'plan'
                OR (opening->>'round')::integer IS DISTINCT FROM 1
                OR candidate->>'evidence_id' IS DISTINCT FROM NEW.decision_evidence_id::text
                OR candidate->>'result' IS DISTINCT FROM 'checked_candidate'
                OR invocation->>'state' IS DISTINCT FROM 'candidate'
                OR (candidate->>'call_id',candidate->>'receipt_id') IS DISTINCT FROM
                    (invocation->>'call_id',invocation->>'receipt_id') THEN
                RAISE EXCEPTION 'publication preview differs from its original request'
                    USING ERRCODE='23514';
            END IF;

            SELECT r.snapshot INTO release_body
            FROM tasks t
            JOIN employee_releases r ON (r.tenant_id,r.id)=(t.tenant_id,t.employee_release_id)
            JOIN workflow_execution_chains c ON (c.tenant_id,c.task_id)=(t.tenant_id,t.id)
            JOIN workflow_execution_runs n ON (n.tenant_id,n.task_id,n.run_generation)=
                (c.tenant_id,c.task_id,c.current_generation)
            JOIN activity_operations o ON (o.tenant_id,o.operation_id)=
                (NEW.tenant_id,NEW.operation_id)
            WHERE (t.tenant_id,t.id,t.employee_release_id,t.organization_id,t.workspace_id)=
                (NEW.tenant_id,NEW.task_id,NEW.release_id,NEW.organization_id,NEW.workspace_id)
                AND (o.task_id,o.operation_type,o.target_type,o.target_id,o.request_hash)=
                    (t.id,'task_publication_preview','tool',NEW.capability_id,NEW.request_hash)
                AND o.state='claimed' AND o.attempt_count=0 AND o.external_receipt IS NULL
                AND o.completed_run_id IS NULL AND o.result_digest IS NULL
                AND o.outcome_verified_at IS NULL AND o.first_run_id=n.run_id
                AND n.run_id=c.current_run_id AND n.worker_build_id=c.worker_build_id
                AND n.closed_at IS NULL AND n.close_status IS NULL
                AND c.current_generation=(frame->>'run_generation')::integer
                AND c.workflow_type='DigitalEmployeeTaskWorkflow'
                AND c.task_queue='gridcrew.execution.workflow.v1'
                AND (r.snapshot->'workflow'->>'type',r.snapshot->'workflow'->>'build_id')=
                    (c.workflow_type,c.worker_build_id)
                AND r.source_kind='assembly' AND r.status='executable'
                AND r.release_version=(frame->'release'->>'version')::integer
                AND r.checksum=frame->'release'->>'checksum'
                AND r.checksum=encode(sha256(convert_to(
                    gridcrew_m3_canonical_json(r.snapshot),'UTF8')),'hex')
                AND r.snapshot->'scope'=frame->'release'->'scope'
                AND t.input_manifest->>'execution_principal_id'=NEW.created_by::text
                AND t.input_manifest->>'purpose'=frame->>'purpose'
                AND t.input_manifest->>'approver_principal_id'=opening->>'approver_principal_id'
                AND t.input_manifest->>'escalation_principal_id' IS NOT DISTINCT FROM
                    opening->>'escalation_principal_id'
                AND opening->>'approver_principal_id' NOT IN
                    (NEW.created_by::text,t.requester_principal_id::text)
                AND (opening->>'escalation_principal_id' IS NULL OR
                    opening->>'escalation_principal_id' NOT IN (NEW.created_by::text,
                        t.requester_principal_id::text,opening->>'approver_principal_id'))
                AND t.input_digest=encode(sha256(convert_to(
                    gridcrew_m3_canonical_json(t.input_manifest),'UTF8')),'hex')
                AND ((frame->>'input_revision')::integer>1 OR
                    (frame->>'input_digest'=t.input_digest AND
                     decision->'inputs'->'input_references'=
                        (jsonb_build_array(t.input_manifest->'goal_input') ||
                         (t.input_manifest->'sources'))))
                AND statement_timestamp()<(decision->'inputs'->>'deadline')::timestamptz
                AND statement_timestamp()<(opening->>'deadline_at')::timestamptz
                AND EXISTS (
                    SELECT 1 FROM evidence e
                    JOIN model_calls m ON (m.tenant_id,m.id)=
                        (e.tenant_id,(e.verification_details->>'call_id')::uuid)
                    JOIN model_call_receipts p ON (p.tenant_id,p.id,p.call_id)=
                        (m.tenant_id,(invocation->>'receipt_id')::uuid,m.id)
                    WHERE (e.tenant_id,e.id)=(NEW.tenant_id,NEW.decision_evidence_id)
                        AND (e.organization_id,e.workspace_id)=
                            (NEW.organization_id,NEW.workspace_id)
                        AND e.source_kind='agent_decision_validation_v1'
                        AND e.source='gridcrew.agent-runtime.decision-validation.v1'
                        AND e.verification_status='verified'
                        AND e.checksum=candidate->>'evidence_checksum'
                        AND e.verification_details->>'result'='checked_candidate'
                        AND e.verification_details->>'task_id'=NEW.task_id::text
                        AND e.verification_details->'identity'=candidate->'identity'
                        AND e.verification_details->>'call_id'=invocation->>'call_id'
                        AND e.verification_details->>'receipt_id'=invocation->>'receipt_id'
                        AND candidate->'identity'->>'release_checksum'=r.checksum
                        AND candidate->'identity'->>'input_digest'=frame->>'input_digest'
                        AND candidate->'identity'->'input_revision'=frame->'input_revision'
                        AND candidate->'identity'->'run_generation'=frame->'run_generation'
                        AND m.id::text=invocation->>'call_id' AND m.state='received'
                        AND m.request_hash=invocation->>'request_hash'
                        AND (m.request_body - ARRAY['call_key','request_hash',
                            'budget_reservation_id']::text[])=decision->'inputs'
                        AND p.body->>'request_hash'=m.request_hash
                        AND p.body->>'call_key'=m.call_key
                        AND p.checksum=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(p.body),'UTF8')),'hex')
                )
                AND EXISTS (
                    SELECT 1 FROM activity_operations p
                    WHERE (p.tenant_id,p.task_id,p.operation_type,p.target_type,p.target_id)=
                        (t.tenant_id,t.id,'task_agent_plan_read','task',t.id)
                        AND p.state='applied' AND p.attempt_count=1
                        AND p.first_run_id=n.run_id AND p.completed_run_id=n.run_id
                        AND p.outcome_verified_at IS NOT NULL
                        AND p.external_receipt->>'profile'='gridcrew.task.agent.plan-read.v1'
                        AND p.external_receipt->>'operation_id'=p.operation_id::text
                        AND p.external_receipt->'request'=decision
                        AND p.external_receipt->'result'->'decision'=candidate
                        AND p.external_receipt->'result'->>'disposition'='request_approval'
                        AND p.external_receipt->'result'->'requires_approval'='true'::jsonb
                        AND (p.external_receipt->'result'->'preview_requirements') @>
                            jsonb_build_array(requirement)
                        AND p.external_receipt->>'activity_id'=
                            ('m3-plan-'||(frame->>'input_revision')||'-'||(frame->>'logical_step'))
                        AND (p.external_receipt->>'observed_at')::timestamptz=p.outcome_verified_at
                        AND p.request_hash=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(decision),'UTF8')),'hex')
                        AND p.result_digest=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(p.external_receipt),'UTF8')),'hex')
                        AND opening->>'plan_checksum'=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(p.external_receipt->'result'),'UTF8')),'hex')
                        AND p.external_receipt->'binding'=jsonb_build_object(
                            'namespace',c.namespace,'workflow_id',c.workflow_id,'run_id',n.run_id,
                            'run_generation',n.run_generation,'workflow_type',c.workflow_type,
                            'workflow_task_queue',c.task_queue,'workflow_build_id',n.worker_build_id)
                        AND EXISTS (
                            SELECT 1 FROM jsonb_array_elements(
                                p.external_receipt->'result'->'steps') s
                            WHERE s->>'step_key'=requirement->>'step_key'
                                AND s->'capability'=capability
                        )
                );
            IF release_body IS NULL THEN
                RAISE EXCEPTION 'publication preview has no exact current source and plan graph'
                    USING ERRCODE='23514';
            END IF;

            SELECT v.snapshot,n INTO tool_body,tool_node FROM tool_versions v
            JOIN tools t ON (t.tenant_id,t.id)=(v.tenant_id,v.object_id),
                jsonb_array_elements(release_body->'dependency_manifest'->'nodes') n
            WHERE (v.tenant_id,v.object_id,v.version)=
                (NEW.tenant_id,NEW.capability_id,NEW.capability_version)
                AND v.checksum=capability->>'checksum' AND t.status='active'
                AND v.checksum=encode(sha256(convert_to(
                    gridcrew_m3_canonical_json(v.snapshot),'UTF8')),'hex')
                AND (v.snapshot->>'kind',v.snapshot->>'object_id')=
                    ('tool',NEW.capability_id::text)
                AND v.snapshot->'scope'=capability->'scope'
                AND v.snapshot->'scope'->>'organization_id' IS NOT DISTINCT FROM
                    t.organization_id::text
                AND v.snapshot->'scope'->>'workspace_id' IS NOT DISTINCT FROM t.workspace_id::text
                AND (t.organization_id IS NULL OR t.organization_id=NEW.organization_id)
                AND (t.workspace_id IS NULL OR t.workspace_id=NEW.workspace_id)
                AND n->'descriptor'->'reference'=capability
                AND n->'descriptor'->>'binding_id'=requirement->>'binding_id'
                AND n->'descriptor'->>'input_schema_checksum'=
                    requirement->>'input_schema_checksum'
                -- Arithmetic '-' binds before JSON extraction; preserve the jsonb operand.
                AND ((n->'descriptor') - 'reference'::text)=jsonb_build_object(
                    'binding_id',v.snapshot->'definition'->'binding_id',
                    'implementation_digest',v.snapshot->'definition'->'implementation_digest',
                    'input_schema_checksum',v.snapshot->'definition'->'input_schema_checksum',
                    'output_schema_checksum',v.snapshot->'definition'->'output_schema_checksum')
                AND n->'dependencies'=v.snapshot->'definition'->'dependencies'
                AND jsonb_array_length(n->'dependencies')=1;
            IF tool_body IS NULL THEN
                RAISE EXCEPTION 'publication preview Tool differs from its locked implementation'
                    USING ERRCODE='23514';
            END IF;
            connector_node := tool_node->'dependencies'->0;
            IF connector_node->'reference'->>'kind' IS DISTINCT FROM 'connector'
                OR connector_node->>'binding_id' IS DISTINCT FROM
                    'gridcrew.m3.synthetic.document-publish.connector.v1'
                OR NOT EXISTS (
                    SELECT 1 FROM connector_versions v
                    JOIN connectors t ON (t.tenant_id,t.id)=(v.tenant_id,v.object_id),
                        jsonb_array_elements(release_body->'dependency_manifest'->'nodes') n
                    WHERE v.tenant_id=NEW.tenant_id
                        AND v.object_id::text=connector_node->'reference'->>'object_id'
                        AND v.version=(connector_node->'reference'->>'version')::integer
                        AND v.checksum=connector_node->'reference'->>'checksum'
                        AND t.status='active' AND n->'descriptor'=connector_node
                        AND v.snapshot->'scope'=connector_node->'reference'->'scope'
                        AND (t.organization_id IS NULL OR t.organization_id=NEW.organization_id)
                        AND (t.workspace_id IS NULL OR t.workspace_id=NEW.workspace_id)
                        AND v.checksum=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(v.snapshot),'UTF8')),'hex')
                        AND ((n->'descriptor') - 'reference'::text)=jsonb_build_object(
                            'binding_id',v.snapshot->'definition'->'binding_id',
                            'implementation_digest',v.snapshot->'definition'->'implementation_digest',
                            'input_schema_checksum',v.snapshot->'definition'->'input_schema_checksum',
                            'output_schema_checksum',v.snapshot->'definition'->'output_schema_checksum')
                ) OR 1<>(
                    SELECT count(*) FROM connector_environment_bindings v
                    JOIN connector_environments e ON (e.tenant_id,e.id)=(v.tenant_id,v.object_id),
                        jsonb_array_elements(release_body->'content'->'environments') r,
                        jsonb_array_elements(release_body->'dependency_manifest'->'nodes') n
                    WHERE v.tenant_id=NEW.tenant_id AND e.status='active'
                        AND (r->>'kind',r->>'object_id')=
                            ('connector_environment',v.object_id::text)
                        AND (r->>'version')::integer=v.version AND r->>'checksum'=v.checksum
                        AND r->'scope'=v.snapshot->'scope'
                        AND n->'descriptor'->'reference'=r
                        AND n->'dependencies'=jsonb_build_array(connector_node)
                        AND v.snapshot->'definition'->'connector'=connector_node
                        AND v.connector_id::text=connector_node->'reference'->>'object_id'
                        AND v.connector_version=(connector_node->'reference'->>'version')::integer
                        AND v.snapshot->'definition'->'target'->'scope'->>'tenant_id'=
                            v.snapshot->'scope'->>'tenant_id'
                        AND v.snapshot->'definition'->'target'->'scope'->>'organization_id'=
                            v.snapshot->'scope'->>'organization_id'
                        AND (v.snapshot->'definition'->'target'->'scope'->>'workspace_id' IS NULL
                            OR v.snapshot->'definition'->'target'->'scope'->>'workspace_id'=
                                v.snapshot->'scope'->>'workspace_id')
                        AND v.snapshot->'scope'->>'tenant_id'=NEW.tenant_id::text
                        AND (e.organization_id IS NULL OR e.organization_id=NEW.organization_id)
                        AND (e.workspace_id IS NULL OR e.workspace_id=NEW.workspace_id)
                        AND v.checksum=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(v.snapshot),'UTF8')),'hex')
                        AND v.snapshot->'definition'->>'target_checksum'=encode(sha256(convert_to(
                            gridcrew_m3_canonical_json(v.snapshot->'definition'->'target'),
                            'UTF8')),'hex')
                ) THEN
                RAISE EXCEPTION 'publication preview Connector or target differs from release'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
    END IF;
"""

DOWNGRADE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.activity_operations
            WHERE operation_type='task_publication_preview')
        OR EXISTS (SELECT 1 FROM public.tool_calls WHERE snapshot ? 'opening') THEN
        RAISE EXCEPTION 'publication preview history prevents downgrade' USING ERRCODE='23514';
    END IF;
END $$;
"""


def original_bodies() -> dict[str, str]:
    previous = import_module("migrations.versions.0066_m3_nested_tool_scope")
    ddl = import_module("migrations.versions.0037_m3_capability_registrations").DDL
    guard = ddl.split("FUNCTION " + FUNCTIONS[1] + "()", 1)[1]
    return {
        FUNCTIONS[0]: previous.updated_bodies()[FUNCTIONS[0]],
        FUNCTIONS[1]: guard.split("AS $$", 1)[1].split("$$;", 1)[0],
    }


def updated_bodies() -> dict[str, str]:
    result = original_bodies()
    before, tail = result[FUNCTIONS[0]].split("BEGIN", 1)
    result[FUNCTIONS[0]] = before + "BEGIN" + PREVIEW_BRANCH + tail
    old = "IN ('skill_run','tool_call')"
    if result[FUNCTIONS[1]].count(old) != 2:
        raise ValueError("Unexpected original capability operation guard")
    result[FUNCTIONS[1]] = result[FUNCTIONS[1]].replace(
        old, "IN ('skill_run','tool_call','task_publication_preview')"
    )
    return result


def upgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    old, new = original_bodies(), updated_bodies()
    for name in FUNCTIONS:
        helper._execute(helper.replacement_sql(name, old[name], new[name]))


def downgrade() -> None:
    helper = import_module("migrations.versions.0062_m3_estimated_decision_graph")
    helper._execute(DOWNGRADE_GUARD)
    old, new = original_bodies(), updated_bodies()
    for name in FUNCTIONS:
        helper._execute(helper.replacement_sql(name, new[name], old[name]))

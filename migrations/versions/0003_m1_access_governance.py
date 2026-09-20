"""Create M1 access, position, and digital employee facts.

Revision ID: 0003_m1_access_governance
Revises: 0002_m1_identity_tenancy
Create Date: 2026-09-20
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0003_m1_access_governance"
down_revision: str | None = "0002_m1_identity_tenancy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _execute_script(script: str) -> None:
    if context.is_offline_mode():
        op.execute(script)
        return
    adapted_connection: Any = op.get_bind().connection
    adapted_connection.run_async(lambda connection: connection.execute(script))


def upgrade() -> None:
    _execute_script(
        """
        CREATE FUNCTION gridcrew_reject_immutable_row() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'immutable platform record cannot be changed'
                USING ERRCODE = '55000';
        END;
        $$;

        CREATE TABLE access_roles (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            business_key varchar(128) NOT NULL,
            name varchar(256) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_access_roles_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_access_roles_tenant_business_key UNIQUE (tenant_id, business_key),
            CONSTRAINT ck_access_roles_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_access_roles_version CHECK (version >= 1)
        );

        CREATE TABLE permission_policies (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            business_key varchar(128) NOT NULL,
            current_version integer,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_permission_policies_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_permission_policies_tenant_business_key UNIQUE (
                tenant_id, business_key
            )
        );

        CREATE TABLE permission_policy_versions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            policy_id uuid NOT NULL,
            version integer NOT NULL,
            effect varchar(16) NOT NULL,
            actions jsonb NOT NULL,
            conditions jsonb NOT NULL,
            schema_version integer NOT NULL DEFAULT 1,
            checksum varchar(64) NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, policy_id, version),
            CONSTRAINT fk_permission_policy_versions_policy FOREIGN KEY (
                tenant_id, policy_id
            ) REFERENCES permission_policies(tenant_id, id),
            CONSTRAINT ck_permission_policy_versions_version CHECK (version >= 1),
            CONSTRAINT ck_permission_policy_versions_effect CHECK (effect IN ('allow', 'deny')),
            CONSTRAINT ck_permission_policy_versions_schema CHECK (schema_version >= 1)
        );

        ALTER TABLE permission_policies
        ADD CONSTRAINT fk_permission_policies_current_version FOREIGN KEY (
            tenant_id, id, current_version
        ) REFERENCES permission_policy_versions(tenant_id, policy_id, version);

        CREATE TRIGGER trg_permission_policy_versions_immutable
        BEFORE UPDATE OR DELETE ON permission_policy_versions
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE role_policy_bindings (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            role_id uuid NOT NULL,
            policy_id uuid NOT NULL,
            policy_version integer NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, role_id, policy_id, policy_version),
            CONSTRAINT fk_role_policy_bindings_role FOREIGN KEY (
                tenant_id, role_id
            ) REFERENCES access_roles(tenant_id, id),
            CONSTRAINT fk_role_policy_bindings_policy_version FOREIGN KEY (
                tenant_id, policy_id, policy_version
            ) REFERENCES permission_policy_versions(tenant_id, policy_id, version)
        );

        CREATE TABLE role_assignments (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            principal_id uuid NOT NULL REFERENCES principals(id),
            role_id uuid NOT NULL,
            scope_type varchar(32) NOT NULL,
            organization_id uuid,
            workspace_id uuid,
            status varchar(32) NOT NULL DEFAULT 'active',
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_role_assignments_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_role_assignments_membership FOREIGN KEY (
                tenant_id, principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT fk_role_assignments_role FOREIGN KEY (
                tenant_id, role_id
            ) REFERENCES access_roles(tenant_id, id),
            CONSTRAINT fk_role_assignments_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_role_assignments_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT ck_role_assignments_scope CHECK (
                (scope_type = 'tenant' AND organization_id IS NULL AND workspace_id IS NULL)
                OR (scope_type = 'organization' AND organization_id IS NOT NULL
                    AND workspace_id IS NULL)
                OR (scope_type = 'workspace' AND organization_id IS NULL
                    AND workspace_id IS NOT NULL)
            ),
            CONSTRAINT ck_role_assignments_status CHECK (status IN ('active', 'disabled'))
        );

        CREATE TABLE position_templates (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            business_key varchar(128) NOT NULL,
            current_version integer,
            status varchar(32) NOT NULL DEFAULT 'active',
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_position_templates_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_position_templates_tenant_business_key UNIQUE (
                tenant_id, business_key
            ),
            CONSTRAINT ck_position_templates_status CHECK (status IN ('active', 'disabled'))
        );

        CREATE TABLE position_template_versions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            template_id uuid NOT NULL,
            version integer NOT NULL,
            name varchar(256) NOT NULL,
            responsibilities jsonb NOT NULL,
            schema_version integer NOT NULL DEFAULT 1,
            checksum varchar(64) NOT NULL,
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, template_id, version),
            CONSTRAINT fk_position_template_versions_template FOREIGN KEY (
                tenant_id, template_id
            ) REFERENCES position_templates(tenant_id, id),
            CONSTRAINT ck_position_template_versions_version CHECK (version >= 1),
            CONSTRAINT ck_position_template_versions_schema CHECK (schema_version >= 1)
        );

        ALTER TABLE position_templates
        ADD CONSTRAINT fk_position_templates_current_version FOREIGN KEY (
            tenant_id, id, current_version
        ) REFERENCES position_template_versions(tenant_id, template_id, version);

        CREATE TRIGGER trg_position_template_versions_immutable
        BEFORE UPDATE OR DELETE ON position_template_versions
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row();

        CREATE TABLE positions (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            organization_id uuid NOT NULL,
            template_id uuid NOT NULL,
            template_version integer NOT NULL,
            business_key varchar(128) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_positions_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_positions_tenant_business_key UNIQUE (tenant_id, business_key),
            CONSTRAINT fk_positions_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_positions_template_version FOREIGN KEY (
                tenant_id, template_id, template_version
            ) REFERENCES position_template_versions(tenant_id, template_id, version),
            CONSTRAINT ck_positions_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_positions_version CHECK (version >= 1)
        );

        CREATE TABLE digital_employees (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            principal_id uuid NOT NULL REFERENCES principals(id),
            owner_principal_id uuid NOT NULL REFERENCES principals(id),
            position_id uuid NOT NULL,
            active_release_id uuid,
            business_key varchar(128) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_digital_employees_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_digital_employees_tenant_business_key UNIQUE (
                tenant_id, business_key
            ),
            CONSTRAINT uq_digital_employees_tenant_principal UNIQUE (
                tenant_id, principal_id
            ),
            CONSTRAINT fk_digital_employees_membership FOREIGN KEY (
                tenant_id, principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT fk_digital_employees_owner_membership FOREIGN KEY (
                tenant_id, owner_principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT fk_digital_employees_position FOREIGN KEY (
                tenant_id, position_id
            ) REFERENCES positions(tenant_id, id),
            CONSTRAINT ck_digital_employees_no_m1_release CHECK (active_release_id IS NULL),
            CONSTRAINT ck_digital_employees_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_digital_employees_version CHECK (version >= 1)
        );

        CREATE FUNCTION gridcrew_require_digital_employee_principals() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM principals
                WHERE id = NEW.principal_id AND actor_type = 'digital_employee'
            ) THEN
                RAISE EXCEPTION 'digital employee principal has the wrong actor type'
                    USING ERRCODE = '23514';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM principals
                WHERE id = NEW.owner_principal_id AND actor_type = 'human'
            ) THEN
                RAISE EXCEPTION 'digital employee owner must be human'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_digital_employees_require_principal_types
        BEFORE INSERT OR UPDATE OF principal_id, owner_principal_id ON digital_employees
        FOR EACH ROW EXECUTE FUNCTION gridcrew_require_digital_employee_principals();

        CREATE INDEX ix_role_assignments_principal
            ON role_assignments (tenant_id, principal_id, status);
        CREATE INDEX ix_positions_organization
            ON positions (tenant_id, organization_id);

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew') THEN
                REVOKE UPDATE, DELETE ON permission_policy_versions FROM gridcrew;
                REVOKE UPDATE, DELETE ON position_template_versions FROM gridcrew;
            END IF;
        END;
        $$;
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP TABLE digital_employees;
        DROP FUNCTION gridcrew_require_digital_employee_principals();
        DROP TABLE positions;
        ALTER TABLE position_templates DROP CONSTRAINT fk_position_templates_current_version;
        DROP TABLE position_template_versions;
        DROP TABLE position_templates;
        DROP TABLE role_assignments;
        DROP TABLE role_policy_bindings;
        ALTER TABLE permission_policies DROP CONSTRAINT fk_permission_policies_current_version;
        DROP TABLE permission_policy_versions;
        DROP TABLE permission_policies;
        DROP TABLE access_roles;
        DROP FUNCTION gridcrew_reject_immutable_row();
        """
    )

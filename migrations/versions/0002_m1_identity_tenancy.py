"""Create M1 identity, tenant, organization, and session facts.

Revision ID: 0002_m1_identity_tenancy
Revises: 0001_platform_metadata
Create Date: 2026-09-20
"""

from collections.abc import Sequence
from typing import Any

from alembic import context, op

revision: str = "0002_m1_identity_tenancy"
down_revision: str | None = "0001_platform_metadata"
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
        CREATE TABLE principals (
            id uuid PRIMARY KEY,
            actor_type varchar(32) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            display_name varchar(256) NOT NULL,
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT ck_principals_actor_type CHECK (
                actor_type IN ('human', 'service', 'digital_employee', 'system')
            ),
            CONSTRAINT ck_principals_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_principals_version CHECK (version >= 1)
        );

        CREATE TABLE tenants (
            id uuid PRIMARY KEY,
            business_key varchar(128) NOT NULL,
            name varchar(256) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_tenants_business_key UNIQUE (business_key),
            CONSTRAINT ck_tenants_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_tenants_version CHECK (version >= 1)
        );

        CREATE TABLE user_profiles (
            principal_id uuid PRIMARY KEY REFERENCES principals(id),
            email varchar(320),
            display_name varchar(256) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE FUNCTION gridcrew_require_human_profile() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM principals
                WHERE id = NEW.principal_id AND actor_type = 'human'
            ) THEN
                RAISE EXCEPTION 'user profile principal must be human'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_user_profiles_require_human
        BEFORE INSERT OR UPDATE OF principal_id ON user_profiles
        FOR EACH ROW EXECUTE FUNCTION gridcrew_require_human_profile();

        CREATE TABLE external_identities (
            id uuid PRIMARY KEY,
            issuer varchar(512) NOT NULL,
            subject varchar(512) NOT NULL,
            principal_id uuid NOT NULL REFERENCES principals(id),
            last_authenticated_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_external_identities_issuer_subject UNIQUE (issuer, subject)
        );

        CREATE TABLE tenant_memberships (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            principal_id uuid NOT NULL REFERENCES principals(id),
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_tenant_memberships_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_tenant_memberships_tenant_principal UNIQUE (
                tenant_id, principal_id
            ),
            CONSTRAINT ck_tenant_memberships_status CHECK (
                status IN ('active', 'disabled')
            ),
            CONSTRAINT ck_tenant_memberships_version CHECK (version >= 1)
        );

        CREATE TABLE service_identities (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            principal_id uuid NOT NULL REFERENCES principals(id),
            business_key varchar(128) NOT NULL,
            credential_ref varchar(512) NOT NULL,
            purpose varchar(256) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_service_identities_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_service_identities_tenant_business_key UNIQUE (
                tenant_id, business_key
            ),
            CONSTRAINT uq_service_identities_tenant_principal UNIQUE (
                tenant_id, principal_id
            ),
            CONSTRAINT fk_service_identities_tenant_membership FOREIGN KEY (
                tenant_id, principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT ck_service_identities_status CHECK (
                status IN ('active', 'disabled')
            ),
            CONSTRAINT ck_service_identities_version CHECK (version >= 1)
        );

        CREATE FUNCTION gridcrew_require_service_principal() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM principals
                WHERE id = NEW.principal_id AND actor_type = 'service'
            ) THEN
                RAISE EXCEPTION 'service identity principal must be service'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_service_identities_require_service
        BEFORE INSERT OR UPDATE OF principal_id ON service_identities
        FOR EACH ROW EXECUTE FUNCTION gridcrew_require_service_principal();

        CREATE TABLE organizations (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            business_key varchar(128) NOT NULL,
            parent_id uuid,
            name varchar(256) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_organizations_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_organizations_tenant_business_key UNIQUE (
                tenant_id, business_key
            ),
            CONSTRAINT fk_organizations_parent_same_tenant FOREIGN KEY (
                tenant_id, parent_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT ck_organizations_not_self CHECK (parent_id IS NULL OR parent_id <> id),
            CONSTRAINT ck_organizations_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_organizations_version CHECK (version >= 1)
        );

        CREATE FUNCTION gridcrew_reject_organization_cycle() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.parent_id IS NULL THEN
                RETURN NEW;
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended(NEW.tenant_id::text, 0));
            IF EXISTS (
                WITH RECURSIVE ancestors(id, parent_id) AS (
                    SELECT id, parent_id
                    FROM organizations
                    WHERE tenant_id = NEW.tenant_id AND id = NEW.parent_id
                    UNION ALL
                    SELECT parent.id, parent.parent_id
                    FROM organizations parent
                    JOIN ancestors child ON parent.id = child.parent_id
                    WHERE parent.tenant_id = NEW.tenant_id
                )
                SELECT 1 FROM ancestors WHERE id = NEW.id
            ) THEN
                RAISE EXCEPTION 'organization hierarchy cycle'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER trg_organizations_reject_cycle
        BEFORE INSERT OR UPDATE OF tenant_id, parent_id ON organizations
        FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_organization_cycle();

        CREATE TABLE organization_memberships (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            organization_id uuid NOT NULL,
            principal_id uuid NOT NULL REFERENCES principals(id),
            status varchar(32) NOT NULL DEFAULT 'active',
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_organization_memberships_scope UNIQUE (
                tenant_id, organization_id, principal_id
            ),
            CONSTRAINT fk_organization_memberships_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT fk_organization_memberships_tenant_membership FOREIGN KEY (
                tenant_id, principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT ck_organization_memberships_status CHECK (
                status IN ('active', 'disabled')
            )
        );

        CREATE TABLE workspaces (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            organization_id uuid NOT NULL,
            business_key varchar(128) NOT NULL,
            name varchar(256) NOT NULL,
            status varchar(32) NOT NULL DEFAULT 'active',
            version integer NOT NULL DEFAULT 1,
            created_by uuid NOT NULL REFERENCES principals(id),
            updated_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_workspaces_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_workspaces_tenant_business_key UNIQUE (tenant_id, business_key),
            CONSTRAINT fk_workspaces_organization FOREIGN KEY (
                tenant_id, organization_id
            ) REFERENCES organizations(tenant_id, id),
            CONSTRAINT ck_workspaces_status CHECK (status IN ('active', 'disabled')),
            CONSTRAINT ck_workspaces_version CHECK (version >= 1)
        );

        CREATE TABLE workspace_memberships (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            workspace_id uuid NOT NULL,
            principal_id uuid NOT NULL REFERENCES principals(id),
            status varchar(32) NOT NULL DEFAULT 'active',
            created_by uuid NOT NULL REFERENCES principals(id),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_workspace_memberships_scope UNIQUE (
                tenant_id, workspace_id, principal_id
            ),
            CONSTRAINT fk_workspace_memberships_workspace FOREIGN KEY (
                tenant_id, workspace_id
            ) REFERENCES workspaces(tenant_id, id),
            CONSTRAINT fk_workspace_memberships_tenant_membership FOREIGN KEY (
                tenant_id, principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id),
            CONSTRAINT ck_workspace_memberships_status CHECK (
                status IN ('active', 'disabled')
            )
        );

        CREATE TABLE browser_login_transactions (
            id uuid PRIMARY KEY,
            state_hash bytea NOT NULL UNIQUE,
            browser_binding_hash bytea NOT NULL,
            nonce varchar(256) NOT NULL,
            pkce_verifier varchar(256) NOT NULL,
            redirect_uri varchar(1024) NOT NULL,
            expires_at timestamptz NOT NULL,
            consumed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE browser_sessions (
            id uuid PRIMARY KEY,
            session_hash bytea NOT NULL UNIQUE,
            principal_id uuid NOT NULL REFERENCES principals(id),
            selected_tenant_id uuid,
            csrf_hash bytea NOT NULL,
            idle_expires_at timestamptz NOT NULL,
            absolute_expires_at timestamptz NOT NULL,
            last_seen_at timestamptz NOT NULL,
            revoked_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT fk_browser_sessions_selected_membership FOREIGN KEY (
                selected_tenant_id, principal_id
            ) REFERENCES tenant_memberships(tenant_id, principal_id)
        );

        CREATE INDEX ix_tenant_memberships_principal
            ON tenant_memberships (principal_id, status);
        CREATE INDEX ix_organizations_tenant_parent
            ON organizations (tenant_id, parent_id);
        CREATE INDEX ix_workspaces_tenant_organization
            ON workspaces (tenant_id, organization_id);
        CREATE INDEX ix_browser_login_transactions_expiry
            ON browser_login_transactions (expires_at);
        CREATE INDEX ix_browser_sessions_expiry
            ON browser_sessions (idle_expires_at, absolute_expires_at);
        """
    )


def downgrade() -> None:
    _execute_script(
        """
        DROP TABLE browser_sessions;
        DROP TABLE browser_login_transactions;
        DROP TABLE workspace_memberships;
        DROP TABLE workspaces;
        DROP TABLE organization_memberships;
        DROP TRIGGER trg_organizations_reject_cycle ON organizations;
        DROP FUNCTION gridcrew_reject_organization_cycle();
        DROP TABLE organizations;
        DROP TABLE service_identities;
        DROP FUNCTION gridcrew_require_service_principal();
        DROP TABLE tenant_memberships;
        DROP TABLE external_identities;
        DROP TABLE user_profiles;
        DROP FUNCTION gridcrew_require_human_profile();
        DROP TABLE tenants;
        DROP TABLE principals;
        """
    )

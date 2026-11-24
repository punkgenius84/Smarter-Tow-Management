"""Initial tenant identity and access schema.

Rewritten in place during PR #1 review (never merged or deployed), per the review's
recommendation to ship one clean initial migration rather than a flawed one plus fixes.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_tenant_identity"
down_revision = None
branch_labels = None
depends_on = None

NOW = sa.text("now()")
MEMBERSHIP_STATUSES = "'invited', 'active', 'suspended', 'removed'"
PERMISSION_SCOPES = "'company', 'platform'"
COMPANY_SCOPE_DEFAULT = sa.text("'company'::character varying")

AUDIT_GUARD_FUNCTION = """
CREATE FUNCTION audit_events_reject_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only (% rejected)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
"""


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column(
            "timezone",
            sa.String(64),
            nullable=False,
            server_default=sa.text("'America/New_York'::character varying"),
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )
    op.create_index("ix_companies_slug", "companies", ["slug"], unique=True)

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("password_hash", sa.String(255)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.CheckConstraint("email = lower(btrim(email))", name="ck_users_email_normalized"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "company_memberships",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("companies.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'invited'::character varying"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("company_id", "user_id", name="uq_membership_company_user"),
        sa.UniqueConstraint("id", "company_id", name="uq_membership_id_company"),
        sa.CheckConstraint(f"status IN ({MEMBERSHIP_STATUSES})", name="ck_membership_status"),
    )
    op.create_index("ix_company_memberships_company_id", "company_memberships", ["company_id"])
    op.create_index("ix_company_memberships_user_id", "company_memberships", ["user_id"])

    op.create_table(
        "permissions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("key", sa.String(120), nullable=False, unique=True),
        sa.Column("scope", sa.String(20), nullable=False),
        sa.Column("description", sa.String(255), nullable=False),
        sa.UniqueConstraint("id", "scope", name="uq_permissions_id_scope"),
        sa.CheckConstraint(f"scope IN ({PERMISSION_SCOPES})", name="ck_permissions_scope"),
    )

    op.create_table(
        "role_templates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column(
            "description",
            sa.String(255),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
    )

    op.create_table(
        "role_template_permissions",
        sa.Column("role_template_id", sa.Uuid(), nullable=False),
        sa.Column("permission_id", sa.Uuid(), nullable=False),
        sa.Column(
            "permission_scope",
            sa.String(20),
            nullable=False,
            server_default=COMPANY_SCOPE_DEFAULT,
        ),
        sa.PrimaryKeyConstraint(
            "role_template_id", "permission_id", name="pk_role_template_permissions"
        ),
        sa.ForeignKeyConstraint(
            ["role_template_id"],
            ["role_templates.id"],
            name="fk_role_template_permissions_template",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["permission_id", "permission_scope"],
            ["permissions.id", "permissions.scope"],
            name="fk_role_template_permissions_permission_scope",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "permission_scope = 'company'",
            name="ck_role_template_permissions_company_scope",
        ),
    )

    op.create_table(
        "roles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("companies.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "template_id",
            sa.Uuid(),
            sa.ForeignKey("role_templates.id", ondelete="SET NULL"),
        ),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.UniqueConstraint("company_id", "key", name="uq_role_company_key"),
        sa.UniqueConstraint("id", "company_id", name="uq_role_id_company"),
    )
    op.create_index("ix_roles_company_id", "roles", ["company_id"])

    op.create_table(
        "role_permissions",
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("permission_id", sa.Uuid(), nullable=False),
        sa.Column(
            "permission_scope",
            sa.String(20),
            nullable=False,
            server_default=COMPANY_SCOPE_DEFAULT,
        ),
        sa.PrimaryKeyConstraint("role_id", "permission_id", name="pk_role_permissions"),
        sa.ForeignKeyConstraint(
            ["role_id"], ["roles.id"], name="fk_role_permissions_role", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["permission_id", "permission_scope"],
            ["permissions.id", "permissions.scope"],
            name="fk_role_permissions_permission_scope",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "permission_scope = 'company'", name="ck_role_permissions_company_scope"
        ),
    )

    op.create_table(
        "membership_roles",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("membership_id", "role_id", name="pk_membership_roles"),
        sa.ForeignKeyConstraint(
            ["membership_id", "company_id"],
            ["company_memberships.id", "company_memberships.company_id"],
            name="fk_membership_roles_membership_company",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["role_id", "company_id"],
            ["roles.id", "roles.company_id"],
            name="fk_membership_roles_role_company",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_membership_roles_company_id", "membership_roles", ["company_id"])
    op.create_index("ix_membership_roles_role_id", "membership_roles", ["role_id"])

    op.create_table(
        "platform_admin_assignments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("role_key", sa.String(80), nullable=False),
        sa.Column(
            "granted_by_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="RESTRICT")),
        sa.Column(
            "actor_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT")
        ),
        sa.Column("action", sa.String(120), nullable=False),
        sa.Column("target_type", sa.String(100), nullable=False),
        sa.Column("target_id", sa.String(100), nullable=False),
        sa.Column("request_id", sa.String(100)),
        sa.Column(
            "details",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )
    op.create_index("ix_audit_company_created", "audit_events", ["company_id", "created_at"])

    op.execute(AUDIT_GUARD_FUNCTION)
    op.execute(
        "CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events "
        "FOR EACH ROW EXECUTE FUNCTION audit_events_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON audit_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_events_reject_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_events_no_truncate ON audit_events")
    op.execute("DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit_events_reject_mutation()")
    op.drop_index("ix_audit_company_created", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_table("platform_admin_assignments")
    op.drop_index("ix_membership_roles_role_id", table_name="membership_roles")
    op.drop_index("ix_membership_roles_company_id", table_name="membership_roles")
    op.drop_table("membership_roles")
    op.drop_table("role_permissions")
    op.drop_index("ix_roles_company_id", table_name="roles")
    op.drop_table("roles")
    op.drop_table("role_template_permissions")
    op.drop_table("role_templates")
    op.drop_table("permissions")
    op.drop_index("ix_company_memberships_user_id", table_name="company_memberships")
    op.drop_index("ix_company_memberships_company_id", table_name="company_memberships")
    op.drop_table("company_memberships")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
    op.drop_index("ix_companies_slug", table_name="companies")
    op.drop_table("companies")

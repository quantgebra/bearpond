import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None

SCHEMA: str = "bearpond"
LEGACY_AUTH_SCHEMA: str = "auth"


# ----------------------------------------------------------------------------------------------------------------------
def upgrade() -> None:
    connection: sa.Connection = op.get_bind()
    is_sqlite: bool = connection.dialect.name == "sqlite"
    schema_name: str | None = None if is_sqlite else SCHEMA
    inspector: sa.Inspector = sa.inspect(connection)

    # create bearpond-owned auth settings and permission grant rules in the bearpond schema
    if not inspector.has_table("auth_settings", schema=schema_name):
        op.create_table(
            "auth_settings",
            sa.Column("singleton_id", sa.Integer(), primary_key=True),
            sa.Column("session_duration_minutes", sa.Integer(), nullable=False),
            sa.Column("is_local_enabled", sa.Boolean(), nullable=False),
            sa.CheckConstraint("singleton_id = 1", name="auth_settings_singleton"),
            schema=SCHEMA,
        )

    if not inspector.has_table("grant_rules", schema=schema_name):
        op.create_table(
            "grant_rules",
            sa.Column("rule_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("role_id", sa.String(), sa.ForeignKey("auth.roles.role_id", ondelete="CASCADE"), nullable=False),
            sa.Column("permission", sa.String(), nullable=False),
            sa.Column("subject", sa.String(), nullable=True),
            sa.Column("subject_kind", sa.String(), nullable=True),
            schema=SCHEMA,
        )
        op.create_index("ix_bearpond_grant_rules_role_id", "grant_rules", ["role_id"], schema=schema_name)

    # migrate and drop pre-split tables from the auth schema on PostgreSQL databases
    if not is_sqlite:
        _migrate_legacy_auth_settings(connection, inspector)
        _migrate_legacy_grant_rules(connection, inspector)


# ----------------------------------------------------------------------------------------------------------------------
def downgrade() -> None:
    connection: sa.Connection = op.get_bind()
    schema_name: str | None = None if connection.dialect.name == "sqlite" else SCHEMA
    op.drop_table("grant_rules", schema=schema_name)
    op.drop_table("auth_settings", schema=schema_name)


# ----------------------------------------------------------------------------------------------------------------------
def _migrate_legacy_auth_settings(connection: sa.Connection, inspector: sa.Inspector) -> None:
    if inspector.has_table("auth_settings", schema=LEGACY_AUTH_SCHEMA):
        connection.execute(
            sa.text(
                "INSERT INTO bearpond.auth_settings (singleton_id, session_duration_minutes, is_local_enabled) "
                "SELECT singleton_id, session_duration_minutes, is_local_enabled FROM auth.auth_settings "
                "ON CONFLICT (singleton_id) DO NOTHING"
            )
        )
        op.drop_table("auth_settings", schema=LEGACY_AUTH_SCHEMA)


# ----------------------------------------------------------------------------------------------------------------------
def _migrate_legacy_grant_rules(connection: sa.Connection, inspector: sa.Inspector) -> None:
    if inspector.has_table("grant_rules", schema=LEGACY_AUTH_SCHEMA):
        existing_count: int = int(
            connection.execute(sa.text("SELECT COUNT(*) FROM bearpond.grant_rules")).scalar_one()
        )
        if existing_count == 0:
            connection.execute(
                sa.text(
                    "INSERT INTO bearpond.grant_rules (role_id, permission, subject, subject_kind) "
                    "SELECT role_id, permission, subject, subject_kind FROM auth.grant_rules "
                    "WHERE role_id IN (SELECT role_id FROM auth.roles) "
                    "ORDER BY rule_id"
                )
            )
        op.drop_table("grant_rules", schema=LEGACY_AUTH_SCHEMA)

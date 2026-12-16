import uuid

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SCHEMA = "auth"


# ----------------------------------------------------------------------------------------------------------------------
def upgrade() -> None:
    connection: sa.Connection = op.get_bind()

    # providers and their dependent records refer to stable generated ids instead of mutable names
    op.create_table(
        "oidc_providers_new",
        sa.Column("provider_id", sa.String(), primary_key=True),
        sa.Column("provider_name", sa.String(), nullable=False, unique=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("client_secret", sa.Text(), nullable=True),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("authorize_parameters", sa.JSON(), nullable=False),
        sa.Column("groups_claim", sa.String(), nullable=False),
        sa.Column("username_claim", sa.String(), nullable=False),
        sa.Column("name_claim", sa.String(), nullable=False),
        sa.Column("email_claim", sa.String(), nullable=False),
        sa.Column("logout", sa.String(16), nullable=False),
        sa.Column("is_insecure_http_allowed", sa.Boolean(), nullable=False),
        schema=SCHEMA,
    )
    old_providers: sa.Table = _load_table(connection, "oidc_providers")
    new_providers: sa.Table = _load_table(connection, "oidc_providers_new")
    provider_ids_by_name: dict[str, str] = {}
    for row in connection.execute(sa.select(old_providers)).mappings():
        provider_id: str = uuid.uuid4().hex
        provider_name: str = row["provider_name"]
        provider_ids_by_name[provider_name] = provider_id
        values: dict[str, object] = dict(row)
        values["provider_id"] = provider_id
        values["client_secret"] = None
        connection.execute(new_providers.insert().values(**values))

    op.create_table(
        "oidc_pending_logins",
        sa.Column("state", sa.String(), primary_key=True),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("verifier", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("next_path", sa.Text(), nullable=False),
        sa.Column("expires_datetime", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )

    op.create_table(
        "sessions_new",
        sa.Column("token_hash", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("auth.users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("provider_group_names", sa.JSON(), nullable=False),
        sa.Column("csrf_token", sa.String(), nullable=False),
        sa.Column("created_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_datetime", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    old_sessions: sa.Table = _load_table(connection, "sessions")
    new_sessions: sa.Table = _load_table(connection, "sessions_new")
    for row in connection.execute(sa.select(old_sessions)).mappings():
        values: dict[str, object] = dict(row)
        old_provider_name: str = str(values.pop("provider_name"))
        values["provider_id"] = provider_ids_by_name.get(old_provider_name, old_provider_name)
        connection.execute(new_sessions.insert().values(**values))

    op.create_table(
        "provider_groups_new",
        sa.Column("provider_group_id", sa.String(), primary_key=True),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("provider_group_name", sa.String(), nullable=False),
        sa.Column("seen_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("provider_id", "provider_group_name", name="provider_groups_unique"),
        schema=SCHEMA,
    )
    old_provider_groups: sa.Table = _load_table(connection, "provider_groups")
    new_provider_groups: sa.Table = _load_table(connection, "provider_groups_new")
    for row in connection.execute(sa.select(old_provider_groups)).mappings():
        connection.execute(
            new_provider_groups.insert().values(
                provider_group_id=uuid.uuid4().hex,
                provider_id=provider_ids_by_name[row["provider_name"]],
                provider_group_name=row["provider_group_name"],
                seen_datetime=row["seen_datetime"],
            )
        )

    # roles, memberships, mappings and rules keep their relationships through the new ids
    op.create_table(
        "roles",
        sa.Column("role_id", sa.String(), primary_key=True),
        sa.Column("role_name", sa.String(), nullable=False, unique=True),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("created_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("generated_kind", sa.String(), nullable=True),
        sa.Column("generated_subject", sa.String(), nullable=True),
        schema=SCHEMA,
    )
    old_groups: sa.Table = _load_table(connection, "groups")
    roles: sa.Table = _load_table(connection, "roles")
    role_ids_by_name: dict[str, str] = {}
    for row in connection.execute(sa.select(old_groups)).mappings():
        role_id: str = uuid.uuid4().hex
        role_name: str = row["group_name"]
        role_ids_by_name[role_name] = role_id
        connection.execute(
            roles.insert().values(
                role_id=role_id,
                role_name=role_name,
                description=row["description"],
                created_datetime=row["created_datetime"],
                generated_kind=None,
                generated_subject=None,
            )
        )

    op.create_table(
        "user_roles",
        sa.Column("membership_id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("auth.users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("role_id", sa.String(), sa.ForeignKey("auth.roles.role_id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("user_id", "role_id", name="user_roles_user_role_unique"),
        schema=SCHEMA,
    )
    old_user_groups: sa.Table = _load_table(connection, "user_groups")
    user_roles: sa.Table = _load_table(connection, "user_roles")
    for row in connection.execute(sa.select(old_user_groups)).mappings():
        connection.execute(
            user_roles.insert().values(
                membership_id=uuid.uuid4().hex,
                user_id=row["user_id"],
                role_id=role_ids_by_name[row["group_name"]],
            )
        )

    op.create_table(
        "role_mappings",
        sa.Column("mapping_id", sa.String(), primary_key=True),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("provider_group_name", sa.String(), nullable=False),
        sa.Column("role_id", sa.String(), sa.ForeignKey("auth.roles.role_id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("provider_id", "provider_group_name", "role_id", name="role_mappings_unique"),
        schema=SCHEMA,
    )
    old_mappings: sa.Table = _load_table(connection, "group_mappings")
    role_mappings: sa.Table = _load_table(connection, "role_mappings")
    for row in connection.execute(sa.select(old_mappings)).mappings():
        connection.execute(
            role_mappings.insert().values(
                mapping_id=uuid.uuid4().hex,
                provider_id=provider_ids_by_name[row["provider_name"]],
                provider_group_name=row["provider_group_name"],
                role_id=role_ids_by_name[row["group_name"]],
            )
        )

    op.create_table(
        "grant_rules_new",
        sa.Column("rule_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("role_id", sa.String(), sa.ForeignKey("auth.roles.role_id", ondelete="CASCADE"), nullable=False),
        sa.Column("permission", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=True),
        sa.Column("subject_kind", sa.String(), nullable=True),
        schema=SCHEMA,
    )
    old_rules: sa.Table = _load_table(connection, "grant_rules")
    new_rules: sa.Table = _load_table(connection, "grant_rules_new")
    for row in connection.execute(sa.select(old_rules)).mappings():
        connection.execute(
            new_rules.insert().values(
                rule_id=row["rule_id"],
                role_id=role_ids_by_name[row["group_name"]],
                permission=row["permission"],
                subject=row["subject"],
                subject_kind=row["subject_kind"],
            )
        )

    for table_name in (
        "grant_rules",
        "group_mappings",
        "user_groups",
        "groups",
        "provider_groups",
        "sessions",
        "oidc_providers",
    ):
        op.drop_table(table_name, schema=_get_schema(connection))
    op.rename_table("oidc_providers_new", "oidc_providers", schema=_get_schema(connection))
    op.rename_table("provider_groups_new", "provider_groups", schema=_get_schema(connection))
    op.rename_table("grant_rules_new", "grant_rules", schema=_get_schema(connection))
    op.rename_table("sessions_new", "sessions", schema=_get_schema(connection))

    op.create_index("ix_auth_sessions_user_id", "sessions", ["user_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_sessions_expires_datetime", "sessions", ["expires_datetime"], schema=_get_schema(connection))
    op.create_index("ix_auth_oidc_pending_logins_provider_id", "oidc_pending_logins", ["provider_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_provider_groups_provider_id", "provider_groups", ["provider_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_user_roles_user_id", "user_roles", ["user_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_user_roles_role_id", "user_roles", ["role_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_role_mappings_provider_id", "role_mappings", ["provider_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_role_mappings_role_id", "role_mappings", ["role_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_grant_rules_role_id", "grant_rules", ["role_id"], schema=_get_schema(connection))


# ----------------------------------------------------------------------------------------------------------------------
def downgrade() -> None:
    connection: sa.Connection = op.get_bind()
    providers: sa.Table = _load_table(connection, "oidc_providers")
    roles: sa.Table = _load_table(connection, "roles")
    provider_names_by_id: dict[str, str] = {
        row["provider_id"]: row["provider_name"] for row in connection.execute(sa.select(providers)).mappings()
    }
    role_names_by_id: dict[str, str] = {
        row["role_id"]: row["role_name"] for row in connection.execute(sa.select(roles)).mappings()
    }

    op.create_table(
        "oidc_providers_old",
        sa.Column("provider_name", sa.String(), primary_key=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("authorize_parameters", sa.JSON(), nullable=False),
        sa.Column("groups_claim", sa.String(), nullable=False),
        sa.Column("username_claim", sa.String(), nullable=False),
        sa.Column("name_claim", sa.String(), nullable=False),
        sa.Column("email_claim", sa.String(), nullable=False),
        sa.Column("logout", sa.String(16), nullable=False),
        sa.Column("is_insecure_http_allowed", sa.Boolean(), nullable=False),
        schema=SCHEMA,
    )
    old_providers: sa.Table = _load_table(connection, "oidc_providers_old")
    for row in connection.execute(sa.select(providers)).mappings():
        values: dict[str, object] = dict(row)
        del values["provider_id"]
        del values["client_secret"]
        connection.execute(old_providers.insert().values(**values))

    op.create_table(
        "sessions_old",
        sa.Column("token_hash", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("auth.users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider_name", sa.String(), nullable=False),
        sa.Column("provider_group_names", sa.JSON(), nullable=False),
        sa.Column("csrf_token", sa.String(), nullable=False),
        sa.Column("created_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_datetime", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    new_sessions: sa.Table = _load_table(connection, "sessions")
    old_sessions: sa.Table = _load_table(connection, "sessions_old")
    for row in connection.execute(sa.select(new_sessions)).mappings():
        values: dict[str, object] = dict(row)
        provider_id: str = str(values.pop("provider_id"))
        values["provider_name"] = provider_names_by_id.get(provider_id, provider_id)
        connection.execute(old_sessions.insert().values(**values))

    op.create_table(
        "groups",
        sa.Column("group_name", sa.String(), primary_key=True),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("created_datetime", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    groups: sa.Table = _load_table(connection, "groups")
    for row in connection.execute(sa.select(roles)).mappings():
        connection.execute(
            groups.insert().values(
                group_name=row["role_name"], description=row["description"], created_datetime=row["created_datetime"]
            )
        )

    op.create_table(
        "user_groups",
        sa.Column("user_id", sa.String(), sa.ForeignKey("auth.users.user_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("group_name", sa.String(), sa.ForeignKey("auth.groups.group_name", ondelete="CASCADE"), primary_key=True),
        schema=SCHEMA,
    )
    user_groups: sa.Table = _load_table(connection, "user_groups")
    user_roles: sa.Table = _load_table(connection, "user_roles")
    for row in connection.execute(sa.select(user_roles)).mappings():
        connection.execute(
            user_groups.insert().values(user_id=row["user_id"], group_name=role_names_by_id[row["role_id"]])
        )

    op.create_table(
        "provider_groups_old",
        sa.Column("provider_name", sa.String(), primary_key=True),
        sa.Column("provider_group_name", sa.String(), primary_key=True),
        sa.Column("seen_datetime", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    old_provider_groups: sa.Table = _load_table(connection, "provider_groups_old")
    new_provider_groups: sa.Table = _load_table(connection, "provider_groups")
    for row in connection.execute(sa.select(new_provider_groups)).mappings():
        connection.execute(
            old_provider_groups.insert().values(
                provider_name=provider_names_by_id[row["provider_id"]],
                provider_group_name=row["provider_group_name"],
                seen_datetime=row["seen_datetime"],
            )
        )

    op.create_table(
        "group_mappings",
        sa.Column("provider_name", sa.String(), primary_key=True),
        sa.Column("provider_group_name", sa.String(), primary_key=True),
        sa.Column("group_name", sa.String(), sa.ForeignKey("auth.groups.group_name", ondelete="CASCADE"), primary_key=True),
        schema=SCHEMA,
    )
    group_mappings: sa.Table = _load_table(connection, "group_mappings")
    role_mappings: sa.Table = _load_table(connection, "role_mappings")
    for row in connection.execute(sa.select(role_mappings)).mappings():
        connection.execute(
            group_mappings.insert().values(
                provider_name=provider_names_by_id[row["provider_id"]],
                provider_group_name=row["provider_group_name"],
                group_name=role_names_by_id[row["role_id"]],
            )
        )

    op.create_table(
        "grant_rules_old",
        sa.Column("rule_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("group_name", sa.String(), sa.ForeignKey("auth.groups.group_name", ondelete="CASCADE"), nullable=False),
        sa.Column("permission", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=True),
        sa.Column("subject_kind", sa.String(), nullable=True),
        schema=SCHEMA,
    )
    old_rules: sa.Table = _load_table(connection, "grant_rules_old")
    new_rules: sa.Table = _load_table(connection, "grant_rules")
    for row in connection.execute(sa.select(new_rules)).mappings():
        connection.execute(
            old_rules.insert().values(
                rule_id=row["rule_id"],
                group_name=role_names_by_id[row["role_id"]],
                permission=row["permission"],
                subject=row["subject"],
                subject_kind=row["subject_kind"],
            )
        )

    for table_name in (
        "grant_rules",
        "role_mappings",
        "user_roles",
        "roles",
        "provider_groups",
        "oidc_pending_logins",
        "sessions",
        "oidc_providers",
    ):
        op.drop_table(table_name, schema=_get_schema(connection))
    op.rename_table("oidc_providers_old", "oidc_providers", schema=_get_schema(connection))
    op.rename_table("provider_groups_old", "provider_groups", schema=_get_schema(connection))
    op.rename_table("grant_rules_old", "grant_rules", schema=_get_schema(connection))
    op.rename_table("sessions_old", "sessions", schema=_get_schema(connection))
    op.create_index("ix_auth_sessions_user_id", "sessions", ["user_id"], schema=_get_schema(connection))
    op.create_index("ix_auth_sessions_expires_datetime", "sessions", ["expires_datetime"], schema=_get_schema(connection))
    op.create_index("ix_auth_user_groups_group_name", "user_groups", ["group_name"], schema=_get_schema(connection))
    op.create_index("ix_auth_group_mappings_group_name", "group_mappings", ["group_name"], schema=_get_schema(connection))
    op.create_index("ix_auth_grant_rules_group_name", "grant_rules", ["group_name"], schema=_get_schema(connection))


# ----------------------------------------------------------------------------------------------------------------------
def _load_table(connection: sa.Connection, table_name: str) -> sa.Table:
    result: sa.Table = sa.Table(
        table_name, sa.MetaData(), schema=_get_schema(connection), autoload_with=connection
    )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def _get_schema(connection: sa.Connection) -> str | None:
    result: str | None = SCHEMA if connection.dialect.name != "sqlite" else None
    return result

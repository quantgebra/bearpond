import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None

SCHEMA: str = "bearpond"


# ----------------------------------------------------------------------------------------------------------------------
def upgrade() -> None:
    connection: sa.Connection = op.get_bind()
    is_sqlite: bool = connection.dialect.name == "sqlite"
    schema_name: str | None = None if is_sqlite else SCHEMA
    inspector: sa.Inspector = sa.inspect(connection)

    # table mapping content-addressed small object hashes to byte slices inside immutable packfiles
    if not inspector.has_table("packed_objects", schema=schema_name):
        op.create_table(
            "packed_objects",
            sa.Column("sha256", sa.String(), primary_key=True),
            sa.Column("pack_id", sa.String(), nullable=False),
            sa.Column("offset", sa.BigInteger(), nullable=False),
            sa.Column("stored_size", sa.Integer(), nullable=False),
            sa.Column("raw_size", sa.BigInteger(), nullable=False),
            sa.Column("codec", sa.Integer(), nullable=False),
            schema=SCHEMA,
        )
        op.create_index("ix_bearpond_packed_objects_pack_id", "packed_objects", ["pack_id"], schema=schema_name)

    # per-path declared upload targets so multi-batch uploads query only the batch's paths by primary key
    if not inspector.has_table("transaction_declared_files", schema=schema_name):
        fk_target_repo: str = "transactions.repo" if is_sqlite else f"{SCHEMA}.transactions.repo"
        fk_target_txn: str = "transactions.txn_uuid" if is_sqlite else f"{SCHEMA}.transactions.txn_uuid"
        op.create_table(
            "transaction_declared_files",
            sa.Column("repo", sa.String(), primary_key=True),
            sa.Column("txn_uuid", sa.String(), primary_key=True),
            sa.Column("path", sa.String(), primary_key=True),
            sa.Column("sha256", sa.String(), nullable=False),
            sa.Column("size", sa.BigInteger(), nullable=False),
            sa.ForeignKeyConstraint(["repo", "txn_uuid"], [fk_target_repo, fk_target_txn]),
            schema=SCHEMA,
        )

    # seq indexes on objects so incremental manifest diffs scan only rows touched after from_seq
    existing_index_names: set[str] = set()
    for index_info in inspector.get_indexes("objects", schema=schema_name):
        index_name: str | None = index_info.get("name")
        if index_name is not None:
            existing_index_names.add(index_name)

    if "ix_bearpond_objects_repo_added_seq" not in existing_index_names:
        op.create_index("ix_bearpond_objects_repo_added_seq", "objects", ["repo", "added_seq"], schema=schema_name)
    if "ix_bearpond_objects_repo_removed_seq" not in existing_index_names:
        op.create_index("ix_bearpond_objects_repo_removed_seq", "objects", ["repo", "removed_seq"], schema=schema_name)

    # precomputed change counts on commits so history listings and summaries never deserialize multi-MB JSON arrays
    existing_commit_columns: set[str] = set()
    for column_info in inspector.get_columns("commits", schema=schema_name):
        existing_commit_columns.add(str(column_info["name"]))

    added_any_count_column: bool = False
    for count_col in ("added_count", "removed_count", "updated_count"):
        if count_col not in existing_commit_columns:
            op.add_column(
                "commits",
                sa.Column(count_col, sa.Integer(), nullable=False, server_default="0"),
                schema=schema_name,
            )
            added_any_count_column = True

    if added_any_count_column:
        if is_sqlite:
            connection.execute(
                sa.text(
                    "UPDATE commits SET "
                    "added_count = COALESCE(json_array_length(added), 0), "
                    "removed_count = COALESCE(json_array_length(removed), 0), "
                    "updated_count = COALESCE(json_array_length(updated), 0)"
                )
            )
        else:
            connection.execute(
                sa.text(
                    f"UPDATE {SCHEMA}.commits SET "
                    "added_count = COALESCE(json_array_length(added::json), 0), "
                    "removed_count = COALESCE(json_array_length(removed::json), 0), "
                    "updated_count = COALESCE(json_array_length(updated::json), 0)"
                )
            )


# ----------------------------------------------------------------------------------------------------------------------
def downgrade() -> None:
    connection: sa.Connection = op.get_bind()
    schema_name: str | None = None if connection.dialect.name == "sqlite" else SCHEMA
    op.drop_column("commits", "updated_count", schema=schema_name)
    op.drop_column("commits", "removed_count", schema=schema_name)
    op.drop_column("commits", "added_count", schema=schema_name)
    op.drop_index("ix_bearpond_objects_repo_removed_seq", table_name="objects", schema=schema_name)
    op.drop_index("ix_bearpond_objects_repo_added_seq", table_name="objects", schema=schema_name)
    op.drop_table("transaction_declared_files", schema=schema_name)
    op.drop_table("packed_objects", schema=schema_name)

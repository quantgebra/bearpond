import sqlalchemy
from sqlalchemy import orm
from sqlalchemy.dialects import postgresql, sqlite

from bearpond_protocol import types
from . import base

_SQL_CHUNK_SIZE: int = 500


# ======================================================================================================================
class TransactionUploadedFileRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "transaction_uploaded_files"
    __table_args__ = (
        sqlalchemy.ForeignKeyConstraint(
            ["repo", "txn_uuid"],
            ["bearpond.transactions.repo", "bearpond.transactions.txn_uuid"],
        ),
    )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_files_by_txn_uuid(session: orm.Session, repo_name: str, txn_uuid: str) -> list[types.FileMetadata]:
        statement: sqlalchemy.Select = (
            sqlalchemy.select(TransactionUploadedFileRecord)
            .where(
                TransactionUploadedFileRecord.repo_name == repo_name,
                TransactionUploadedFileRecord.txn_uuid == txn_uuid,
            )
            .order_by(TransactionUploadedFileRecord.path)
        )
        result: list[types.FileMetadata] = []
        for record in session.scalars(statement):
            result.append(types.FileMetadata(path=record.path, sha256=record.sha256, size=record.size))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def record_file(session: orm.Session, repo_name: str, txn_uuid: str, file: types.FileMetadata) -> None:
        # a retried upload of the same path is idempotent: the declared hash is fixed at begin time, so a retry can only
        # ever rewrite the same row
        existing: TransactionUploadedFileRecord | None = session.get(
            TransactionUploadedFileRecord, (repo_name, txn_uuid, file.path)
        )
        if existing is None:
            session.add(
                TransactionUploadedFileRecord(
                    repo_name=repo_name, txn_uuid=txn_uuid, path=file.path, sha256=file.sha256, size=file.size
                )
            )
        else:
            existing.sha256 = file.sha256
            existing.size = file.size
        session.flush()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def record_files(session: orm.Session, repo_name: str, txn_uuid: str, files: list[types.FileMetadata]) -> None:
        # bulk-record a batch of uploaded files idempotently so retrying a batch rewrites or skips existing rows cleanly
        rows_by_path: dict[str, dict[str, object]] = {}
        for each_file in files:
            rows_by_path[each_file.path] = {
                "repo_name": repo_name,
                "txn_uuid": txn_uuid,
                "path": each_file.path,
                "sha256": str(each_file.sha256),
                "size": each_file.size,
            }
        all_rows: list[dict[str, object]] = list(rows_by_path.values())
        dialect_name: str = session.get_bind().dialect.name
        start_index: int = 0
        while start_index < len(all_rows):
            chunk: list[dict[str, object]] = all_rows[start_index : start_index + _SQL_CHUNK_SIZE]
            if dialect_name == "postgresql":
                pg_stmt: postgresql.Insert = postgresql.insert(TransactionUploadedFileRecord).values(chunk)
                session.execute(pg_stmt.on_conflict_do_nothing(index_elements=["repo", "txn_uuid", "path"]))
            else:
                sq_stmt: sqlite.Insert = sqlite.insert(TransactionUploadedFileRecord).values(chunk)
                session.execute(sq_stmt.on_conflict_do_nothing(index_elements=["repo", "txn_uuid", "path"]))
            start_index += _SQL_CHUNK_SIZE
        if all_rows:
            session.flush()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_txn_uuid(session: orm.Session, repo_name: str, txn_uuid: str) -> None:
        session.execute(
            sqlalchemy.delete(TransactionUploadedFileRecord).where(
                TransactionUploadedFileRecord.repo_name == repo_name,
                TransactionUploadedFileRecord.txn_uuid == txn_uuid,
            )
        )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def rename_repo(session: orm.Session, old_repo_name: str, new_repo_name: str) -> None:
        statement: sqlalchemy.Update = (
            sqlalchemy.update(TransactionUploadedFileRecord)
            .where(TransactionUploadedFileRecord.repo_name == old_repo_name)
            .values(repo_name=new_repo_name)
        )
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_repo(session: orm.Session, repo_name: str) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(TransactionUploadedFileRecord).where(
            TransactionUploadedFileRecord.repo_name == repo_name
        )
        session.execute(statement)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: orm.Mapped[str] = orm.mapped_column("repo", primary_key=True)
    txn_uuid: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    path: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    sha256: orm.Mapped[str]
    size: orm.Mapped[int]

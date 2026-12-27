import sqlalchemy
from sqlalchemy import orm
from sqlalchemy.dialects import postgresql, sqlite

from bearpond_protocol import types
from . import base

_SQL_CHUNK_SIZE: int = 500


# ======================================================================================================================
class TransactionDeclaredFileRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "transaction_declared_files"
    __table_args__ = (
        sqlalchemy.ForeignKeyConstraint(
            ["repo", "txn_uuid"],
            ["bearpond.transactions.repo", "bearpond.transactions.txn_uuid"],
        ),
    )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_file_by_path(
        session: orm.Session, repo_name: str, txn_uuid: str, rel_path: str
    ) -> types.FileMetadata | None:
        record: TransactionDeclaredFileRecord | None = session.get(
            TransactionDeclaredFileRecord, (repo_name, txn_uuid, rel_path)
        )
        result: types.FileMetadata | None = None
        if record is not None:
            result = types.FileMetadata(
                path=record.path, sha256=types.Sha256(record.sha256), size=record.size
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_files_for_paths(
        session: orm.Session, repo_name: str, txn_uuid: str, paths: set[str]
    ) -> dict[str, types.FileMetadata]:
        result: dict[str, types.FileMetadata] = {}
        if paths:
            path_list: list[str] = sorted(paths)
            start_index: int = 0
            while start_index < len(path_list):
                chunk: list[str] = path_list[start_index : start_index + _SQL_CHUNK_SIZE]
                statement: sqlalchemy.Select = sqlalchemy.select(TransactionDeclaredFileRecord).where(
                    TransactionDeclaredFileRecord.repo_name == repo_name,
                    TransactionDeclaredFileRecord.txn_uuid == txn_uuid,
                    TransactionDeclaredFileRecord.path.in_(chunk),
                )
                for record in session.scalars(statement):
                    result[record.path] = types.FileMetadata(
                        path=record.path, sha256=types.Sha256(record.sha256), size=record.size
                    )
                start_index += _SQL_CHUNK_SIZE
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def record_files(session: orm.Session, repo_name: str, txn_uuid: str, files: list[types.FileMetadata]) -> None:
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
                pg_stmt: postgresql.Insert = postgresql.insert(TransactionDeclaredFileRecord).values(chunk)
                session.execute(pg_stmt.on_conflict_do_nothing(index_elements=["repo", "txn_uuid", "path"]))
            else:
                sq_stmt: sqlite.Insert = sqlite.insert(TransactionDeclaredFileRecord).values(chunk)
                session.execute(sq_stmt.on_conflict_do_nothing(index_elements=["repo", "txn_uuid", "path"]))
            start_index += _SQL_CHUNK_SIZE
        if all_rows:
            session.flush()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_txn_uuid(session: orm.Session, repo_name: str, txn_uuid: str) -> None:
        session.execute(
            sqlalchemy.delete(TransactionDeclaredFileRecord).where(
                TransactionDeclaredFileRecord.repo_name == repo_name,
                TransactionDeclaredFileRecord.txn_uuid == txn_uuid,
            )
        )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def rename_repo(session: orm.Session, old_repo_name: str, new_repo_name: str) -> None:
        statement: sqlalchemy.Update = (
            sqlalchemy.update(TransactionDeclaredFileRecord)
            .where(TransactionDeclaredFileRecord.repo_name == old_repo_name)
            .values(repo_name=new_repo_name)
        )
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_repo(session: orm.Session, repo_name: str) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(TransactionDeclaredFileRecord).where(
            TransactionDeclaredFileRecord.repo_name == repo_name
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

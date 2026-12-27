import sqlalchemy
from pydantic import TypeAdapter
from sqlalchemy import orm

from bearpond_protocol import types
from . import base
from . import repo_record
from . import transaction
from . import transaction_declared_file_record
from . import transaction_uploaded_file_record

_FILE_LIST_ADAPTER: TypeAdapter[list[types.FileMetadata]] = TypeAdapter(list[types.FileMetadata])
_UPDATED_LIST_ADAPTER: TypeAdapter[list[types.UpdatedFileMetadata]] = TypeAdapter(list[types.UpdatedFileMetadata])


# ======================================================================================================================
class TransactionRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "transactions"
    __table_args__ = (sqlalchemy.Index("transactions_repo_txn", "repo", "txn_uuid"),)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_transaction(session: orm.Session, repo_name: str, txn_uuid: str) -> transaction.Transaction | None:
        # the transaction as it is in flight, with the files that have been uploaded so far
        record: TransactionRecord | None = session.get(TransactionRecord, (repo_name, txn_uuid))
        result: transaction.Transaction | None = None
        if record is not None:
            result = transaction.Transaction(
                txn_uuid=types.TxnUuid(txn_uuid),
                created_at=record.created_at,
                added=_FILE_LIST_ADAPTER.validate_python(record.added),
                removed=_FILE_LIST_ADAPTER.validate_python(record.removed),
                updated=_UPDATED_LIST_ADAPTER.validate_python(record.updated),
                uploaded=transaction_uploaded_file_record.TransactionUploadedFileRecord.get_files_by_txn_uuid(
                    session, repo_name, txn_uuid
                ),
                user=record.user,
                reason=record.reason,
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_created_at_by_txn_uuid(session: orm.Session, repo_name: str, txn_uuid: str) -> str | None:
        statement: sqlalchemy.Select = sqlalchemy.select(TransactionRecord.created_at).where(
            TransactionRecord.repo_name == repo_name, TransactionRecord.txn_uuid == txn_uuid
        )
        return session.scalars(statement).first()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def add_transaction(session: orm.Session, repo_name: str, txn: transaction.Transaction) -> None:
        session.add(
            TransactionRecord(
                repo_name=repo_name,
                txn_uuid=txn.txn_uuid,
                created_at=txn.created_at,
                added=[f.model_dump() for f in txn.added],
                removed=[f.model_dump() for f in txn.removed],
                updated=[f.model_dump() for f in txn.updated],
                user=txn.user,
                reason=txn.reason,
            )
        )
        session.flush()
        declared_uploads: list[types.FileMetadata] = list(txn.added)
        for updated_file in txn.updated:
            declared_uploads.append(
                types.FileMetadata(
                    path=updated_file.path,
                    sha256=updated_file.new_sha256,
                    size=updated_file.new_size,
                )
            )
        if declared_uploads:
            transaction_declared_file_record.TransactionDeclaredFileRecord.record_files(
                session, repo_name, txn.txn_uuid, declared_uploads
            )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_txn_uuid(session: orm.Session, repo_name: str, txn_uuid: str) -> None:
        # child rows referring to the transaction go first
        transaction_declared_file_record.TransactionDeclaredFileRecord.delete_by_txn_uuid(
            session, repo_name, txn_uuid
        )
        transaction_uploaded_file_record.TransactionUploadedFileRecord.delete_by_txn_uuid(
            session, repo_name, txn_uuid
        )
        session.execute(
            sqlalchemy.delete(TransactionRecord).where(
                TransactionRecord.repo_name == repo_name, TransactionRecord.txn_uuid == txn_uuid
            )
        )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def rename_repo(session: orm.Session, old_repo_name: str, new_repo_name: str) -> None:
        # insert parent transaction rows under the new repo name before repointing child file tables and removing old rows
        statement: sqlalchemy.Select = sqlalchemy.select(TransactionRecord).where(
            TransactionRecord.repo_name == old_repo_name
        )
        open_records: list[TransactionRecord] = list(session.scalars(statement))
        if open_records:
            for open_record in open_records:
                cloned_record: TransactionRecord = TransactionRecord(
                    repo_name=new_repo_name,
                    txn_uuid=open_record.txn_uuid,
                    created_at=open_record.created_at,
                    added=open_record.added,
                    removed=open_record.removed,
                    updated=open_record.updated,
                    user=open_record.user,
                    reason=open_record.reason,
                )
                session.add(cloned_record)
            session.flush()
            transaction_declared_file_record.TransactionDeclaredFileRecord.rename_repo(
                session, old_repo_name, new_repo_name
            )
            transaction_uploaded_file_record.TransactionUploadedFileRecord.rename_repo(
                session, old_repo_name, new_repo_name
            )
            delete_old_statement: sqlalchemy.Delete = sqlalchemy.delete(TransactionRecord).where(
                TransactionRecord.repo_name == old_repo_name
            )
            session.execute(delete_old_statement)
            session.flush()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_repo(session: orm.Session, repo_name: str) -> None:
        # child rows referring to any transaction of the repository go first
        transaction_declared_file_record.TransactionDeclaredFileRecord.delete_by_repo(session, repo_name)
        transaction_uploaded_file_record.TransactionUploadedFileRecord.delete_by_repo(session, repo_name)
        statement: sqlalchemy.Delete = sqlalchemy.delete(TransactionRecord).where(
            TransactionRecord.repo_name == repo_name
        )
        session.execute(statement)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: orm.Mapped[str] = orm.mapped_column(
        "repo", sqlalchemy.ForeignKey(repo_record.RepoRecord.name), primary_key=True
    )
    txn_uuid: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    created_at: orm.Mapped[str]
    added: orm.Mapped[list[dict[str, object]]] = orm.mapped_column(sqlalchemy.JSON)
    removed: orm.Mapped[list[dict[str, object]]] = orm.mapped_column(sqlalchemy.JSON)
    updated: orm.Mapped[list[dict[str, object]]] = orm.mapped_column(sqlalchemy.JSON)
    user: orm.Mapped[str | None]
    reason: orm.Mapped[str | None]

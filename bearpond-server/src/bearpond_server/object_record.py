from collections.abc import Callable
from typing import NamedTuple

import sqlalchemy
from pydantic import BaseModel
from sqlalchemy import orm

from bearpond_protocol import types
from . import base
from . import repo_record

_SQL_CHUNK_SIZE: int = 500


# ======================================================================================================================
class ManifestPageRows(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    files: list[types.FileMetadata]
    next_cursor: str | None


# ======================================================================================================================
class ManifestDiffRows(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    upserted: list[types.FileMetadata]
    removed_paths: list[str]


# ======================================================================================================================
class LiveStorageTotals(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    file_count: int
    byte_count: int


# ======================================================================================================================
class DirectoryPage(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    files: list[types.FileMetadata]
    directories: list[str]
    next_cursor: str | None


# ======================================================================================================================
class ObjectRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "objects"
    __table_args__ = (
        # at most one live row per (repo, path)
        sqlalchemy.Index(
            "objects_live_path",
            "repo",
            "path",
            unique=True,
            sqlite_where=sqlalchemy.text("removed_seq IS NULL"),
            postgresql_where=sqlalchemy.text("removed_seq IS NULL"),
        ),
        sqlalchemy.Index("objects_repo_path", "repo", "path"),
    )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_file_by_path(session: orm.Session, repo_name: str, path: str) -> types.FileMetadata | None:
        statement: sqlalchemy.Select = sqlalchemy.select(ObjectRecord).where(
            ObjectRecord.repo_name == repo_name, ObjectRecord.path == path, ObjectRecord.removed_seq.is_(None)
        )
        record: ObjectRecord | None = session.scalars(statement).first()
        result: types.FileMetadata | None = None
        if record is not None:
            result = types.FileMetadata(path=record.path, sha256=types.Sha256(record.sha256), size=record.size)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_file_by_path_as_of_seq(
        session: orm.Session, repo_name: str, path: str, seq: int | None
    ) -> types.FileMetadata | None:
        result: types.FileMetadata | None
        if seq is None:
            result = ObjectRecord.get_file_by_path(session, repo_name, path)
        else:
            statement: sqlalchemy.Select = sqlalchemy.select(ObjectRecord).where(
                ObjectRecord.repo_name == repo_name,
                ObjectRecord.path == path,
                ObjectRecord.added_seq <= seq,
                sqlalchemy.or_(ObjectRecord.removed_seq.is_(None), ObjectRecord.removed_seq > seq),
            )
            record: ObjectRecord | None = session.scalars(statement).first()
            result = (
                types.FileMetadata(path=record.path, sha256=types.Sha256(record.sha256), size=record.size)
                if record is not None
                else None
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_live_files_for_paths(
        session: orm.Session, repo_name: str, paths: set[str]
    ) -> dict[str, types.FileMetadata]:
        # fetch live metadata only for the paths touched by a transaction, avoiding full-table loads on large repos
        result: dict[str, types.FileMetadata] = {}
        sorted_paths: list[str] = sorted(paths)
        start_index: int = 0
        while start_index < len(sorted_paths):
            chunk: list[str] = sorted_paths[start_index : start_index + _SQL_CHUNK_SIZE]
            statement: sqlalchemy.Select = sqlalchemy.select(ObjectRecord).where(
                ObjectRecord.repo_name == repo_name,
                ObjectRecord.removed_seq.is_(None),
                ObjectRecord.path.in_(chunk),
            )
            for record in session.scalars(statement):
                result[record.path] = types.FileMetadata(
                    path=record.path, sha256=types.Sha256(record.sha256), size=record.size
                )
            start_index += _SQL_CHUNK_SIZE
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_files_for_paths_as_of_seq(
        session: orm.Session, repo_name: str, paths: list[str], seq: int | None
    ) -> dict[str, types.FileMetadata]:
        result: dict[str, types.FileMetadata]
        if seq is None:
            result = ObjectRecord.get_live_files_for_paths(session, repo_name, set(paths))
        else:
            result = {}
            unique_paths: list[str] = sorted(set(paths))
            start_index: int = 0
            while start_index < len(unique_paths):
                chunk: list[str] = unique_paths[start_index : start_index + _SQL_CHUNK_SIZE]
                statement: sqlalchemy.Select = sqlalchemy.select(ObjectRecord).where(
                    ObjectRecord.repo_name == repo_name,
                    ObjectRecord.path.in_(chunk),
                    ObjectRecord.added_seq <= seq,
                    sqlalchemy.or_(ObjectRecord.removed_seq.is_(None), ObjectRecord.removed_seq > seq),
                )
                for record in session.scalars(statement):
                    result[record.path] = types.FileMetadata(
                        path=record.path, sha256=types.Sha256(record.sha256), size=record.size
                    )
                start_index += _SQL_CHUNK_SIZE
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_live_storage_totals(session: orm.Session, repo_name: str) -> LiveStorageTotals:
        # how many files are in the lake now and their combined byte size, computed in the database
        statement: sqlalchemy.Select = sqlalchemy.select(
            sqlalchemy.func.count(), sqlalchemy.func.coalesce(sqlalchemy.func.sum(ObjectRecord.size), 0)
        ).where(ObjectRecord.repo_name == repo_name, ObjectRecord.removed_seq.is_(None))
        row: sqlalchemy.Row | None = session.execute(statement).first()
        file_count: int = int(row[0]) if row is not None else 0
        byte_count: int = int(row[1]) if row is not None else 0
        return LiveStorageTotals(file_count=file_count, byte_count=byte_count)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_live_files_by_path(session: orm.Session, repo_name: str) -> dict[str, types.FileMetadata]:
        # every file that is in the lake now, by path
        statement: sqlalchemy.Select = sqlalchemy.select(ObjectRecord).where(
            ObjectRecord.repo_name == repo_name, ObjectRecord.removed_seq.is_(None)
        )
        result: dict[str, types.FileMetadata] = {}
        for record in session.scalars(statement):
            result[record.path] = types.FileMetadata(
                path=record.path, sha256=types.Sha256(record.sha256), size=record.size
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_files_as_of_seq(session: orm.Session, repo_name: str, seq: int) -> list[types.FileMetadata]:
        # the files that were added at or before the seq and had not been removed by then, by path
        statement: sqlalchemy.Select = (
            sqlalchemy.select(ObjectRecord)
            .where(
                ObjectRecord.repo_name == repo_name,
                ObjectRecord.added_seq <= seq,
                sqlalchemy.or_(ObjectRecord.removed_seq.is_(None), ObjectRecord.removed_seq > seq),
            )
            .order_by(ObjectRecord.path)
        )
        result: list[types.FileMetadata] = []
        for record in session.scalars(statement):
            result.append(types.FileMetadata(path=record.path, sha256=types.Sha256(record.sha256), size=record.size))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_manifest_page_as_of_seq(
        session: orm.Session, repo_name: str, seq: int, limit: int, after_path: str | None = None
    ) -> ManifestPageRows:
        # keyset-paginated snapshot of the lake as of seq, ordered by path
        statement: sqlalchemy.Select = (
            sqlalchemy.select(ObjectRecord)
            .where(
                ObjectRecord.repo_name == repo_name,
                ObjectRecord.added_seq <= seq,
                sqlalchemy.or_(ObjectRecord.removed_seq.is_(None), ObjectRecord.removed_seq > seq),
                ObjectRecord.path > (after_path or ""),
            )
            .order_by(ObjectRecord.path)
            .limit(limit + 1)
        )
        records: list[ObjectRecord] = list(session.scalars(statement))
        is_truncated: bool = len(records) > limit
        page_records: list[ObjectRecord] = records[:limit]
        files: list[types.FileMetadata] = []
        for record in page_records:
            files.append(types.FileMetadata(path=record.path, sha256=types.Sha256(record.sha256), size=record.size))
        next_cursor: str | None = page_records[-1].path if is_truncated and page_records else None
        return ManifestPageRows(files=files, next_cursor=next_cursor)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_manifest_diff(session: orm.Session, repo_name: str, from_seq: int, to_seq: int) -> ManifestDiffRows:
        # compute the net upserted files and net removed paths between from_seq and to_seq via indexed seq predicates
        upserted_statement: sqlalchemy.Select = (
            sqlalchemy.select(ObjectRecord)
            .where(
                ObjectRecord.repo_name == repo_name,
                ObjectRecord.added_seq > from_seq,
                ObjectRecord.added_seq <= to_seq,
                sqlalchemy.or_(ObjectRecord.removed_seq.is_(None), ObjectRecord.removed_seq > to_seq),
            )
            .order_by(ObjectRecord.path)
        )
        upserted: list[types.FileMetadata] = []
        upserted_paths: set[str] = set()
        for record in session.scalars(upserted_statement):
            upserted.append(types.FileMetadata(path=record.path, sha256=types.Sha256(record.sha256), size=record.size))
            upserted_paths.add(record.path)

        removed_statement: sqlalchemy.Select = (
            sqlalchemy.select(ObjectRecord.path)
            .where(
                ObjectRecord.repo_name == repo_name,
                ObjectRecord.added_seq <= from_seq,
                ObjectRecord.removed_seq.is_not(None),
                ObjectRecord.removed_seq > from_seq,
                ObjectRecord.removed_seq <= to_seq,
            )
            .order_by(ObjectRecord.path)
        )
        removed_paths: list[str] = []
        seen_removed: set[str] = set()
        for removed_path in session.scalars(removed_statement):
            if removed_path not in upserted_paths and removed_path not in seen_removed:
                seen_removed.add(removed_path)
                removed_paths.append(removed_path)
        return ManifestDiffRows(upserted=upserted, removed_paths=removed_paths)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_directory_page(
        session: orm.Session, repo_name: str, prefix: str, limit: int, cursor: str | None = None
    ) -> DirectoryPage:
        # S3-style prefix+delimiter ("/") listing over the live mapping: files directly under the prefix, and the
        # distinct immediate subdirectories rolled up in the database (the standard's Contents + CommonPrefixes); files
        # paginate by key (the cursor is the last file's full path from a previous page); directories are returned in
        # full, since they are few by construction
        position: Callable[..., sqlalchemy.ColumnElement] = ObjectRecord._get_position_function(session)
        remainder: sqlalchemy.ColumnElement = sqlalchemy.func.substr(ObjectRecord.path, len(prefix) + 1)
        is_live_under_prefix: list[sqlalchemy.ColumnElement] = [
            ObjectRecord.repo_name == repo_name,
            ObjectRecord.removed_seq.is_(None),
            sqlalchemy.func.substr(ObjectRecord.path, 1, len(prefix)) == prefix,
        ]

        # one row beyond the limit is how we know the page is truncated
        file_statement: sqlalchemy.Select = (
            sqlalchemy.select(ObjectRecord)
            .where(*is_live_under_prefix, position(remainder, "/") == 0, ObjectRecord.path > (cursor or ""))
            .order_by(ObjectRecord.path)
            .limit(limit + 1)
        )
        file_records: list[ObjectRecord] = list(session.scalars(file_statement))
        directory_name: sqlalchemy.ColumnElement = sqlalchemy.func.substr(
            ObjectRecord.path, 1, len(prefix) + position(remainder, "/") - 1
        )
        directory_statement: sqlalchemy.Select = (
            sqlalchemy.select(directory_name)
            .where(*is_live_under_prefix, position(remainder, "/") > 0)
            .distinct()
            .order_by(directory_name)
        )
        directory_names: list[str] = list(session.scalars(directory_statement))

        is_truncated: bool = len(file_records) > limit
        page_records: list[ObjectRecord] = file_records[:limit]
        files: list[types.FileMetadata] = []
        for record in page_records:
            files.append(types.FileMetadata(path=record.path, sha256=types.Sha256(record.sha256), size=record.size))
        return DirectoryPage(
            files=files,
            directories=directory_names,
            next_cursor=page_records[-1].path if is_truncated and page_records else None,
        )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def add_live_file(session: orm.Session, repo_name: str, file: types.FileMetadata, txn_uuid: str, seq: int) -> None:
        ObjectRecord.add_live_files(session, repo_name, [file], txn_uuid, seq)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def add_live_files(
        session: orm.Session, repo_name: str, files: list[types.FileMetadata], txn_uuid: str, seq: int
    ) -> None:
        if files:
            rows: list[dict[str, object]] = []
            for each_file in files:
                rows.append(
                    {
                        "repo_name": repo_name,
                        "path": each_file.path,
                        "sha256": str(each_file.sha256),
                        "size": each_file.size,
                        "added_txn": txn_uuid,
                        "added_seq": seq,
                        "removed_txn": None,
                        "removed_seq": None,
                    }
                )
            start_index: int = 0
            while start_index < len(rows):
                chunk: list[dict[str, object]] = rows[start_index : start_index + _SQL_CHUNK_SIZE]
                session.execute(sqlalchemy.insert(ObjectRecord), chunk)
                start_index += _SQL_CHUNK_SIZE

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def remove_live_file(session: orm.Session, repo_name: str, path: str, txn_uuid: str, seq: int) -> None:
        ObjectRecord.remove_live_files(session, repo_name, [path], txn_uuid, seq)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def remove_live_files(
        session: orm.Session, repo_name: str, paths: list[str], txn_uuid: str, seq: int
    ) -> None:
        # marks the live rows of the given paths as removed by the commit, preserving full historical rows
        if paths:
            start_index: int = 0
            while start_index < len(paths):
                chunk: list[str] = paths[start_index : start_index + _SQL_CHUNK_SIZE]
                session.execute(
                    sqlalchemy.update(ObjectRecord)
                    .where(
                        ObjectRecord.repo_name == repo_name,
                        ObjectRecord.path.in_(chunk),
                        ObjectRecord.removed_seq.is_(None),
                    )
                    .values(removed_txn=txn_uuid, removed_seq=seq)
                )
                start_index += _SQL_CHUNK_SIZE

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def rename_repo(session: orm.Session, old_repo_name: str, new_repo_name: str) -> None:
        statement: sqlalchemy.Update = (
            sqlalchemy.update(ObjectRecord)
            .where(ObjectRecord.repo_name == old_repo_name)
            .values(repo_name=new_repo_name)
        )
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_repo(session: orm.Session, repo_name: str) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(ObjectRecord).where(ObjectRecord.repo_name == repo_name)
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _get_position_function(session: orm.Session) -> Callable[..., sqlalchemy.ColumnElement]:
        # where a text is first found in another, 0 for nowhere, which the databases call different things
        position: Callable[..., sqlalchemy.ColumnElement] = sqlalchemy.func.instr
        if session.get_bind().dialect.name == "postgresql":
            position = sqlalchemy.func.strpos
        return position

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    id: orm.Mapped[int] = orm.mapped_column(primary_key=True, autoincrement=True)
    repo_name: orm.Mapped[str] = orm.mapped_column("repo", sqlalchemy.ForeignKey(repo_record.RepoRecord.name))
    path: orm.Mapped[str]
    sha256: orm.Mapped[str]
    size: orm.Mapped[int]
    added_txn: orm.Mapped[str]
    added_seq: orm.Mapped[int]
    removed_txn: orm.Mapped[str | None]
    removed_seq: orm.Mapped[int | None]

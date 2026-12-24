from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import NamedTuple

from bearpond_protocol import types

STATE_DIR_NAME: str = ".bearpond"
WORKSPACE_DB_NAME: str = "workspace.sqlite"
# only trust cached mtime_ns once a file's modification timestamp is at least 50 ms behind wall-clock time, avoiding
# racy same-tick false-clean hits on fast back-to-back writes
RACY_STAT_THRESHOLD_NS: int = 50_000_000
_SQL_CHUNK_SIZE: int = 500

_SCHEMA_SQL: str = """
CREATE TABLE IF NOT EXISTS workspace_meta (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    server_url TEXT,
    repo_name TEXT,
    has_manifest INTEGER NOT NULL DEFAULT 0,
    current_seq INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    query_json TEXT NOT NULL DEFAULT '[]'
);

INSERT OR IGNORE INTO workspace_meta (singleton_id, has_manifest, current_seq, query_json)
VALUES (1, 0, 0, '[]');

CREATE TABLE IF NOT EXISTS tracked_files (
    path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    is_pulled INTEGER NOT NULL DEFAULT 1,
    disk_mtime_ns INTEGER,
    disk_size INTEGER
);

CREATE TABLE IF NOT EXISTS staged_changes (
    path TEXT PRIMARY KEY,
    action TEXT NOT NULL CHECK (action IN ('add', 'remove', 'update')),
    old_sha256 TEXT,
    old_size INTEGER,
    new_sha256 TEXT,
    new_size INTEGER
);

CREATE TABLE IF NOT EXISTS pending_downloads (
    path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL
);
"""


# ======================================================================================================================
class WorkspaceMetaState(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    server_url: str | None
    repo_name: str | None
    has_manifest: bool
    current_seq: int
    created_at: str | None
    query_groups: list[list[str]]


# ======================================================================================================================
class TrackedFileRow(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    sha256: types.Sha256
    size: int
    is_pulled: bool
    disk_mtime_ns: int | None
    disk_size: int | None


# ======================================================================================================================
class DiskStatUpdate(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    disk_mtime_ns: int
    disk_size: int


# ----------------------------------------------------------------------------------------------------------------------
def capture_safe_disk_stat(rel_path: str, file_path: Path, now_ns: int | None = None) -> DiskStatUpdate | None:
    # record disk mtime_ns and size only when the file exists and its mtime is safely older than the racy threshold
    result: DiskStatUpdate | None = None
    reference_ns: int = now_ns if now_ns is not None else time.time_ns()
    try:
        file_stat: os.stat_result = file_path.stat()
        if reference_ns - file_stat.st_mtime_ns >= RACY_STAT_THRESHOLD_NS:
            result = DiskStatUpdate(
                path=rel_path,
                disk_mtime_ns=file_stat.st_mtime_ns,
                disk_size=file_stat.st_size,
            )
    except OSError:
        result = None
    return result


# ----------------------------------------------------------------------------------------------------------------------
def is_stat_cache_hit(file_stat: os.stat_result, row: TrackedFileRow) -> bool:
    result: bool = False
    if row.disk_mtime_ns is not None and row.disk_size is not None:
        if file_stat.st_size == row.size and file_stat.st_size == row.disk_size:
            result = file_stat.st_mtime_ns == row.disk_mtime_ns
    return result


# ======================================================================================================================
class WorkspaceStore:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _parse_query_groups(raw_json: str) -> list[list[str]]:
        loaded: object = json.loads(raw_json)
        groups: list[list[str]] = []
        if isinstance(loaded, list) and loaded:
            if isinstance(loaded[0], str):
                str_group: list[str] = []
                for item in loaded:
                    str_group.append(str(item))
                groups = [str_group]
            else:
                for raw_group in loaded:
                    if isinstance(raw_group, list):
                        parsed_group: list[str] = []
                        for term in raw_group:
                            parsed_group.append(str(term))
                        groups.append(parsed_group)
        return groups

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, workdir: Path) -> None:
        self.workdir: Path = workdir
        self.db_path: Path = workdir / STATE_DIR_NAME / WORKSPACE_DB_NAME

    # ------------------------------------------------------------------------------------------------------------------
    def exists(self) -> bool:
        return self.db_path.is_file()

    # ------------------------------------------------------------------------------------------------------------------
    def read_meta(self) -> WorkspaceMetaState:
        result: WorkspaceMetaState = WorkspaceMetaState(
            server_url=None,
            repo_name=None,
            has_manifest=False,
            current_seq=0,
            created_at=None,
            query_groups=[],
        )
        if self.db_path.is_file():
            with self._connect_read() as connection:
                row: tuple[object, ...] | None = connection.execute(
                    "SELECT server_url, repo_name, has_manifest, current_seq, created_at, query_json "
                    "FROM workspace_meta WHERE singleton_id = 1"
                ).fetchone()
                if row is not None:
                    result = WorkspaceMetaState(
                        server_url=str(row[0]) if row[0] is not None else None,
                        repo_name=str(row[1]) if row[1] is not None else None,
                        has_manifest=bool(row[2]),
                        current_seq=int(str(row[3])),
                        created_at=str(row[4]) if row[4] is not None else None,
                        query_groups=self._parse_query_groups(str(row[5])),
                    )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def read_tracked_manifest(self) -> types.Manifest | None:
        result: types.Manifest | None = None
        if self.db_path.is_file():
            with self._connect_read() as connection:
                meta_row: tuple[object, ...] | None = connection.execute(
                    "SELECT has_manifest, current_seq, created_at FROM workspace_meta WHERE singleton_id = 1"
                ).fetchone()
                if meta_row is not None and bool(meta_row[0]):
                    files: list[types.FileMetadata] = []
                    cursor: sqlite3.Cursor = connection.execute(
                        "SELECT path, sha256, size FROM tracked_files ORDER BY path"
                    )
                    for row in cursor:
                        files.append(
                            types.FileMetadata(
                                path=str(row[0]),
                                sha256=types.Sha256(str(row[1])),
                                size=int(row[2]),
                            )
                        )
                    result = types.Manifest(
                        seq=int(str(meta_row[1])),
                        created_at=str(meta_row[2]) if meta_row[2] is not None else None,
                        files=files,
                    )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def read_tracked_rows_by_path(self) -> dict[str, TrackedFileRow]:
        result: dict[str, TrackedFileRow] = {}
        if self.db_path.is_file():
            with self._connect_read() as connection:
                cursor: sqlite3.Cursor = connection.execute(
                    "SELECT path, sha256, size, is_pulled, disk_mtime_ns, disk_size FROM tracked_files ORDER BY path"
                )
                for row in cursor:
                    path_str: str = str(row[0])
                    result[path_str] = TrackedFileRow(
                        path=path_str,
                        sha256=types.Sha256(str(row[1])),
                        size=int(row[2]),
                        is_pulled=bool(row[3]),
                        disk_mtime_ns=int(row[4]) if row[4] is not None else None,
                        disk_size=int(row[5]) if row[5] is not None else None,
                    )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def read_tracked_rows_for_paths(self, paths: set[str]) -> dict[str, TrackedFileRow]:
        result: dict[str, TrackedFileRow] = {}
        if paths and self.db_path.is_file():
            sorted_paths: list[str] = sorted(paths)
            with self._connect_read() as connection:
                start_index: int = 0
                while start_index < len(sorted_paths):
                    chunk: list[str] = sorted_paths[start_index : start_index + _SQL_CHUNK_SIZE]
                    placeholders: str = ",".join(["?"] * len(chunk))
                    cursor: sqlite3.Cursor = connection.execute(
                        f"SELECT path, sha256, size, is_pulled, disk_mtime_ns, disk_size "
                        f"FROM tracked_files WHERE path IN ({placeholders})",
                        chunk,
                    )
                    for row in cursor:
                        path_str: str = str(row[0])
                        result[path_str] = TrackedFileRow(
                            path=path_str,
                            sha256=types.Sha256(str(row[1])),
                            size=int(row[2]),
                            is_pulled=bool(row[3]),
                            disk_mtime_ns=int(row[4]) if row[4] is not None else None,
                            disk_size=int(row[5]) if row[5] is not None else None,
                        )
                    start_index += _SQL_CHUNK_SIZE
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def read_pulled_paths(self) -> set[str]:
        result: set[str] = set()
        if self.db_path.is_file():
            with self._connect_read() as connection:
                cursor: sqlite3.Cursor = connection.execute("SELECT path FROM tracked_files WHERE is_pulled = 1")
                for row in cursor:
                    result.add(str(row[0]))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def read_staged_manifest(self) -> types.TransactionManifest:
        added: list[types.FileMetadata] = []
        removed: list[types.FileMetadata] = []
        updated: list[types.UpdatedFileMetadata] = []
        if self.db_path.is_file():
            with self._connect_read() as connection:
                cursor: sqlite3.Cursor = connection.execute(
                    "SELECT path, action, old_sha256, old_size, new_sha256, new_size "
                    "FROM staged_changes ORDER BY path"
                )
                for row in cursor:
                    path_str: str = str(row[0])
                    action: str = str(row[1])
                    if action == "add":
                        added.append(
                            types.FileMetadata(
                                path=path_str,
                                sha256=types.Sha256(str(row[4])),
                                size=int(row[5]),
                            )
                        )
                    elif action == "remove":
                        removed.append(
                            types.FileMetadata(
                                path=path_str,
                                sha256=types.Sha256(str(row[2])),
                                size=int(row[3]),
                            )
                        )
                    elif action == "update":
                        updated.append(
                            types.UpdatedFileMetadata(
                                path=path_str,
                                old_sha256=types.Sha256(str(row[2])),
                                old_size=int(row[3]),
                                new_sha256=types.Sha256(str(row[4])),
                                new_size=int(row[5]),
                            )
                        )
        return types.TransactionManifest(added=added, removed=removed, updated=updated)

    # ------------------------------------------------------------------------------------------------------------------
    def has_staged_changes(self) -> bool:
        result: bool = False
        if self.db_path.is_file():
            with self._connect_read() as connection:
                row: tuple[object, ...] | None = connection.execute(
                    "SELECT 1 FROM staged_changes LIMIT 1"
                ).fetchone()
                result = row is not None
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def read_pending_downloads(self) -> dict[str, types.FileMetadata]:
        result: dict[str, types.FileMetadata] = {}
        if self.db_path.is_file():
            with self._connect_read() as connection:
                cursor: sqlite3.Cursor = connection.execute(
                    "SELECT path, sha256, size FROM pending_downloads ORDER BY path"
                )
                for row in cursor:
                    path_str: str = str(row[0])
                    result[path_str] = types.FileMetadata(
                        path=path_str,
                        sha256=types.Sha256(str(row[1])),
                        size=int(row[2]),
                    )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def count_pending_downloads(self) -> int:
        result: int = 0
        if self.db_path.is_file():
            with self._connect_read() as connection:
                row: tuple[object, ...] | None = connection.execute(
                    "SELECT COUNT(*) FROM pending_downloads"
                ).fetchone()
                if row is not None:
                    result = int(str(row[0]))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def save_remote_config(self, server_url: str, repo_name: str) -> None:
        with self._connect_write() as connection:
            connection.execute(
                "UPDATE workspace_meta SET server_url = ?, repo_name = ? WHERE singleton_id = 1",
                (server_url, repo_name),
            )

    # ------------------------------------------------------------------------------------------------------------------
    def save_query(self, query_groups: list[list[str]]) -> None:
        with self._connect_write() as connection:
            connection.execute(
                "UPDATE workspace_meta SET query_json = ? WHERE singleton_id = 1",
                (json.dumps(query_groups),),
            )

    # ------------------------------------------------------------------------------------------------------------------
    def replace_tracked_snapshot(
        self,
        seq: int,
        created_at: str | None,
        files: list[types.FileMetadata],
        pulled_paths: set[str],
        stat_by_path: dict[str, DiskStatUpdate],
        query_groups: list[list[str]] | None = None,
    ) -> None:
        # atomically replace the workspace's tracked snapshot at seq and clear any completed pull overlay
        rows_to_insert: list[tuple[str, str, int, int, int | None, int | None]] = []
        for each_file in files:
            stat_entry: DiskStatUpdate | None = stat_by_path.get(each_file.path)
            is_pulled_int: int = 1 if each_file.path in pulled_paths else 0
            mtime_val: int | None = stat_entry.disk_mtime_ns if stat_entry is not None else None
            size_val: int | None = stat_entry.disk_size if stat_entry is not None else None
            rows_to_insert.append(
                (each_file.path, str(each_file.sha256), each_file.size, is_pulled_int, mtime_val, size_val)
            )

        with self._connect_write() as connection:
            connection.execute("DELETE FROM tracked_files")
            if rows_to_insert:
                connection.executemany(
                    "INSERT INTO tracked_files (path, sha256, size, is_pulled, disk_mtime_ns, disk_size) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    rows_to_insert,
                )
            if query_groups is not None:
                connection.execute(
                    "UPDATE workspace_meta SET has_manifest = 1, current_seq = ?, created_at = ?, query_json = ? "
                    "WHERE singleton_id = 1",
                    (seq, created_at, json.dumps(query_groups)),
                )
            else:
                connection.execute(
                    "UPDATE workspace_meta SET has_manifest = 1, current_seq = ?, created_at = ? "
                    "WHERE singleton_id = 1",
                    (seq, created_at),
                )
            connection.execute("DELETE FROM pending_downloads")

    # ------------------------------------------------------------------------------------------------------------------
    def apply_manifest_diff(
        self,
        to_seq: int,
        created_at: str | None,
        upserted: list[types.FileMetadata],
        removed_paths: list[str],
        newly_pulled_paths: set[str],
        stat_by_path: dict[str, DiskStatUpdate],
        query_groups: list[list[str]] | None = None,
        clear_staged: bool = False,
    ) -> None:
        # apply an incremental server diff in place without touching unchanged tracked rows or their stat cache
        with self._connect_write() as connection:
            if removed_paths:
                start_index: int = 0
                while start_index < len(removed_paths):
                    chunk: list[str] = removed_paths[start_index : start_index + _SQL_CHUNK_SIZE]
                    placeholders: str = ",".join(["?"] * len(chunk))
                    connection.execute(f"DELETE FROM tracked_files WHERE path IN ({placeholders})", chunk)
                    start_index += _SQL_CHUNK_SIZE

            if upserted:
                upsert_rows: list[tuple[str, str, int, int, int | None, int | None]] = []
                for each_file in upserted:
                    stat_entry: DiskStatUpdate | None = stat_by_path.get(each_file.path)
                    is_pulled_int: int = 1 if each_file.path in newly_pulled_paths else 0
                    mtime_val: int | None = stat_entry.disk_mtime_ns if stat_entry is not None else None
                    size_val: int | None = stat_entry.disk_size if stat_entry is not None else None
                    upsert_rows.append(
                        (each_file.path, str(each_file.sha256), each_file.size, is_pulled_int, mtime_val, size_val)
                    )
                connection.executemany(
                    "INSERT INTO tracked_files (path, sha256, size, is_pulled, disk_mtime_ns, disk_size) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(path) DO UPDATE SET "
                    "sha256 = excluded.sha256, "
                    "size = excluded.size, "
                    "is_pulled = CASE WHEN excluded.is_pulled = 1 THEN 1 ELSE tracked_files.is_pulled END, "
                    "disk_mtime_ns = COALESCE(excluded.disk_mtime_ns, "
                    "CASE WHEN tracked_files.sha256 = excluded.sha256 THEN tracked_files.disk_mtime_ns ELSE NULL END), "
                    "disk_size = COALESCE(excluded.disk_size, "
                    "CASE WHEN tracked_files.sha256 = excluded.sha256 THEN tracked_files.disk_size ELSE NULL END)",
                    upsert_rows,
                )

            if newly_pulled_paths:
                pulled_list: list[str] = sorted(newly_pulled_paths)
                p_index: int = 0
                while p_index < len(pulled_list):
                    p_chunk: list[str] = pulled_list[p_index : p_index + _SQL_CHUNK_SIZE]
                    pulled_placeholders: str = ",".join(["?"] * len(p_chunk))
                    connection.execute(
                        f"UPDATE tracked_files SET is_pulled = 1 WHERE path IN ({pulled_placeholders})",
                        p_chunk,
                    )
                    p_index += _SQL_CHUNK_SIZE

            if stat_by_path:
                stat_rows: list[tuple[int, int, str]] = []
                for stat_item in stat_by_path.values():
                    stat_rows.append((stat_item.disk_mtime_ns, stat_item.disk_size, stat_item.path))
                connection.executemany(
                    "UPDATE tracked_files SET disk_mtime_ns = ?, disk_size = ? WHERE path = ?",
                    stat_rows,
                )

            if query_groups is not None:
                connection.execute(
                    "UPDATE workspace_meta SET has_manifest = 1, current_seq = ?, created_at = ?, query_json = ? "
                    "WHERE singleton_id = 1",
                    (to_seq, created_at, json.dumps(query_groups)),
                )
            else:
                connection.execute(
                    "UPDATE workspace_meta SET has_manifest = 1, current_seq = ?, created_at = ? "
                    "WHERE singleton_id = 1",
                    (to_seq, created_at),
                )
            connection.execute("DELETE FROM pending_downloads")
            if clear_staged:
                connection.execute("DELETE FROM staged_changes")

    # ------------------------------------------------------------------------------------------------------------------
    def update_disk_stats(self, updates: list[DiskStatUpdate]) -> None:
        if updates and self.db_path.is_file():
            rows: list[tuple[int, int, str]] = []
            for item in updates:
                rows.append((item.disk_mtime_ns, item.disk_size, item.path))
            with self._connect_write() as connection:
                connection.executemany(
                    "UPDATE tracked_files SET disk_mtime_ns = ?, disk_size = ? WHERE path = ?",
                    rows,
                )

    # ------------------------------------------------------------------------------------------------------------------
    def save_staged_manifest(self, manifest: types.TransactionManifest) -> None:
        rows: list[tuple[str, str, str | None, int | None, str | None, int | None]] = []
        for added_file in manifest.added:
            rows.append((added_file.path, "add", None, None, str(added_file.sha256), added_file.size))
        for removed_file in manifest.removed:
            rows.append((removed_file.path, "remove", str(removed_file.sha256), removed_file.size, None, None))
        for updated_file in manifest.updated:
            rows.append(
                (
                    updated_file.path,
                    "update",
                    str(updated_file.old_sha256),
                    updated_file.old_size,
                    str(updated_file.new_sha256),
                    updated_file.new_size,
                )
            )
        with self._connect_write() as connection:
            connection.execute("DELETE FROM staged_changes")
            if rows:
                connection.executemany(
                    "INSERT INTO staged_changes (path, action, old_sha256, old_size, new_sha256, new_size) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )

    # ------------------------------------------------------------------------------------------------------------------
    def apply_staging_mutations(
        self,
        upserted_added: list[types.FileMetadata],
        upserted_removed: list[types.FileMetadata],
        upserted_updated: list[types.UpdatedFileMetadata],
        cleared_paths: set[str],
    ) -> None:
        rows: list[tuple[str, str, str | None, int | None, str | None, int | None]] = []
        for added_file in upserted_added:
            rows.append((added_file.path, "add", None, None, str(added_file.sha256), added_file.size))
        for removed_file in upserted_removed:
            rows.append((removed_file.path, "remove", str(removed_file.sha256), removed_file.size, None, None))
        for updated_file in upserted_updated:
            rows.append(
                (
                    updated_file.path,
                    "update",
                    str(updated_file.old_sha256),
                    updated_file.old_size,
                    str(updated_file.new_sha256),
                    updated_file.new_size,
                )
            )

        if rows or cleared_paths:
            with self._connect_write() as connection:
                if cleared_paths:
                    cleared_list: list[str] = sorted(cleared_paths)
                    start_index: int = 0
                    while start_index < len(cleared_list):
                        chunk: list[str] = cleared_list[start_index : start_index + _SQL_CHUNK_SIZE]
                        placeholders: str = ",".join(["?"] * len(chunk))
                        connection.execute(f"DELETE FROM staged_changes WHERE path IN ({placeholders})", chunk)
                        start_index += _SQL_CHUNK_SIZE
                if rows:
                    connection.executemany(
                        "INSERT INTO staged_changes (path, action, old_sha256, old_size, new_sha256, new_size) "
                        "VALUES (?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(path) DO UPDATE SET "
                        "action = excluded.action, "
                        "old_sha256 = excluded.old_sha256, "
                        "old_size = excluded.old_size, "
                        "new_sha256 = excluded.new_sha256, "
                        "new_size = excluded.new_size",
                        rows,
                    )

    # ------------------------------------------------------------------------------------------------------------------
    def clear_staged_changes(self) -> None:
        if self.db_path.is_file():
            with self._connect_write() as connection:
                connection.execute("DELETE FROM staged_changes")

    # ------------------------------------------------------------------------------------------------------------------
    def record_pending_downloads(self, completed: list[types.FileMetadata]) -> None:
        if completed:
            rows: list[tuple[str, str, int]] = []
            for item in completed:
                rows.append((item.path, str(item.sha256), item.size))
            with self._connect_write() as connection:
                connection.executemany(
                    "INSERT INTO pending_downloads (path, sha256, size) VALUES (?, ?, ?) "
                    "ON CONFLICT(path) DO UPDATE SET sha256 = excluded.sha256, size = excluded.size",
                    rows,
                )

    # ------------------------------------------------------------------------------------------------------------------
    def clear_pending_downloads(self) -> None:
        if self.db_path.is_file():
            with self._connect_write() as connection:
                connection.execute("DELETE FROM pending_downloads")

    # ------------------------------------------------------------------------------------------------------------------
    @contextmanager
    def _connect_read(self) -> Iterator[sqlite3.Connection]:
        connection: sqlite3.Connection = sqlite3.connect(self.db_path)
        try:
            yield connection
        finally:
            connection.close()

    # ------------------------------------------------------------------------------------------------------------------
    @contextmanager
    def _connect_write(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        needs_init: bool = not self.db_path.is_file() or self.db_path.stat().st_size == 0
        connection: sqlite3.Connection = sqlite3.connect(self.db_path)
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.execute("PRAGMA foreign_keys = ON")
            if needs_init:
                connection.executescript(_SCHEMA_SQL)
            with connection:
                yield connection
        finally:
            connection.close()

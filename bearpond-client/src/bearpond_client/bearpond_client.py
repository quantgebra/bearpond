from collections.abc import Iterator
import os
from pathlib import Path
import shutil
import time
from typing import NamedTuple, Optional

from pydantic import BaseModel

from bearpond_protocol import types
from . import server_client
from . import workspace_store

STATE_DIR_NAME: str = workspace_store.STATE_DIR_NAME
WORKSPACE_DB_NAME: str = workspace_store.WORKSPACE_DB_NAME


# ======================================================================================================================
class FileState(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    sha256: types.Sha256
    size: int


# ======================================================================================================================
class WorkspaceConfig(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    server: str
    repo: str


# ======================================================================================================================
class SubsetQuery(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    groups: list[list[str]]

    # ------------------------------------------------------------------------------------------------------------------
    def matches(self, rel_path: str) -> bool:
        segments: set[str] = set(rel_path.split("/"))
        result: bool = not self.groups
        if self.groups:
            result = False
            for group in self.groups:
                if all(term in segments for term in group):
                    result = True
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def label(self) -> str:
        result: str = "full mirror"
        if self.groups:
            joined_groups: list[str] = []
            for group in self.groups:
                joined_groups.append(" ".join(group))
            result = "query [" + " | ".join(joined_groups) + "]"
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def filter_manifest(self, manifest: types.Manifest) -> dict[str, FileState]:
        result: dict[str, FileState] = {}
        for each_file in manifest.files:
            if self.matches(each_file.path):
                result[each_file.path] = FileState(sha256=each_file.sha256, size=each_file.size)
        return result


# ======================================================================================================================
class WorkspaceStatus(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    workspace_seq: int
    query: SubsetQuery
    pending: list[str]
    staged_added: list[types.FileMetadata]
    staged_removed: list[types.FileMetadata]
    staged_updated: list[types.UpdatedFileMetadata]
    untracked: list[str]
    modified: list[str]
    missing: list[str]


# ----------------------------------------------------------------------------------------------------------------------
def prune_empty_dirs(root: Path, start: Path) -> None:
    # walk start's ancestor chain tip-to-root, removing empty directories without ever escaping root
    resolved_root: Path = root.resolve()
    current: Path = start.resolve().parent
    keep_walking: bool = True
    while keep_walking and current != resolved_root and current.is_relative_to(resolved_root):
        if current.is_dir():
            if any(current.iterdir()):
                keep_walking = False
            else:
                current.rmdir()
                current = current.parent
        else:
            current = current.parent


# ----------------------------------------------------------------------------------------------------------------------
def _iter_visible_files(root: Path) -> Iterator[Path]:
    # walk user files under root, skipping hidden files and hidden directories such as .bearpond/ and .git/
    for path in root.rglob("*"):
        if path.is_file():
            rel_path: Path = path.relative_to(root)
            if not any(part.startswith(".") for part in rel_path.parts):
                yield path


# ----------------------------------------------------------------------------------------------------------------------
def _partition_small_download_batches(items: list[types.FileMetadata]) -> list[list[types.FileMetadata]]:
    batches: list[list[types.FileMetadata]] = []
    current_batch: list[types.FileMetadata] = []
    current_bytes: int = 0
    for item in items:
        would_exceed_count: bool = len(current_batch) >= types.BATCH_MAX_FILES
        would_exceed_bytes: bool = len(current_batch) > 0 and (current_bytes + item.size > types.BATCH_MAX_BYTES)
        if would_exceed_count or would_exceed_bytes:
            batches.append(current_batch)
            current_batch = []
            current_bytes = 0
        current_batch.append(item)
        current_bytes += item.size
    if current_batch:
        batches.append(current_batch)
    return batches


# ======================================================================================================================
class BearpondClient:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @classmethod
    def clone(
        cls,
        server_url: str,
        repo: str,
        target: Path,
        token: str | None = None,
        query: SubsetQuery | None = None,
    ) -> "BearpondClient":
        if target.exists() and any(target.iterdir()):
            raise server_client.BearpondError(f"target directory is not empty: {target}")
        created: bool = not target.exists()
        target.mkdir(parents=True, exist_ok=True)
        client: BearpondClient = cls(target)
        client._store.save_remote_config(server_url, repo)
        try:
            with server_client.ServerClient(server_url, repo, token=token) as server:
                if repo not in server.list_repositories():
                    raise server_client.BearpondError(f"no such repository on {server_url}: {repo}")
                client.pull(server, query=query)
        except Exception:
            if created:
                shutil.rmtree(target)
            raise
        return client

    # ------------------------------------------------------------------------------------------------------------------
    @classmethod
    def discover(cls, start: Path) -> "BearpondClient":
        current: Path = start.resolve()
        result: Optional[BearpondClient] = None
        while result is None:
            if (current / STATE_DIR_NAME).is_dir():
                result = cls(current)
            elif current.parent == current:
                raise server_client.BearpondError(f"not a bearpond workspace (no {STATE_DIR_NAME} found above {start})")
            else:
                current = current.parent
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, workdir: Path) -> None:
        self.workdir: Path = workdir
        self._store: workspace_store.WorkspaceStore = workspace_store.WorkspaceStore(workdir)

    # ------------------------------------------------------------------------------------------------------------------
    def get_server_url(self) -> str:
        return self._load_config().server

    # ------------------------------------------------------------------------------------------------------------------
    def get_repo_name(self) -> str:
        return self._load_config().repo

    # ------------------------------------------------------------------------------------------------------------------
    def get_remote(self) -> WorkspaceConfig:
        return self._load_config()

    # ------------------------------------------------------------------------------------------------------------------
    def set_remote(
        self,
        server_url: str,
        repo: str,
        server: server_client.ServerClient | None = None,
    ) -> WorkspaceConfig:
        cleaned_server: str = server_url.strip().rstrip("/")
        if cleaned_server.endswith("/repos"):
            cleaned_server = cleaned_server[: -len("/repos")]
        cleaned_repo: str = repo.strip().strip("/")
        if not cleaned_server:
            raise server_client.BearpondError("server URL must not be empty")
        if not cleaned_repo or "/" in cleaned_repo:
            raise server_client.BearpondError(f"invalid repository name: {repo}")

        # require an initialized workspace so updating a remote never silently creates an empty state database
        self._load_config()

        if server is not None:
            if cleaned_repo not in server.list_repositories():
                raise server_client.BearpondError(f"no such repository on {cleaned_server}: {cleaned_repo}")

        self._store.save_remote_config(cleaned_server, cleaned_repo)
        return WorkspaceConfig(server=cleaned_server, repo=cleaned_repo)

    # ------------------------------------------------------------------------------------------------------------------
    def connect(self, token: str | None = None) -> server_client.ServerClient:
        config: WorkspaceConfig = self._load_config()
        return server_client.ServerClient(config.server, config.repo, token=token)

    # ------------------------------------------------------------------------------------------------------------------
    def status(self) -> WorkspaceStatus:
        meta: workspace_store.WorkspaceMetaState = self._store.read_meta()
        seq: int = meta.current_seq if meta.has_manifest else 0
        query: SubsetQuery = SubsetQuery(groups=meta.query_groups)
        tracked_rows: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_by_path()
        staged_manifest: types.TransactionManifest = self._store.read_staged_manifest()
        pending_downloads: dict[str, types.FileMetadata] = self._store.read_pending_downloads()

        accounted_paths: set[str] = set(pending_downloads.keys())
        for added_file in staged_manifest.added:
            accounted_paths.add(added_file.path)
        for removed_file in staged_manifest.removed:
            accounted_paths.add(removed_file.path)
        for updated_file in staged_manifest.updated:
            accounted_paths.add(updated_file.path)

        untracked_paths: list[str] = []
        modified_paths: list[str] = []
        seen_disk_paths: set[str] = set()
        stat_updates: list[workspace_store.DiskStatUpdate] = []
        now_ns: int = time.time_ns()

        if self.workdir.exists():
            for disk_path in sorted(_iter_visible_files(self.workdir)):
                rel_path: str = disk_path.relative_to(self.workdir).as_posix()
                seen_disk_paths.add(rel_path)

                if rel_path in tracked_rows:
                    row: workspace_store.TrackedFileRow = tracked_rows[rel_path]
                    file_stat: os.stat_result = disk_path.stat()
                    if file_stat.st_size != row.size:
                        if rel_path not in accounted_paths:
                            modified_paths.append(rel_path)
                    elif not workspace_store.is_stat_cache_hit(file_stat, row):
                        hashed: server_client.HashAndSize = server_client.hash_and_size(disk_path)
                        if hashed.sha256 == row.sha256:
                            if now_ns - file_stat.st_mtime_ns >= workspace_store.RACY_STAT_THRESHOLD_NS:
                                stat_updates.append(
                                    workspace_store.DiskStatUpdate(
                                        path=rel_path,
                                        disk_mtime_ns=file_stat.st_mtime_ns,
                                        disk_size=file_stat.st_size,
                                    )
                                )
                        elif rel_path not in accounted_paths:
                            modified_paths.append(rel_path)
                elif rel_path not in accounted_paths:
                    untracked_paths.append(rel_path)

        if stat_updates:
            self._store.update_disk_stats(stat_updates)

        missing_paths: list[str] = []
        for rel_path in tracked_rows:
            if rel_path not in seen_disk_paths:
                if not (self.workdir / rel_path).is_file():
                    if rel_path not in accounted_paths:
                        missing_paths.append(rel_path)

        return WorkspaceStatus(
            workspace_seq=seq,
            query=query,
            pending=sorted(pending_downloads.keys()),
            staged_added=staged_manifest.added,
            staged_removed=staged_manifest.removed,
            staged_updated=staged_manifest.updated,
            untracked=untracked_paths,
            modified=modified_paths,
            missing=missing_paths,
        )

    # ------------------------------------------------------------------------------------------------------------------
    def has_staged_changes(self) -> bool:
        self._require_no_pending_pull()
        return self._store.has_staged_changes()

    # ------------------------------------------------------------------------------------------------------------------
    def stage_all(self, targets: list[Path] | None = None) -> types.TransactionManifest:
        self._require_no_pending_pull()
        resolved_workdir: Path = self.workdir.resolve()
        tracked_rows: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_by_path()
        staged_manifest: types.TransactionManifest = self._store.read_staged_manifest()

        staged_added_dict: dict[str, types.FileMetadata] = {}
        for added_file in staged_manifest.added:
            staged_added_dict[added_file.path] = added_file
        staged_removed_dict: dict[str, types.FileMetadata] = {}
        for removed_file in staged_manifest.removed:
            staged_removed_dict[removed_file.path] = removed_file
        staged_updated_dict: dict[str, types.UpdatedFileMetadata] = {}
        for updated_file in staged_manifest.updated:
            staged_updated_dict[updated_file.path] = updated_file

        known_rel_paths: set[str] = (
            set(tracked_rows.keys())
            | set(staged_added_dict.keys())
            | set(staged_removed_dict.keys())
            | set(staged_updated_dict.keys())
        )
        prefixes: list[str] | None = self._resolve_stage_prefixes(resolved_workdir, targets, known_rel_paths)
        disk_files: dict[str, Path] = self._collect_visible_disk_files(resolved_workdir, targets, prefixes)

        stat_updates: list[workspace_store.DiskStatUpdate] = []
        now_ns: int = time.time_ns()

        for rel_path, disk_path in sorted(disk_files.items()):
            if rel_path in tracked_rows:
                row: workspace_store.TrackedFileRow = tracked_rows[rel_path]
                file_stat: os.stat_result = disk_path.stat()
                if workspace_store.is_stat_cache_hit(file_stat, row):
                    staged_removed_dict.pop(rel_path, None)
                    staged_updated_dict.pop(rel_path, None)
                else:
                    hashed: server_client.HashAndSize = server_client.hash_and_size(disk_path)
                    if hashed.sha256 == row.sha256:
                        staged_removed_dict.pop(rel_path, None)
                        staged_updated_dict.pop(rel_path, None)
                        if now_ns - file_stat.st_mtime_ns >= workspace_store.RACY_STAT_THRESHOLD_NS:
                            stat_updates.append(
                                workspace_store.DiskStatUpdate(
                                    path=rel_path,
                                    disk_mtime_ns=file_stat.st_mtime_ns,
                                    disk_size=file_stat.st_size,
                                )
                            )
                    else:
                        staged_added_dict.pop(rel_path, None)
                        staged_removed_dict.pop(rel_path, None)
                        staged_updated_dict[rel_path] = types.UpdatedFileMetadata(
                            path=rel_path,
                            old_sha256=row.sha256,
                            old_size=row.size,
                            new_sha256=hashed.sha256,
                            new_size=hashed.size,
                        )
            else:
                untracked_hashed: server_client.HashAndSize = server_client.hash_and_size(disk_path)
                staged_removed_dict.pop(rel_path, None)
                staged_updated_dict.pop(rel_path, None)
                staged_added_dict[rel_path] = types.FileMetadata(
                    path=rel_path, sha256=untracked_hashed.sha256, size=untracked_hashed.size
                )

        for rel_path, row in sorted(tracked_rows.items()):
            if self._matches_stage_prefixes(rel_path, prefixes) and rel_path not in disk_files:
                staged_added_dict.pop(rel_path, None)
                staged_updated_dict.pop(rel_path, None)
                staged_removed_dict[rel_path] = types.FileMetadata(path=rel_path, sha256=row.sha256, size=row.size)

        for rel_path in list(staged_added_dict.keys()):
            if self._matches_stage_prefixes(rel_path, prefixes) and rel_path not in disk_files:
                del staged_added_dict[rel_path]

        if stat_updates:
            self._store.update_disk_stats(stat_updates)

        result: types.TransactionManifest = types.TransactionManifest(
            added=list(staged_added_dict.values()),
            removed=list(staged_removed_dict.values()),
            updated=list(staged_updated_dict.values()),
        )
        self._store.save_staged_manifest(result)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def add(self, targets: list[Path]) -> list[types.FileMetadata]:
        self._require_no_pending_pull()
        resolved_workdir: Path = self.workdir.resolve()

        resolved_paths: list[Path] = []
        for target in targets:
            resolved_target: Path = target.resolve()
            if resolved_target.is_dir():
                resolved_paths.extend(sorted(_iter_visible_files(resolved_target)))
            elif resolved_target.is_file():
                resolved_paths.append(resolved_target)
            else:
                raise server_client.BearpondError(f"no such file or directory: {resolved_target}")

        rel_to_local: list[tuple[str, Path]] = []
        target_rel_paths: set[str] = set()
        for local_path in resolved_paths:
            try:
                rel_path: str = local_path.relative_to(resolved_workdir).as_posix()
            except ValueError as error:
                raise server_client.BearpondError(f"path is outside the working directory: {local_path}") from error
            rel_to_local.append((rel_path, local_path))
            target_rel_paths.add(rel_path)

        # query only the target paths in workspace.sqlite rather than loading the entire tracked file table
        tracked_subset: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_for_paths(
            target_rel_paths
        )

        upserted_added: dict[str, types.FileMetadata] = {}
        upserted_updated: dict[str, types.UpdatedFileMetadata] = {}
        cleared_paths: set[str] = set()
        result_list: list[types.FileMetadata] = []

        for rel_path, local_path in rel_to_local:
            hashed: server_client.HashAndSize = server_client.hash_and_size(local_path)
            entry: types.FileMetadata = types.FileMetadata(path=rel_path, sha256=hashed.sha256, size=hashed.size)
            if rel_path in tracked_subset:
                tracked_row: workspace_store.TrackedFileRow = tracked_subset[rel_path]
                if tracked_row.sha256 == hashed.sha256:
                    upserted_added.pop(rel_path, None)
                    upserted_updated.pop(rel_path, None)
                    cleared_paths.add(rel_path)
                else:
                    cleared_paths.discard(rel_path)
                    upserted_added.pop(rel_path, None)
                    upserted_updated[rel_path] = types.UpdatedFileMetadata(
                        path=rel_path,
                        old_sha256=tracked_row.sha256,
                        old_size=tracked_row.size,
                        new_sha256=hashed.sha256,
                        new_size=hashed.size,
                    )
                    result_list.append(entry)
            else:
                cleared_paths.discard(rel_path)
                upserted_updated.pop(rel_path, None)
                upserted_added[rel_path] = entry
                result_list.append(entry)

        self._store.apply_staging_mutations(
            upserted_added=list(upserted_added.values()),
            upserted_removed=[],
            upserted_updated=list(upserted_updated.values()),
            cleared_paths=cleared_paths,
        )
        return result_list

    # ------------------------------------------------------------------------------------------------------------------
    def rm(self, targets: list[Path]) -> types.TransactionManifest:
        self._require_no_pending_pull()
        resolved_workdir: Path = self.workdir.resolve()

        rel_paths: list[str] = []
        for target in targets:
            resolved_target: Path = target.resolve()
            try:
                rel_path: str = resolved_target.relative_to(resolved_workdir).as_posix()
            except ValueError as error:
                raise server_client.BearpondError(
                    f"path is outside the working directory: {resolved_target}"
                ) from error
            rel_paths.append(rel_path)

        tracked_subset: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_for_paths(
            set(rel_paths)
        )
        staged_manifest: types.TransactionManifest = self._store.read_staged_manifest()
        staged_added_paths: set[str] = set()
        for added_file in staged_manifest.added:
            staged_added_paths.add(added_file.path)
        staged_updated_paths: set[str] = set()
        for updated_file in staged_manifest.updated:
            staged_updated_paths.add(updated_file.path)

        upserted_removed: dict[str, types.FileMetadata] = {}
        cleared_paths: set[str] = set()
        for rel_path in rel_paths:
            if rel_path in tracked_subset:
                observed: workspace_store.TrackedFileRow = tracked_subset[rel_path]
                cleared_paths.discard(rel_path)
                upserted_removed[rel_path] = types.FileMetadata(
                    path=rel_path, sha256=observed.sha256, size=observed.size
                )
                staged_added_paths.discard(rel_path)
                staged_updated_paths.discard(rel_path)
            elif rel_path in staged_added_paths:
                staged_added_paths.discard(rel_path)
                upserted_removed.pop(rel_path, None)
                cleared_paths.add(rel_path)
            elif rel_path in staged_updated_paths:
                staged_updated_paths.discard(rel_path)
                upserted_removed.pop(rel_path, None)
                cleared_paths.add(rel_path)
            else:
                raise server_client.BearpondError(f"not tracked by the workspace: {rel_path}")

        self._store.apply_staging_mutations(
            upserted_added=[],
            upserted_removed=list(upserted_removed.values()),
            upserted_updated=[],
            cleared_paths=cleared_paths,
        )
        return self._store.read_staged_manifest()

    # ------------------------------------------------------------------------------------------------------------------
    def commit(self, server: server_client.ServerClient, message: str | None = None) -> types.CommitResponse:
        self._require_no_pending_pull()
        manifest: types.TransactionManifest = self._store.read_staged_manifest()
        if not manifest.added and not manifest.removed and not manifest.updated:
            raise server_client.BearpondError("nothing staged to commit — stage files with `bearpond add` first")

        # re-hash every staged file on disk to reject any modification since add
        files: dict[str, Path] = {}
        staged_by_path: dict[str, types.FileMetadata] = {}
        for added_file in manifest.added:
            files[added_file.path] = self.workdir / added_file.path
            staged_by_path[added_file.path] = added_file
        for updated_file in manifest.updated:
            files[updated_file.path] = self.workdir / updated_file.path
            staged_by_path[updated_file.path] = types.FileMetadata(
                path=updated_file.path, sha256=updated_file.new_sha256, size=updated_file.new_size
            )

        for rel_path, local_path in files.items():
            if not local_path.is_file():
                raise server_client.BearpondError(f"staged file is missing: {rel_path} (re-stage with `bearpond add`)")

        current_declarations: list[types.FileMetadata] = server_client.ServerClient.declare_files(files)
        drifted: list[str] = []
        for declared_file in current_declarations:
            if staged_by_path[declared_file.path].sha256 != declared_file.sha256:
                drifted.append(declared_file.path)
        if drifted:
            raise server_client.BearpondError(f"modified since staged — re-stage with `bearpond add`: {drifted}")

        txn_uuid: types.TxnUuid = server.begin_transaction(manifest.model_copy(update={"reason": message}))
        result: types.CommitResponse
        try:
            server.upload_files(txn_uuid, files)
            result = server.commit(txn_uuid)
        except Exception:
            try:
                server.abort(txn_uuid)
            except Exception:
                pass
            raise

        # sync workspace.sqlite incrementally from the previous seq rather than re-fetching the entire lake manifest
        meta: workspace_store.WorkspaceMetaState = self._store.read_meta()
        base_seq: int = meta.current_seq if meta.has_manifest else 0
        diff: types.ManifestDiff = server.get_manifest_diff(from_seq=base_seq)
        if diff.to_seq != result.seq:
            raise server_client.BearpondError(
                f"commit reported manifest seq {result.seq} but the server is at seq {diff.to_seq}"
            )

        for removed_item in manifest.removed:
            doomed: Path = self.workdir / removed_item.path
            doomed.unlink(missing_ok=True)
            prune_empty_dirs(self.workdir, doomed)

        active_query: SubsetQuery = SubsetQuery(groups=meta.query_groups)
        filtered_upserted: list[types.FileMetadata] = []
        for upserted_file in diff.upserted:
            if active_query.matches(upserted_file.path):
                filtered_upserted.append(upserted_file)
        filtered_removed: list[str] = []
        for removed_path in diff.removed_paths:
            if active_query.matches(removed_path):
                filtered_removed.append(removed_path)

        committed_paths: set[str] = set()
        stat_by_path: dict[str, workspace_store.DiskStatUpdate] = {}
        now_ns: int = time.time_ns()
        for rel_path, local_path in files.items():
            if active_query.matches(rel_path):
                committed_paths.add(rel_path)
                captured_stat: workspace_store.DiskStatUpdate | None = workspace_store.capture_safe_disk_stat(
                    rel_path, local_path, now_ns
                )
                if captured_stat is not None:
                    stat_by_path[rel_path] = captured_stat

        self._store.apply_manifest_diff(
            to_seq=diff.to_seq,
            created_at=diff.created_at,
            upserted=filtered_upserted,
            removed_paths=filtered_removed,
            newly_pulled_paths=committed_paths,
            stat_by_path=stat_by_path,
            clear_staged=True,
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def pull(
        self,
        server: server_client.ServerClient,
        dry_run: bool = False,
        seq: int | None = None,
        query: SubsetQuery | None = None,
    ) -> None:
        meta: workspace_store.WorkspaceMetaState = self._store.read_meta()
        saved_query: SubsetQuery = SubsetQuery(groups=meta.query_groups)
        effective_query: SubsetQuery = query if query is not None else saved_query
        if seq is not None or (query is not None and query != saved_query):
            self._require_no_pending_pull()
            self._require_no_staged_changes()

        self.workdir.mkdir(parents=True, exist_ok=True)
        pending_map: dict[str, types.FileMetadata] = self._store.read_pending_downloads()

        can_use_incremental_diff: bool = (
            meta.has_manifest
            and seq is None
            and effective_query == saved_query
            and len(pending_map) == 0
        )
        if can_use_incremental_diff:
            self._pull_incremental(server, meta, effective_query, dry_run)
        else:
            self._pull_full_snapshot(server, effective_query, pending_map, seq, dry_run)

    # ------------------------------------------------------------------------------------------------------------------
    def _load_config(self) -> WorkspaceConfig:
        meta: workspace_store.WorkspaceMetaState = self._store.read_meta()
        if meta.server_url is None or meta.repo_name is None:
            raise server_client.BearpondError(
                f"workspace has no remote configured ({self._store.db_path} has no remote — "
                f"was it created with `bearpond clone`?)"
            )
        return WorkspaceConfig(server=meta.server_url, repo=meta.repo_name)

    # ------------------------------------------------------------------------------------------------------------------
    def _tracked_manifest(self) -> types.Manifest | None:
        return self._store.read_tracked_manifest()

    # ------------------------------------------------------------------------------------------------------------------
    def _tracked_files(self) -> dict[str, FileState]:
        rows: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_by_path()
        result: dict[str, FileState] = {}
        for rel_path, row in rows.items():
            result[rel_path] = FileState(sha256=row.sha256, size=row.size)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _require_no_pending_pull(self) -> None:
        pending_count: int = self._store.count_pending_downloads()
        if pending_count > 0:
            raise server_client.BearpondError(
                f"workspace has an interrupted pull ({pending_count} file(s) pending) — "
                f"run `bearpond pull` to finish it"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def _require_no_staged_changes(self) -> None:
        if self._store.has_staged_changes():
            raise server_client.BearpondError(
                "workspace has staged changes — commit or reset them before switching the manifest or query"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def _resolve_stage_prefixes(
        self, resolved_workdir: Path, targets: list[Path] | None, known_rel_paths: set[str]
    ) -> list[str] | None:
        prefixes: list[str] | None = None
        if targets:
            collected_prefixes: list[str] = []
            includes_root: bool = False
            for target_path in targets:
                resolved_target: Path = target_path.resolve()
                if resolved_target.is_relative_to(resolved_workdir):
                    rel_target: Path = resolved_target.relative_to(resolved_workdir)
                    if rel_target == Path("."):
                        includes_root = True
                    elif any(part.startswith(".") for part in rel_target.parts):
                        raise server_client.BearpondError(f"cannot stage hidden path: {resolved_target}")
                    else:
                        prefix: str = rel_target.as_posix()
                        has_known_match: bool = any(
                            known_path == prefix or known_path.startswith(f"{prefix}/")
                            for known_path in known_rel_paths
                        )
                        if resolved_target.exists() or has_known_match:
                            collected_prefixes.append(prefix)
                        else:
                            raise server_client.BearpondError(f"no such file or directory: {resolved_target}")
                else:
                    raise server_client.BearpondError(f"path is outside the working directory: {resolved_target}")
            if not includes_root:
                prefixes = collected_prefixes
        return prefixes

    # ------------------------------------------------------------------------------------------------------------------
    def _collect_visible_disk_files(
        self, resolved_workdir: Path, targets: list[Path] | None, prefixes: list[str] | None
    ) -> dict[str, Path]:
        disk_files: dict[str, Path] = {}
        if prefixes is None:
            if resolved_workdir.exists():
                for visible_path in sorted(_iter_visible_files(resolved_workdir)):
                    rel_path: str = visible_path.relative_to(resolved_workdir).as_posix()
                    disk_files[rel_path] = visible_path
        elif targets:
            for target_path in targets:
                resolved_target: Path = target_path.resolve()
                if resolved_target.is_dir():
                    for visible_path in sorted(_iter_visible_files(resolved_target)):
                        rel_path = visible_path.relative_to(resolved_workdir).as_posix()
                        disk_files[rel_path] = visible_path
                elif resolved_target.is_file():
                    rel_path = resolved_target.relative_to(resolved_workdir).as_posix()
                    disk_files[rel_path] = resolved_target
        return disk_files

    # ------------------------------------------------------------------------------------------------------------------
    def _matches_stage_prefixes(self, rel_path: str, prefixes: list[str] | None) -> bool:
        result: bool = True
        if prefixes is not None:
            result = any(rel_path == prefix or rel_path.startswith(f"{prefix}/") for prefix in prefixes)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _pull_incremental(
        self,
        server: server_client.ServerClient,
        meta: workspace_store.WorkspaceMetaState,
        effective_query: SubsetQuery,
        dry_run: bool,
    ) -> None:
        diff: types.ManifestDiff = server.get_manifest_diff(from_seq=meta.current_seq)
        tracked_rows: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_by_path()

        filtered_upserted: list[types.FileMetadata] = []
        upserted_by_path: dict[str, types.FileMetadata] = {}
        for item in diff.upserted:
            if effective_query.matches(item.path):
                filtered_upserted.append(item)
                upserted_by_path[item.path] = item

        filtered_removed: list[str] = []
        removed_set: set[str] = set()
        for removed_path in diff.removed_paths:
            if effective_query.matches(removed_path):
                filtered_removed.append(removed_path)
                removed_set.add(removed_path)

        to_download_by_path: dict[str, types.FileMetadata] = {}
        for rel_path, row in tracked_rows.items():
            if rel_path not in removed_set and rel_path not in upserted_by_path and not row.is_pulled:
                to_download_by_path[rel_path] = types.FileMetadata(path=row.path, sha256=row.sha256, size=row.size)

        for item in filtered_upserted:
            existing_row: workspace_store.TrackedFileRow | None = tracked_rows.get(item.path)
            if existing_row is None or not existing_row.is_pulled or existing_row.sha256 != item.sha256:
                to_download_by_path[item.path] = item

        to_download: list[types.FileMetadata] = []
        for rel_path in sorted(to_download_by_path.keys()):
            to_download.append(to_download_by_path[rel_path])

        to_delete: list[str] = []
        for removed_path in filtered_removed:
            prior_row: workspace_store.TrackedFileRow | None = tracked_rows.get(removed_path)
            if prior_row is not None and prior_row.is_pulled:
                to_delete.append(removed_path)

        target_total_count: int = len(tracked_rows) - len(removed_set & set(tracked_rows.keys()))
        for item in filtered_upserted:
            if item.path not in tracked_rows:
                target_total_count += 1

        query_label: str = effective_query.label()
        print(
            f"manifest-{diff.to_seq:08d}: {target_total_count} files "
            f"({len(to_download)} to download, {len(to_delete)} to delete) — {query_label}"
        )

        if dry_run:
            for item in to_download:
                print(f"  would download: {item.path}")
            for rel_path in to_delete:
                print(f"  would delete: {rel_path}")
        else:
            stat_by_path: dict[str, workspace_store.DiskStatUpdate] = self._download_and_prune(
                server, to_download, to_delete, diff.to_seq
            )
            newly_pulled_paths: set[str] = set()
            for item in to_download:
                newly_pulled_paths.add(item.path)
            self._store.apply_manifest_diff(
                to_seq=diff.to_seq,
                created_at=diff.created_at,
                upserted=filtered_upserted,
                removed_paths=filtered_removed,
                newly_pulled_paths=newly_pulled_paths,
                stat_by_path=stat_by_path,
                query_groups=effective_query.groups,
            )
            print(
                f"Pulled to manifest-{diff.to_seq:08d}: "
                f"+{len(to_download)} -{len(to_delete)} (total {target_total_count} files)"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def _pull_full_snapshot(
        self,
        server: server_client.ServerClient,
        effective_query: SubsetQuery,
        pending_map: dict[str, types.FileMetadata],
        seq: int | None,
        dry_run: bool,
    ) -> None:
        target_seq: int = 0
        target_created_at: str | None = None
        target_files: dict[str, types.FileMetadata] = {}
        for page in server.iter_manifest_pages(seq=seq):
            target_seq = page.seq
            target_created_at = page.created_at
            for each_file in page.files:
                if effective_query.matches(each_file.path):
                    target_files[each_file.path] = each_file

        tracked_rows: dict[str, workspace_store.TrackedFileRow] = self._store.read_tracked_rows_by_path()
        previous_pulled: set[str] = set()
        already_have: dict[str, FileState] = {}
        for rel_path, row in tracked_rows.items():
            if row.is_pulled:
                previous_pulled.add(rel_path)
                already_have[rel_path] = FileState(sha256=row.sha256, size=row.size)
        for rel_path, pending_item in pending_map.items():
            already_have[rel_path] = FileState(sha256=pending_item.sha256, size=pending_item.size)

        to_download: list[types.FileMetadata] = []
        for rel_path, target_item in target_files.items():
            target_state: FileState = FileState(sha256=target_item.sha256, size=target_item.size)
            if already_have.get(rel_path) != target_state:
                to_download.append(target_item)

        to_delete: list[str] = []
        for rel_path in sorted(previous_pulled):
            if rel_path not in target_files:
                to_delete.append(rel_path)

        query_label: str = effective_query.label()
        print(
            f"manifest-{target_seq:08d}: {len(target_files)} files "
            f"({len(to_download)} to download, {len(to_delete)} to delete) — {query_label}"
        )

        if dry_run:
            for item in to_download:
                print(f"  would download: {item.path}")
            for rel_path in to_delete:
                print(f"  would delete: {rel_path}")
        else:
            download_seq: int | None = target_seq if target_seq > 0 else None
            stat_by_path: dict[str, workspace_store.DiskStatUpdate] = self._download_and_prune(
                server, to_download, to_delete, download_seq
            )
            for rel_path, row in tracked_rows.items():
                if (
                    rel_path in target_files
                    and row.is_pulled
                    and row.sha256 == target_files[rel_path].sha256
                    and row.disk_mtime_ns is not None
                    and row.disk_size is not None
                    and rel_path not in stat_by_path
                ):
                    stat_by_path[rel_path] = workspace_store.DiskStatUpdate(
                        path=rel_path,
                        disk_mtime_ns=row.disk_mtime_ns,
                        disk_size=row.disk_size,
                    )

            all_target_list: list[types.FileMetadata] = list(target_files.values())
            self._store.replace_tracked_snapshot(
                seq=target_seq,
                created_at=target_created_at,
                files=all_target_list,
                pulled_paths=set(target_files.keys()),
                stat_by_path=stat_by_path,
                query_groups=effective_query.groups,
            )
            print(
                f"Pulled to manifest-{target_seq:08d}: "
                f"+{len(to_download)} -{len(to_delete)} (total {len(target_files)} files)"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def _download_and_prune(
        self,
        server: server_client.ServerClient,
        to_download: list[types.FileMetadata],
        to_delete: list[str],
        download_seq: int | None,
    ) -> dict[str, workspace_store.DiskStatUpdate]:
        small_files: list[types.FileMetadata] = []
        large_files: list[types.FileMetadata] = []
        for item in to_download:
            if item.size < types.PACK_THRESHOLD_BYTES:
                small_files.append(item)
            else:
                large_files.append(item)

        stat_by_path: dict[str, workspace_store.DiskStatUpdate] = {}
        now_ns: int = time.time_ns()

        for batch in _partition_small_download_batches(small_files):
            batch_completed: list[types.FileMetadata] = []
            try:
                for fetched_item in server.download_files_batch(batch, self.workdir, seq=download_seq):
                    batch_completed.append(fetched_item)
                    captured: workspace_store.DiskStatUpdate | None = workspace_store.capture_safe_disk_stat(
                        fetched_item.path, self.workdir / fetched_item.path, now_ns
                    )
                    if captured is not None:
                        stat_by_path[fetched_item.path] = captured
                    print(f"  fetched: {fetched_item.path}")
            finally:
                self._store.record_pending_downloads(batch_completed)

        for large_item in large_files:
            dest_path: Path = self.workdir / large_item.path
            actual_sha256: types.Sha256 = server.download_file(large_item.path, dest_path, seq=download_seq)
            if actual_sha256 != large_item.sha256:
                dest_path.unlink(missing_ok=True)
                raise server_client.BearpondError(f"checksum mismatch after fetching {large_item.path}")
            self._store.record_pending_downloads([large_item])
            large_captured: workspace_store.DiskStatUpdate | None = workspace_store.capture_safe_disk_stat(
                large_item.path, dest_path, now_ns
            )
            if large_captured is not None:
                stat_by_path[large_item.path] = large_captured
            print(f"  fetched: {large_item.path}")

        for rel_path in to_delete:
            pruned_path: Path = self.workdir / rel_path
            pruned_path.unlink(missing_ok=True)
            prune_empty_dirs(self.workdir, pruned_path)
            print(f"  pruned: {rel_path}")

        return stat_by_path

import json
import os
import shutil
from pathlib import Path
from collections.abc import Iterator
from typing import NamedTuple, Optional

from pydantic import BaseModel

from bearpond.protocol import types
from . import server_client

STATE_DIR_NAME = ".bearpond"
MANIFEST_NAME = "manifest.json"
PENDING_NAME = "pending.json"
STAGED_NAME = "staged.json"
QUERY_NAME = "query.json"
PULLED_NAME = "pulled.json"
CONFIG_NAME = "config.json"


# ======================================================================================================================
class FileState(NamedTuple):
    sha256: types.Sha256
    size: int


# ======================================================================================================================
# the remote binding recorded at clone time (.bearpond/config.json)
class WorkspaceConfig(BaseModel):
    server: str
    repo: str


# ======================================================================================================================
# a subset-pull view of the lake: a list of AND-groups that OR together — a path belongs to the view when every
# term of some group appears as a /-separated segment of the path. Empty groups are the full mirror: everything matches.
class SubsetQuery(NamedTuple):
    groups: list[list[str]]

    # ------------------------------------------------------------------------------------------------------------------
    def matches(self, rel_path: str) -> bool:
        segments: set[str] = set(rel_path.split("/"))
        result: bool = not self.groups
        if self.groups:
            result = any(all(term in segments for term in group) for group in self.groups)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def label(self) -> str:
        # the human-readable form for status/pull output: "full mirror" or 'query [month=01 | month=02 day=15]'
        result: str = "full mirror"
        if self.groups:
            result = "query [" + " | ".join(" ".join(group) for group in self.groups) + "]"
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def filter_manifest(self, manifest: types.Manifest) -> dict[str, "FileState"]:
        # the subset of the manifest a workspace is responsible for under this view
        result: dict[str, FileState] = {}
        for f in manifest.files:
            if self.matches(f.path):
                result[f.path] = FileState(sha256=f.sha256, size=f.size)
        return result


# ======================================================================================================================
# everything the workspace knows about how it differs from the lake, from status()
class WorkspaceStatus(BaseModel):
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
    # prunes start's ancestor chain tip-to-root, stopping at the first non-empty directory and never at root
    # itself. Confinement is by path check, not by traversal or exception: is_relative_to is the playing field,
    # so a start outside root makes this a no-op — nothing outside root can ever be touched. No exceptions are
    # used for control flow: emptiness is checked before every delete.
    resolved_root: Path = root.resolve()
    current: Path = start.resolve().parent
    while current != resolved_root and current.is_relative_to(resolved_root):
        if not current.is_dir():
            # a missing directory satisfies the prune intent already — keep walking up
            current = current.parent
            continue
        if any(current.iterdir()):
            break
        current.rmdir()
        current = current.parent


# ----------------------------------------------------------------------------------------------------------------------
def _iter_visible_files(root: Path) -> Iterator[Path]:
    # walk the workspace for user files, skipping hidden files and directories (including .bearpond/ and .git/)
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel_path: Path = path.relative_to(root)
        if any(part.startswith(".") for part in rel_path.parts):
            continue
        yield path


# ======================================================================================================================
class BearpondClient:
    
    # the workspace facade: owns the local state of a working directory — the remote it was cloned from
    # (.bearpond/config.json), which manifest it represents (.bearpond/manifest.json, a pristine copy of what the
    # server served), pull progress if one died partway (.bearpond/pending.json), what's staged for the next
    # commit (.bearpond/staged.json), and how the files on disk differ from all of it. Server interaction goes
    # through a server_client.ServerClient handed to the methods that need it.
    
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
        # the only way a workspace comes into being: bound to a remote repo from birth, first pull included
        if target.exists() and any(target.iterdir()):
            raise server_client.BearpondError(f"target directory is not empty: {target}")
        created: bool = not target.exists()
        target.mkdir(parents=True, exist_ok=True)
        client: "BearpondClient" = cls(target)
        client._save_config(WorkspaceConfig(server=server_url, repo=repo))
        try:
            with server_client.ServerClient(server_url, repo, token=token) as server:
                # check existence explicitly: an empty repo and a nonexistent repo both 404 the manifest
                if repo not in server.list_repositories():
                    raise server_client.BearpondError(f"no such repository on {server_url}: {repo}")
                client.pull(server, query=query)
        except Exception:
            # don't leave a half-born workspace behind — but only ever remove a directory we created
            if created:
                shutil.rmtree(target)
            raise
        return client

    # ------------------------------------------------------------------------------------------------------------------
    @classmethod
    def discover(cls, start: Path) -> "BearpondClient":
        # walks up from start looking for a .bearpond directory — the workspace root is wherever it lives
        current: Path = start.resolve()
        result: Optional["BearpondClient"] = None
        while result is None:
            if (current / STATE_DIR_NAME).is_dir():
                result = cls(current)
            elif current.parent == current:
                raise server_client.BearpondError(f"not a bearpond workspace (no {STATE_DIR_NAME} found above {start})")
            else:
                current = current.parent
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, workdir: Path) -> None:
        self.workdir: Path = workdir

    # ------------------------------------------------------------------------------------------------------------------
    def get_server_url(self) -> str:
        # the server this workspace was cloned from, which is what a saved key is looked up by
        return self._load_config().server

    # ------------------------------------------------------------------------------------------------------------------
    def get_repo_name(self) -> str:
        # the name of the repository on the server that this workspace was cloned from
        return self._load_config().repo

    # ------------------------------------------------------------------------------------------------------------------
    def connect(self, token: str | None = None) -> server_client.ServerClient:
        # a ServerClient bound to the remote this workspace was cloned from
        config: WorkspaceConfig = self._load_config()
        return server_client.ServerClient(config.server, config.repo, token=token)

    # --- workspace state files ----------------------------------------------------------------------------------------

    # ------------------------------------------------------------------------------------------------------------------
    def _load_config(self) -> WorkspaceConfig:
        config_path: Path = self.workdir / STATE_DIR_NAME / CONFIG_NAME
        if not config_path.exists():
            raise server_client.BearpondError(
                f"workspace has no remote configured ({config_path} is missing — was it created with `bearpond clone`?)"
            )
        return WorkspaceConfig.model_validate_json(config_path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------------------------------------------------------
    def _save_config(self, config: WorkspaceConfig) -> None:
        self._write_state_file(CONFIG_NAME, config.model_dump_json(indent=2))
    
    # ------------------------------------------------------------------------------------------------------------------
    def _write_state_file(self, name: str, content: str) -> None:
        # write to a temp file then rename over the real one, so a reader never observes a half-written state file
        state_dir: Path = self.workdir / STATE_DIR_NAME
        state_dir.mkdir(parents=True, exist_ok=True)
        path: Path = state_dir / name
        tmp_path: Path = path.with_suffix(".tmp")
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, path)
    
    # ------------------------------------------------------------------------------------------------------------------
    def _tracked_manifest(self) -> types.Manifest | None:
        # the pristine copy of the server manifest this workspace claims to represent — None if never pulled
        manifest: types.Manifest | None = None
        manifest_path: Path = self.workdir / STATE_DIR_NAME / MANIFEST_NAME
        if manifest_path.exists():
            manifest = types.Manifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
        return manifest
    
    # ------------------------------------------------------------------------------------------------------------------
    def _save_manifest(self, manifest: types.Manifest) -> None:
        self._write_state_file(MANIFEST_NAME, manifest.model_dump_json(indent=2))
    
    # ------------------------------------------------------------------------------------------------------------------
    def _load_pending(self) -> dict[str, FileState]:
        # progress of an interrupted pull — the file only exists when a pull died partway through
        pending: dict[str, FileState] = {}
        pending_path: Path = self.workdir / STATE_DIR_NAME / PENDING_NAME
        if pending_path.exists():
            raw: dict[str, list] = json.loads(pending_path.read_text(encoding="utf-8"))
            for path, entry in raw.items():
                pending[path] = FileState(sha256=entry[0], size=entry[1])
        return pending
    
    # ------------------------------------------------------------------------------------------------------------------
    def _save_pending(self, pending: dict[str, FileState]) -> None:
        raw: dict = {path: [entry.sha256, entry.size] for path, entry in pending.items()}
        self._write_state_file(PENDING_NAME, json.dumps(raw, indent=2))
    
    # ------------------------------------------------------------------------------------------------------------------
    def _tracked_files(self) -> dict[str, FileState]:
        # the files the workspace tracks per its manifest and current query — no pending overlay: an interrupted
        # pull's progress is transient download state, not tracked state, and only pull() merges it in (explicitly,
        # for resume)
        manifest: types.Manifest | None = self._tracked_manifest()
        query: SubsetQuery = self._load_query()
        files: dict[str, FileState] = query.filter_manifest(manifest) if manifest else {}
        return files
    
    # ------------------------------------------------------------------------------------------------------------------
    def _staged_manifest(self) -> types.TransactionManifest:
        # the client-side staging area (like git's index): what add() recorded, waiting for commit()
        staged_path: Path = self.workdir / STATE_DIR_NAME / STAGED_NAME
        manifest: types.TransactionManifest = types.TransactionManifest()
        if staged_path.exists():
            manifest = types.TransactionManifest.model_validate_json(staged_path.read_text(encoding="utf-8"))
        return manifest
    
    # ------------------------------------------------------------------------------------------------------------------
    def _save_staged(self, manifest: types.TransactionManifest) -> None:
        self._write_state_file(STAGED_NAME, manifest.model_dump_json(indent=2))
    
    # ------------------------------------------------------------------------------------------------------------------
    def _load_query(self) -> SubsetQuery:
        # the hive-predicate filter defining this workspace's current view — empty groups mean full mirror.
        # the file stores a list of AND-groups that OR together; a flat list[str] from an older workspace is
        # upgraded to a single group on load.
        query_path: Path = self.workdir / STATE_DIR_NAME / QUERY_NAME
        groups: list[list[str]] = []
        if query_path.exists():
            raw: list = json.loads(query_path.read_text(encoding="utf-8"))
            if raw and isinstance(raw[0], str):
                groups = [raw]
            else:
                groups = raw
        return SubsetQuery(groups=groups)

    # ------------------------------------------------------------------------------------------------------------------
    def _save_query(self, query: SubsetQuery) -> None:
        self._write_state_file(QUERY_NAME, json.dumps(query.groups, indent=2))
    
    # ------------------------------------------------------------------------------------------------------------------
    def _load_pulled(self) -> set[str]:
        # the set of paths this workspace has taken responsibility for under its current (or most recent) query
        pulled_path: Path = self.workdir / STATE_DIR_NAME / PULLED_NAME
        result: set[str] = set()
        if pulled_path.exists():
            result = set(json.loads(pulled_path.read_text(encoding="utf-8")))
        return result
    
    # ------------------------------------------------------------------------------------------------------------------
    def _save_pulled(self, pulled: set[str]) -> None:
        self._write_state_file(PULLED_NAME, json.dumps(sorted(pulled), indent=2))
    
    # --- read-only views ----------------------------------------------------------------------------------------------
    
    # ------------------------------------------------------------------------------------------------------------------
    def _require_no_pending_pull(self) -> None:
        # a dirty workspace — one with an interrupted pull — only supports pull (to finish it) and status (to see
        # it). Staging operations against an ambiguous base are refused, the same way git refuses to let you work
        # on top of an unfinished merge without resolving or aborting it first.
        pending: dict[str, FileState] = self._load_pending()
        if pending:
            raise server_client.BearpondError(
                f"workspace has an interrupted pull ({len(pending)} file(s) pending) — "
                f"run `bearpond pull` to finish it, or delete {PENDING_NAME} to abandon it"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def _require_no_staged_changes(self) -> None:
        # switching the workspace's base manifest or query changes the set of tracked files that staged changes are
        # relative to. Allowing a switch with staged work would leave the staging area inconsistent with its new base,
        # so we require a clean staging area before changing views, just as git refuses to checkout another branch
        # with uncommitted changes.
        staged_manifest: types.TransactionManifest = self._staged_manifest()
        if staged_manifest.added or staged_manifest.removed or staged_manifest.updated:
            raise server_client.BearpondError(
                "workspace has staged changes — commit or reset them before switching the manifest or query"
            )
    
    # ------------------------------------------------------------------------------------------------------------------
    def status(self) -> WorkspaceStatus:
        manifest_for_seq: types.Manifest | None = self._tracked_manifest()
        seq: int = manifest_for_seq.seq if manifest_for_seq is not None else 0
        tracked_dict: dict[str, FileState] = self._tracked_files()
        staged_manifest: types.TransactionManifest = self._staged_manifest()
        staged_paths: set[str] = (
            {f.path for f in staged_manifest.added}
            | {f.path for f in staged_manifest.removed}
            | {f.path for f in staged_manifest.updated}
        )
        # files reported via their own status fields — staged via staged_added/staged_removed/staged_updated, pending via pending
        accounted_paths: set[str] = staged_paths | set(self._load_pending())
        
        untracked_paths: list[str] = []
        modified_paths: list[str] = []
        missing_paths: list[str] = []
        if self.workdir.exists():
            for path in sorted(_iter_visible_files(self.workdir)):
                rel_path: str = path.relative_to(self.workdir).as_posix()
                
                # check if the path is part of the tracked files
                if rel_path in tracked_dict:
                    # drift from what the workspace has recorded: size short-circuits, hash only when the size still matches
                    tracked_file_state: FileState = tracked_dict[rel_path]
                    if path.stat().st_size == tracked_file_state.size:
                        # the size matches, check the hash
                        hashed: server_client.HashAndSize = server_client.hash_and_size(path)
                        if hashed.sha256 != tracked_file_state.sha256 and rel_path not in accounted_paths:
                            modified_paths.append(rel_path)
                    else:
                        if rel_path not in accounted_paths:
                            modified_paths.append(rel_path)
                
                # if it's not tracked, is it staged or pending?
                elif rel_path not in accounted_paths:
                    untracked_paths.append(rel_path)
        
        # build the missing_paths list
        for rel_path in tracked_dict:
            # if the file does not exist
            if not (self.workdir / rel_path).is_file():
                # and the path is not in staged.removed, staged.updated, or pending
                if rel_path not in accounted_paths:
                    # then it's missing
                    missing_paths.append(rel_path)
        
        return WorkspaceStatus(
            workspace_seq=seq,
            query=self._load_query(),
            pending=sorted(self._load_pending()),
            staged_added=staged_manifest.added,
            staged_removed=staged_manifest.removed,
            staged_updated=staged_manifest.updated,
            untracked=untracked_paths,
            modified=modified_paths,
            missing=missing_paths,
        )
    
    # --- staging ------------------------------------------------------------------------------------------------------
    
    # ------------------------------------------------------------------------------------------------------------------
    def has_staged_changes(self) -> bool:
        self._require_no_pending_pull()
        staged_manifest: types.TransactionManifest = self._staged_manifest()
        result: bool = bool(staged_manifest.added or staged_manifest.removed or staged_manifest.updated)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def stage_all(self, targets: list[Path] | None = None) -> types.TransactionManifest:
        # reconciles the staging area with what is on disk across the whole workspace (or under targets): untracked
        # files become additions, modified tracked files become updates, and missing tracked files become removals
        self._require_no_pending_pull()
        resolved_workdir: Path = self.workdir.resolve()
        tracked_dict: dict[str, FileState] = self._tracked_files()
        staged_manifest: types.TransactionManifest = self._staged_manifest()

        staged_added_dict: dict[str, types.FileMetadata] = {}
        for added_file in staged_manifest.added:
            staged_added_dict[added_file.path] = added_file
        staged_removed_dict: dict[str, types.FileMetadata] = {}
        for removed_file in staged_manifest.removed:
            staged_removed_dict[removed_file.path] = removed_file
        staged_updated_dict: dict[str, types.UpdatedFileMetadata] = {}
        for updated_file in staged_manifest.updated:
            staged_updated_dict[updated_file.path] = updated_file

        # resolve the scope prefixes and collect the visible files on disk within that scope
        known_rel_paths: set[str] = (
            set(tracked_dict) | set(staged_added_dict) | set(staged_removed_dict) | set(staged_updated_dict)
        )
        prefixes: list[str] | None = self._resolve_stage_prefixes(resolved_workdir, targets, known_rel_paths)
        disk_files: dict[str, Path] = self._collect_visible_disk_files(resolved_workdir, targets, prefixes)

        # stage additions and updates for every visible file currently on disk in the scope
        for rel_path, disk_path in sorted(disk_files.items()):
            hashed: server_client.HashAndSize = server_client.hash_and_size(disk_path)
            if rel_path in tracked_dict:
                tracked_file_state: FileState = tracked_dict[rel_path]
                if tracked_file_state.sha256 == hashed.sha256:
                    staged_removed_dict.pop(rel_path, None)
                    staged_updated_dict.pop(rel_path, None)
                else:
                    staged_added_dict.pop(rel_path, None)
                    staged_removed_dict.pop(rel_path, None)
                    staged_updated_dict[rel_path] = types.UpdatedFileMetadata(
                        path=rel_path,
                        old_sha256=tracked_file_state.sha256,
                        old_size=tracked_file_state.size,
                        new_sha256=hashed.sha256,
                        new_size=hashed.size,
                    )
            else:
                staged_removed_dict.pop(rel_path, None)
                staged_updated_dict.pop(rel_path, None)
                staged_added_dict[rel_path] = types.FileMetadata(
                    path=rel_path, sha256=hashed.sha256, size=hashed.size
                )

        # stage removals for tracked files in the scope that are missing from disk
        for rel_path, tracked_file_state in sorted(tracked_dict.items()):
            if self._matches_stage_prefixes(rel_path, prefixes) and rel_path not in disk_files:
                staged_added_dict.pop(rel_path, None)
                staged_updated_dict.pop(rel_path, None)
                staged_removed_dict[rel_path] = types.FileMetadata(
                    path=rel_path, sha256=tracked_file_state.sha256, size=tracked_file_state.size
                )

        # unstage previously-added untracked files in the scope that disappeared from disk before commit
        for rel_path in list(staged_added_dict):
            if self._matches_stage_prefixes(rel_path, prefixes) and rel_path not in disk_files:
                del staged_added_dict[rel_path]

        result: types.TransactionManifest = types.TransactionManifest(
            added=list(staged_added_dict.values()),
            removed=list(staged_removed_dict.values()),
            updated=list(staged_updated_dict.values()),
        )
        self._save_staged(result)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _resolve_stage_prefixes(
        self, resolved_workdir: Path, targets: list[Path] | None, known_rel_paths: set[str]
    ) -> list[str] | None:
        # None means the entire workspace; otherwise a list of workspace-relative path prefixes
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
    def add(self, targets: list[Path]) -> list[types.FileMetadata]:
        # stages each target for the next commit: directories expand to the files beneath them, and a
        # file's lake path is its location relative to the workspace root. Re-adding a path updates its entry. Returns
        # only what was staged: a tracked file identical to what the workspace has is looked at and left out.
        
        # make sure we don't have a hanging interrupted pull
        self._require_no_pending_pull()
        
        # create the list of resolved version of each target path; target dirs are expanded
        resolved_paths: list[Path] = []
        for target in targets:
            # resolve up front so the relative_to() check below works whether targets are relative or absolute
            target = target.resolve()
            if target.is_dir():
                # for a directory, include all child files recursively (excluding hidden files and directories)
                resolved_paths.extend(sorted(_iter_visible_files(target)))
            elif target.is_file():
                # if it's a file, just add it
                resolved_paths.append(target)
            else:
                raise server_client.BearpondError(f"no such file or directory: {target}")
        
        # get the staged manifest; we at least get an empty one
        staged_manifest: types.TransactionManifest = self._staged_manifest()
        tracked_dict: dict[str, FileState] = self._tracked_files()
        # we use dicts here to handle upserts, essentially multiple inserts of the same file should be OK
        staged_added_dict: dict[str, types.FileMetadata] = {f.path: f for f in staged_manifest.added}
        staged_removed_dict: dict[str, types.FileMetadata] = {f.path: f for f in staged_manifest.removed}
        staged_updated_dict: dict[str, types.UpdatedFileMetadata] = {f.path: f for f in staged_manifest.updated}
        
        # loop through all the resolved paths
        result_list: list[types.FileMetadata] = []
        for path in resolved_paths:
            # try to get the relative path
            try:
                rel_path: str = path.relative_to(self.workdir.resolve()).as_posix()
            except ValueError:
                raise server_client.BearpondError(f"path is outside the working directory: {path}")
            
            # get the hash and size and create the FileMetadata entry
            hashed: server_client.HashAndSize = server_client.hash_and_size(path)
            entry: types.FileMetadata = types.FileMetadata(path=rel_path, sha256=hashed.sha256, size=hashed.size)

            if rel_path in tracked_dict:
                # a tracked path: adding it means an update (or a cancellation of a pending removal)
                tracked_file_state: FileState = tracked_dict[rel_path]
                if tracked_file_state.sha256 == hashed.sha256:
                    # identical to what's tracked — cancel any pending removal or update, but don't stage a no-op
                    staged_removed_dict.pop(rel_path, None)
                    staged_updated_dict.pop(rel_path, None)
                else:
                    staged_added_dict.pop(rel_path, None)
                    staged_removed_dict.pop(rel_path, None)
                    staged_updated_dict[rel_path] = types.UpdatedFileMetadata(
                        path=rel_path,
                        old_sha256=tracked_file_state.sha256,
                        old_size=tracked_file_state.size,
                        new_sha256=hashed.sha256,
                        new_size=hashed.size,
                    )
                    result_list.append(entry)
            else:
                # an untracked path: stage it as an add, and clear any pending removal/update of the same path
                staged_removed_dict.pop(rel_path, None)
                staged_updated_dict.pop(rel_path, None)
                staged_added_dict[rel_path] = entry
                result_list.append(entry)
        
        # update the staged manifest with the new lists
        self._save_staged(
            types.TransactionManifest(
                added=list(staged_added_dict.values()),
                removed=list(staged_removed_dict.values()),
                updated=list(staged_updated_dict.values()),
            )
        )
        return result_list
    
    # ------------------------------------------------------------------------------------------------------------------
    def rm(self, targets: list[Path]) -> types.TransactionManifest:
        # stages each target for removal in the next commit. The removal entry carries the workspace's recorded metadata — the
        # exact content the workspace last observed — which is what the server's safe-removal check compares
        # against, so rm works offline and regardless of the file's current state on disk. Removing a path that
        # is staged for addition but not yet committed simply unstage it: there is nothing in the lake to remove.

        # make sure we don't have a hanging interrupted pull
        self._require_no_pending_pull()
        
        tracked_dict: dict[str, FileState] = self._tracked_files()
        staged_manifest: types.TransactionManifest = self._staged_manifest()
        staged_added_dict: dict[str, types.FileMetadata] = {f.path: f for f in staged_manifest.added}
        staged_removed_dict: dict[str, types.FileMetadata] = {f.path: f for f in staged_manifest.removed}
        staged_updated_dict: dict[str, types.UpdatedFileMetadata] = {f.path: f for f in staged_manifest.updated}
        
        # loop over all the specified targets
        for target in targets:
            # resolve and get relative path
            target = target.resolve()
            try:
                rel_path: str = target.relative_to(self.workdir.resolve()).as_posix()
            except ValueError:
                raise server_client.BearpondError(f"path is outside the working directory: {target}")
            
            
            if rel_path in tracked_dict:
                # a tracked path: stage the removal against the recorded content, cancelling any pending re-add or update
                staged_added_dict.pop(rel_path, None)
                staged_updated_dict.pop(rel_path, None)
                observed: FileState = tracked_dict[rel_path]
                staged_removed_dict[rel_path] = types.FileMetadata(
                    path=rel_path, sha256=observed.sha256, size=observed.size
                )
            else:
                # nothing in the lake to remove — rm can only mean "cancel a pending add/update"
                if rel_path in staged_added_dict:
                    del staged_added_dict[rel_path]
                elif rel_path in staged_updated_dict:
                    del staged_updated_dict[rel_path]
                else:
                    raise server_client.BearpondError(f"not tracked by the workspace: {rel_path}")
        
        # update the staged manifest with the new lists
        result: types.TransactionManifest = types.TransactionManifest(
            added=list(staged_added_dict.values()),
            removed=list(staged_removed_dict.values()),
            updated=list(staged_updated_dict.values()),
        )
        self._save_staged(result)
        return result
    
    # --- server-driven workflows --------------------------------------------------------------------------------------
    
    # ------------------------------------------------------------------------------------------------------------------
    def commit(self, server: server_client.ServerClient, message: str | None = None) -> types.CommitResponse:
        # the one short-lived server interaction: begin, upload everything staged, commit — all in one go
        self._require_no_pending_pull()
        manifest: types.TransactionManifest = self._staged_manifest()
        if not manifest.added and not manifest.removed and not manifest.updated:
            raise server_client.BearpondError("nothing staged to commit — stage files with `bearpond add` first")
        
        # the staged metadata must still match what's on disk — re-hash everything and refuse on any drift
        files: dict[str, Path] = {f.path: self.workdir / f.path for f in manifest.added}
        files.update({f.path: self.workdir / f.path for f in manifest.updated})
        for rel_path, local_path in files.items():
            if not local_path.is_file():
                raise server_client.BearpondError(f"staged file is missing: {rel_path} (re-stage with `bearpond add`)")
        staged_by_path: dict[str, types.FileMetadata] = {f.path: f for f in manifest.added}
        for updated_file in manifest.updated:
            staged_by_path[updated_file.path] = types.FileMetadata(
                path=updated_file.path, sha256=updated_file.new_sha256, size=updated_file.new_size
            )
        current: list[types.FileMetadata] = server_client.ServerClient.declare_files(files)
        drifted: list[str] = [f.path for f in current if staged_by_path[f.path].sha256 != f.sha256]
        if drifted:
            raise server_client.BearpondError(f"modified since staged — re-stage with `bearpond add`: {drifted}")
        
        # the commit message is declared at begin time — it's the transaction's intent, not a commit-call parameter
        txn_uuid: types.TxnUuid = server.begin_transaction(manifest.model_copy(update={"reason": message}))
        result: types.CommitResponse
        try:
            server.upload_files(txn_uuid, files)
            result = server.commit(txn_uuid)
        except Exception:
            # best-effort cleanup — an upload failure or interrupted commit shouldn't leave an orphaned transaction,
            # and a failed abort must not mask the original upload or commit failure
            try:
                server.abort(txn_uuid)
            except Exception:
                pass
            raise
        
        # the workspace now represents the seq this commit produced — fetch the manifest verbatim from the server
        # (the pristine copy) rather than reconstructing it locally, which also confirms the commit landed as reported
        new_manifest: types.Manifest = server.get_manifest()
        if new_manifest.seq != result.seq:
            raise server_client.BearpondError(
                f"commit reported manifest seq {result.seq} but the server is at seq {new_manifest.seq}"
            )
        
        (self.workdir / STATE_DIR_NAME / STAGED_NAME).unlink(missing_ok=True)
        for f in manifest.removed:
            doomed: Path = self.workdir / f.path
            doomed.unlink(missing_ok=True)
            prune_empty_dirs(self.workdir, doomed)
        self._save_manifest(new_manifest)
        return result
    
    # ------------------------------------------------------------------------------------------------------------------
    def pull(
        self,
        server: server_client.ServerClient,
        dry_run: bool = False,
        seq: int | None = None,
        query: SubsetQuery | None = None,
    ) -> None:
        # a point-in-time pull or a query switch changes the base the workspace represents, which conflicts with an
        # interrupted pull whose pending overlay was computed against a different target
        saved_query: SubsetQuery = self._load_query()
        effective_query: SubsetQuery = query if query is not None else saved_query
        if seq is not None or (query is not None and query != saved_query):
            self._require_no_pending_pull()
            self._require_no_staged_changes()
        
        # let's make sure that the workdir exists
        self.workdir.mkdir(parents=True, exist_ok=True)
        
        # get the manifest from the server
        manifest: types.Manifest = server.get_manifest(seq=seq)
        target_files: dict[str, FileState] = effective_query.filter_manifest(manifest)
        
        # the files this workspace has previously taken responsibility for — these are the ones we may prune when
        # the view changes, just like git removes tracked files that don't exist on the new branch
        previous_pulled: set[str] = self._load_pulled()
        
        # the resume view: previously pulled files plus whatever an interrupted pull already fetched — the one place
        # pending merges into the file set, and it's explicit. _tracked_files() uses the saved query because the new
        # query is only persisted once the pull succeeds.
        workspace_files: dict[str, FileState] = {
            p: FileState(sha256=f.sha256, size=f.size)
            for p, f in self._tracked_files().items()
        }
        workspace_files.update(self._load_pending())
        
        # calculate file actions against the target view
        to_download: list[str] = [p for p in target_files if workspace_files.get(p) != target_files[p]]
        to_delete: list[str] = [p for p in previous_pulled if p not in target_files]
        
        query_label: str = effective_query.label()
        print(
            f"manifest-{manifest.seq:08d}: {len(target_files)} files "
            f"({len(to_download)} to download, {len(to_delete)} to delete) — {query_label}"
        )
        
        if dry_run:
            for p in to_download:
                print(f"  would download: {p}")
            for p in to_delete:
                print(f"  would delete: {p}")
        else:
            # progress is saved after every single file so a crash mid-pull loses at most the file in flight: the
            # workspace keeps its previous manifest while a "pending" overlay accumulates downloaded files, and it
            # only adopts the new manifest once it is fully reflected on disk. Deletions need no progress tracking —
            # they're recomputable from previous_pulled and the target set and are idempotent to redo.
            pending: dict[str, FileState] = {}
            
            # download files
            for rel_path in to_download:
                dest_path: Path = self.workdir / rel_path
                expected_file_state: FileState = target_files[rel_path]
                
                # test the file sha256
                actual_sha256: types.Sha256 = server.download_file(rel_path, dest_path)
                if actual_sha256 != expected_file_state.sha256:
                    dest_path.unlink(missing_ok=True)
                    raise server_client.BearpondError(f"checksum mismatch after fetching {rel_path}")
                
                # update and store pending
                pending[rel_path] = FileState(sha256=actual_sha256, size=expected_file_state.size)
                self._save_pending(pending)
                print(f"  fetched: {rel_path}")
            
            # delete files that were pulled under the previous view but are outside the new one
            for rel_path in to_delete:
                pruned_path: Path = self.workdir / rel_path
                pruned_path.unlink(missing_ok=True)
                prune_empty_dirs(self.workdir, pruned_path)
                print(f"  pruned: {rel_path}")
            
            # we've updated to the new manifest and target view, so make all three official
            self._save_manifest(manifest)
            self._save_query(effective_query)
            self._save_pulled(set(target_files))
            (self.workdir / STATE_DIR_NAME / PENDING_NAME).unlink(missing_ok=True)
            print(
                f"Pulled to manifest-{manifest.seq:08d}: "
                f"+{len(to_download)} -{len(to_delete)} (total {len(target_files)} files)"
            )

import argparse
import getpass
import importlib.resources
import os
import sys
from pathlib import Path
from typing import NamedTuple

import httpx

from bearpond_protocol import types

from . import bearpond_client
from . import credential_store
from . import server_client

TOKEN_ENV_VAR: str = "BEARPOND_TOKEN"
# where `bearpond login` keeps a key for each server
CREDENTIALS_PATH: Path = Path.home() / ".config" / "bearpond" / "credentials"
DEFAULT_SKILLS_DIR: Path = Path(".agents") / "skills"
SKILL_NAME: str = "bearpond"
TOKEN_HELP: str = (
    f"API key (bp_...) or shared token (default: ${TOKEN_ENV_VAR}, then the key saved by `bearpond login`)"
)


# ======================================================================================================================
class RepoUrl(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    server: str
    repo: str


# ======================================================================================================================
class LsTarget(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_url: RepoUrl
    rel_path: str


# ----------------------------------------------------------------------------------------------------------------------
def is_remote_url(value: str) -> bool:
    return value.startswith("http://") or value.startswith("https://")


# ----------------------------------------------------------------------------------------------------------------------
def split_repo_url(url: str) -> RepoUrl:
    # "<server>/<repo>" — a trailing /repos/ prefix on the server part is accepted and normalized away
    parts: tuple[str, str, str] = url.rstrip("/").rpartition("/")
    server: str = parts[0]
    sep: str = parts[1]
    repo: str = parts[2]
    if not sep or not repo or not server:
        raise server_client.BearpondError(f"URL must look like <server>/<repo>: {url}")
    if server.endswith("/repos"):
        server = server[: -len("/repos")]
    return RepoUrl(server=server, repo=repo)


# ----------------------------------------------------------------------------------------------------------------------
def resolve_repo_target(url: str | None) -> RepoUrl:
    # takes an explicit <server>/<repo> URL when given, or reads the remote of the workspace around cwd
    result: RepoUrl
    if url is not None:
        result = split_repo_url(url)
    else:
        workspace: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
        result = RepoUrl(server=workspace.get_server_url(), repo=workspace.get_repo_name())
    return result


# ----------------------------------------------------------------------------------------------------------------------
def resolve_ls_target(targets: list[str]) -> LsTarget:
    # `[<server>/<repo>] [path]` — a single http(s):// argument is a remote URL, anything else is a path in cwd's clone
    result: LsTarget
    if len(targets) == 0:
        result = LsTarget(repo_url=resolve_repo_target(None), rel_path="")
    elif len(targets) == 1:
        if is_remote_url(targets[0]):
            result = LsTarget(repo_url=split_repo_url(targets[0]), rel_path="")
        else:
            result = LsTarget(repo_url=resolve_repo_target(None), rel_path=targets[0])
    elif len(targets) == 2:
        result = LsTarget(repo_url=split_repo_url(targets[0]), rel_path=targets[1])
    else:
        raise server_client.BearpondError("too many arguments — usage: `bearpond ls [<server>/<repo>] [path]`")
    return result


# ----------------------------------------------------------------------------------------------------------------------
def format_size(byte_count: int) -> str:
    # a byte count in powers of 1024 for human-facing CLI summaries
    units: list[str] = ["B", "KB", "MB", "GB", "TB"]
    size: float = float(byte_count)
    unit_index: int = 0
    while size >= 1024 and unit_index < len(units) - 1:
        size = size / 1024
        unit_index += 1
    result: str = f"{byte_count} B" if unit_index == 0 else f"{size:.1f} {units[unit_index]}"
    return result


# ----------------------------------------------------------------------------------------------------------------------
def read_bundled_skill_text() -> str:
    return (
        importlib.resources.files("bearpond_client")
        .joinpath("skills")
        .joinpath(SKILL_NAME)
        .joinpath("SKILL.md")
        .read_text(encoding="utf-8")
    )


# ----------------------------------------------------------------------------------------------------------------------
def resolve_token(cli_token: str | None, server_url: str) -> str | None:
    # the key to send to a server: --token first, then the environment, then what `bearpond login` saved for it
    token: str | None = cli_token or os.environ.get(TOKEN_ENV_VAR) or None
    if token is None:
        store: credential_store.CredentialStore = credential_store.CredentialStore(CREDENTIALS_PATH)
        token = store.get_token(server_url)
    return token


# ----------------------------------------------------------------------------------------------------------------------
def cmd_login(args: argparse.Namespace) -> None:
    # checks the key against the server, so a mistyped one is never saved, and then keeps it for that server
    server_url: str = credential_store.normalize_server_url(args.server)
    token: str = args.token or read_token()
    if not token:
        raise server_client.BearpondError("no key given: make one on the server's API keys page (/account/keys)")

    # a key that the server does not accept is not saved
    repo_names: list[str]
    with server_client.ServerClient(server_url, "", token=token) as client:
        try:
            repo_names = client.list_repositories()
        except server_client.BearpondError as error:
            raise server_client.BearpondError(f"{server_url} did not accept the key ({error})") from error

    # the key is kept for the server, and the person is told what it gets them
    store: credential_store.CredentialStore = credential_store.CredentialStore(CREDENTIALS_PATH)
    store.save_token(server_url, token)
    plural_ending: str = "y" if len(repo_names) == 1 else "ies"
    print(f"Logged in to {server_url}; the key is saved in {CREDENTIALS_PATH}")
    print(f"You can read {len(repo_names)} repositor{plural_ending}: {', '.join(repo_names)}")
    if os.environ.get(TOKEN_ENV_VAR):
        print(f"Note: ${TOKEN_ENV_VAR} is set, and is sent instead of the saved key until you unset it")


# ----------------------------------------------------------------------------------------------------------------------
def read_token() -> str:
    # the key, typed without being shown, or piped in, as in `echo $KEY | bearpond login URL`
    token: str
    if sys.stdin.isatty():
        token = getpass.getpass("API key: ").strip()
    else:
        token = sys.stdin.readline().strip()
    return token


# ----------------------------------------------------------------------------------------------------------------------
def cmd_logout(args: argparse.Namespace) -> None:
    # forgets the saved key; the key itself still works until it is revoked on the server
    server_url: str = credential_store.normalize_server_url(args.server)
    store: credential_store.CredentialStore = credential_store.CredentialStore(CREDENTIALS_PATH)
    if store.remove_token(server_url):
        print(f"Forgot the key for {server_url}. To stop it working, revoke it on {server_url}/account/keys")
    else:
        print(f"There was no saved key for {server_url}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_repo_create(args: argparse.Namespace) -> None:
    repo_url: RepoUrl = split_repo_url(args.url)
    token: str | None = resolve_token(args.token, repo_url.server)
    with server_client.ServerClient(repo_url.server, repo_url.repo, token=token) as client:
        client.create_repository(repo_url.repo)
    print(f"Created repository: {args.url}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_repo_rename(args: argparse.Namespace) -> None:
    old_url: RepoUrl = split_repo_url(args.url)
    raw_new_target: str = args.new_name.strip()
    new_repo_name: str
    if is_remote_url(raw_new_target):
        parsed_new_url: RepoUrl = split_repo_url(raw_new_target)
        if credential_store.normalize_server_url(parsed_new_url.server) != credential_store.normalize_server_url(
            old_url.server
        ):
            raise server_client.BearpondError(
                f"cannot rename across different servers ({old_url.server} vs {parsed_new_url.server})"
            )
        new_repo_name = parsed_new_url.repo
    else:
        new_repo_name = raw_new_target.strip("/")
        if not new_repo_name or "/" in new_repo_name:
            raise server_client.BearpondError(f"new repository name must not contain '/': {args.new_name}")

    token: str | None = resolve_token(args.token, old_url.server)
    with server_client.ServerClient(old_url.server, old_url.repo, token=token) as client:
        renamed: types.RepositoryInfo = client.rename_repository(old_url.repo, new_repo_name)
    print(f"Renamed repository: {old_url.server}/{old_url.repo} -> {old_url.server}/{renamed.name}")
    print(f"Update any local workspace clones with: bearpond remote {old_url.server}/{renamed.name}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_repo_list(args: argparse.Namespace) -> None:
    server_url: str = credential_store.normalize_server_url(args.server)
    token: str | None = resolve_token(args.token, server_url)
    with server_client.ServerClient(server_url, "", token=token) as client:
        repo_names: list[str] = client.list_repositories()
    if repo_names:
        print(f"Repositories on {server_url} ({len(repo_names)}):")
        for repo_name in repo_names:
            print(f"  {repo_name}")
    else:
        print(f"No repositories on {server_url}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_repo_info(args: argparse.Namespace) -> None:
    url_arg: str | None = getattr(args, "url", None)
    repo_url: RepoUrl = resolve_repo_target(url_arg)
    token: str | None = resolve_token(args.token, repo_url.server)
    with server_client.ServerClient(repo_url.server, repo_url.repo, token=token) as client:
        summary: types.RepositorySummary = client.get_repository_summary()

    print(f"Repository {repo_url.server}/{summary.name} — manifest-{summary.seq:08d}")
    print(f"  files:       {summary.file_count} ({format_size(summary.byte_count)})")
    if summary.latest_commit is not None:
        latest: types.CommitSummary = summary.latest_commit
        author: str = latest.user or "-"
        reason: str = latest.reason or "(no message)"
        print(f"  head commit: {latest.commit_hash[:12]}")
        print(f"  committed:   {latest.committed_at}")
        print(f"  author:      {author}")
        print(f"  message:     {reason}")
        print(
            f"  last change: +{latest.files_added_count} "
            f"-{latest.files_removed_count} ~{latest.files_updated_count} file(s)"
        )


# ----------------------------------------------------------------------------------------------------------------------
def cmd_ls(args: argparse.Namespace) -> None:
    targets: list[str] = list(getattr(args, "targets", []))
    limit: int = int(getattr(args, "limit", 1000))
    cursor: str | None = getattr(args, "cursor", None)
    target: LsTarget = resolve_ls_target(targets)
    token: str | None = resolve_token(args.token, target.repo_url.server)
    with server_client.ServerClient(target.repo_url.server, target.repo_url.repo, token=token) as client:
        listing: types.DirectoryListing = client.list_directory(target.rel_path, limit=limit, cursor=cursor)

    trimmed_path: str = target.rel_path.strip("/")
    location_label: str = f"{target.repo_url.server}/{target.repo_url.repo}"
    if trimmed_path:
        location_label = f"{location_label}/{trimmed_path}"
    if not listing.directories and not listing.files:
        print(f"Empty directory: {location_label}")
    else:
        print(
            f"Listing {location_label} "
            f"({len(listing.directories)} director{'y' if len(listing.directories) == 1 else 'ies'}, "
            f"{len(listing.files)} file(s)):"
        )
        for directory_name in listing.directories:
            print(f"  dir:  {directory_name}/")
        for listed_file in listing.files:
            print(f"  file: {listed_file.name} ({format_size(listed_file.size)})")
        if listing.next_cursor is not None:
            print(f"More files available — pass `--cursor {listing.next_cursor}` for the next page")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_clone(args: argparse.Namespace) -> None:
    repo_url: RepoUrl = split_repo_url(args.url)
    target: Path = args.dir if args.dir is not None else Path(repo_url.repo)
    query: bearpond_client.SubsetQuery | None = None
    if args.query is not None:
        query = bearpond_client.SubsetQuery(groups=args.query)
    token: str | None = resolve_token(args.token, repo_url.server)
    bearpond_client.BearpondClient.clone(repo_url.server, repo_url.repo, target, token=token, query=query)
    print(f"Cloned {args.url} into {target}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_remote(args: argparse.Namespace) -> None:
    workspace: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    current_remote: bearpond_client.WorkspaceConfig = workspace.get_remote()
    target_arg: str | None = getattr(args, "target", None)
    if target_arg is None:
        print(f"{current_remote.server}/{current_remote.repo}")
    else:
        cleaned_target: str = target_arg.strip()
        target_url: RepoUrl
        if is_remote_url(cleaned_target):
            target_url = split_repo_url(cleaned_target)
        elif "/" in cleaned_target.strip("/"):
            raise server_client.BearpondError(
                f"remote URL must start with http:// or https:// (or pass just <repo-name> to keep "
                f"{current_remote.server}): {target_arg}"
            )
        else:
            repo_only: str = cleaned_target.strip("/")
            if not repo_only:
                raise server_client.BearpondError("repository name must not be empty")
            target_url = RepoUrl(server=current_remote.server, repo=repo_only)

        is_offline: bool = bool(getattr(args, "offline", False))
        updated: bearpond_client.WorkspaceConfig
        if is_offline:
            updated = workspace.set_remote(target_url.server, target_url.repo)
        else:
            token: str | None = resolve_token(getattr(args, "token", None), target_url.server)
            with server_client.ServerClient(target_url.server, target_url.repo, token=token) as remote_client:
                updated = workspace.set_remote(target_url.server, target_url.repo, server=remote_client)
        print(
            f"Updated workspace remote: "
            f"{current_remote.server}/{current_remote.repo} -> {updated.server}/{updated.repo}"
        )


# ----------------------------------------------------------------------------------------------------------------------
def cmd_add(args: argparse.Namespace) -> None:
    # staging is purely local — no server contact until commit
    client: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    stage_all_flag: bool = bool(getattr(args, "stage_all", False))
    paths: list[Path] = list(getattr(args, "paths", []))
    if stage_all_flag:
        manifest: types.TransactionManifest = client.stage_all(paths if paths else None)
        for added_file in manifest.added:
            print(f"  staged add:    {added_file.path}")
        for removed_file in manifest.removed:
            print(f"  staged remove: {removed_file.path}")
        for updated_file in manifest.updated:
            print(f"  staged update: {updated_file.path}")
        if manifest.added or manifest.removed or manifest.updated:
            print(
                f"Staged: +{len(manifest.added)} -{len(manifest.removed)} ~{len(manifest.updated)} file(s)"
            )
        else:
            print("Nothing to stage: the files are as the workspace has them")
    elif paths:
        # only what changed is staged and listed: a file the same as the workspace has it is left as it is
        staged: list[types.FileMetadata] = client.add(paths)
        for entry in staged:
            print(f"  staged: {entry.path}")
        if staged:
            print(f"Staged {len(staged)} file(s)")
        else:
            print("Nothing to stage: the files are as the workspace has them")
    else:
        raise server_client.BearpondError(
            "no paths given — pass files or directories, or `bearpond add -A` to stage the whole workspace"
        )


# ----------------------------------------------------------------------------------------------------------------------
def cmd_rm(args: argparse.Namespace) -> None:
    # staging removals is purely local — no server contact until commit
    client: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    manifest: types.TransactionManifest = client.rm(args.paths)
    print(f"Staged: +{len(manifest.added)} addition(s), -{len(manifest.removed)} removal(s)")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_status(args: argparse.Namespace) -> None:
    client: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    status: bearpond_client.WorkspaceStatus = client.status()

    query_label: str = status.query.label()
    print(f"Workspace at manifest-{status.workspace_seq:08d} — {query_label}")
    for path in status.pending:
        print(f"  pending pull:  {path}")
    for added_file in status.staged_added:
        print(f"  staged add:    {added_file.path}")
    for removed_file in status.staged_removed:
        print(f"  staged remove: {removed_file.path}")
    for updated_file in status.staged_updated:
        print(f"  staged update: {updated_file.path}")
    for path in status.modified:
        print(f"  modified:      {path}")
    for path in status.untracked:
        print(f"  untracked:     {path}")
    for path in status.missing:
        print(f"  missing:       {path}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_commit(args: argparse.Namespace) -> None:
    # the one short-lived server interaction: begin, upload everything staged, commit — all in one go
    client: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    if_staged: bool = bool(getattr(args, "if_staged", False))
    if if_staged and not client.has_staged_changes():
        print("Nothing staged to commit")
    else:
        with client.connect(token=resolve_token(args.token, client.get_server_url())) as server:
            result: types.CommitResponse = client.commit(server, message=args.message)
        print(
            f"Committed: manifest-{result.seq:08d}, "
            f"+{result.files_added_count} -{result.files_removed_count} ~{result.files_updated_count} file(s)"
        )


# ----------------------------------------------------------------------------------------------------------------------
def cmd_pull(args: argparse.Namespace) -> None:
    client: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    query: bearpond_client.SubsetQuery | None = None
    if args.query is not None:
        query = bearpond_client.SubsetQuery(groups=args.query)
    with client.connect(token=resolve_token(args.token, client.get_server_url())) as server:
        client.pull(server, dry_run=args.dry_run, seq=args.seq, query=query)


# ----------------------------------------------------------------------------------------------------------------------
def cmd_log(args: argparse.Namespace) -> None:
    url_arg: str | None = getattr(args, "url", None)
    before_seq: int | None = getattr(args, "before_seq", None)
    repo_url: RepoUrl = resolve_repo_target(url_arg)
    token: str | None = resolve_token(args.token, repo_url.server)
    with server_client.ServerClient(repo_url.server, repo_url.repo, token=token) as server:
        page: types.CommitSummaryHistoryPage = server.get_commit_summaries(limit=args.limit, before_seq=before_seq)
    for record in page.records:
        author: str = record.user or "-"
        reason: str = record.reason or "(no message)"
        print(f"commit {record.commit_hash[:12]}  manifest-{record.seq:08d}")
        print(f"Author: {author}    Date: {record.committed_at}")
        print(f"    {reason}")
        print(
            f"    +{record.files_added_count} -{record.files_removed_count} ~{record.files_updated_count} file(s)"
        )
        print()


# ----------------------------------------------------------------------------------------------------------------------
def cmd_revert(args: argparse.Namespace) -> None:
    client: bearpond_client.BearpondClient = bearpond_client.BearpondClient.discover(Path.cwd())
    with client.connect(token=resolve_token(args.token, client.get_server_url())) as server:
        result: types.CommitResponse = server.revert(args.seq, reason=args.message)
    print(f"Reverted to manifest-{args.seq:08d}: new manifest-{result.seq:08d}")


# ----------------------------------------------------------------------------------------------------------------------
def cmd_skill_show(args: argparse.Namespace) -> None:
    sys.stdout.write(read_bundled_skill_text())


# ----------------------------------------------------------------------------------------------------------------------
def cmd_skill_install(args: argparse.Namespace) -> None:
    skills_dir: Path = args.dir.expanduser().resolve()
    dest_dir: Path = skills_dir / SKILL_NAME
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path: Path = dest_dir / "SKILL.md"
    tmp_path: Path = dest_path.with_suffix(".md.tmp")
    tmp_path.write_text(read_bundled_skill_text(), encoding="utf-8")
    os.replace(tmp_path, dest_path)
    print(f"Installed skill: {dest_path}")


# ----------------------------------------------------------------------------------------------------------------------
def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Bearpond client CLI")
    subparsers: argparse._SubParsersAction = parser.add_subparsers(dest="command", required=True)

    login_parser: argparse.ArgumentParser = subparsers.add_parser(
        "login", help="Save an API key for a server, so the other commands send it: <server>"
    )
    login_parser.add_argument("server", help="the server's address, e.g. http://localhost:8000")
    login_parser.add_argument("--token", default=None, help="the key; asked for (without echoing it) when left out")
    login_parser.set_defaults(func=cmd_login)

    logout_parser: argparse.ArgumentParser = subparsers.add_parser(
        "logout", help="Forget the API key saved for a server: <server>"
    )
    logout_parser.add_argument("server", help="the server's address, e.g. http://localhost:8000")
    logout_parser.set_defaults(func=cmd_logout)

    repo_create_parser: argparse.ArgumentParser = subparsers.add_parser(
        "repo-create", help="Create a new repository on the server: <server>/<repo>"
    )
    repo_create_parser.add_argument("url", help="<server-url>/<repo-name>, e.g. http://localhost:8000/trades")
    repo_create_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    repo_create_parser.set_defaults(func=cmd_repo_create)

    repo_rename_parser: argparse.ArgumentParser = subparsers.add_parser(
        "repo-rename", help="Rename a repository on the server: <server>/<old-repo> <new-repo>"
    )
    repo_rename_parser.add_argument("url", help="<server-url>/<old-repo-name>, e.g. http://localhost:8000/trades")
    repo_rename_parser.add_argument("new_name", help="New repository name (or <server-url>/<new-repo-name>)")
    repo_rename_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    repo_rename_parser.set_defaults(func=cmd_repo_rename)

    repo_list_parser: argparse.ArgumentParser = subparsers.add_parser(
        "repo-list", help="List the repositories on a server that you may read: <server>"
    )
    repo_list_parser.add_argument("server", help="the server's address, e.g. http://localhost:8000")
    repo_list_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    repo_list_parser.set_defaults(func=cmd_repo_list)

    repo_info_parser: argparse.ArgumentParser = subparsers.add_parser(
        "repo-info", help="Show a repository's current version, size, and latest commit: [<server>/<repo>]"
    )
    repo_info_parser.add_argument(
        "url",
        nargs="?",
        default=None,
        help="<server-url>/<repo-name>; omit inside a cloned workspace to inspect its remote",
    )
    repo_info_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    repo_info_parser.set_defaults(func=cmd_repo_info)

    ls_parser: argparse.ArgumentParser = subparsers.add_parser(
        "ls", help="Browse directories and files in a repository: [<server>/<repo>] [path]"
    )
    ls_parser.add_argument(
        "targets",
        nargs="*",
        help="Optional <server>/<repo> URL (omit inside a cloned workspace) and optional directory path",
    )
    ls_parser.add_argument("--limit", type=int, default=1000, help="Maximum number of files to list per page")
    ls_parser.add_argument("--cursor", default=None, help="Pagination cursor from a previous listing")
    ls_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    ls_parser.set_defaults(func=cmd_ls)

    clone_parser: argparse.ArgumentParser = subparsers.add_parser(
        "clone", help="Clone a repository into a new workspace: <server>/<repo> [dir]"
    )
    clone_parser.add_argument("url", help="<server-url>/<repo-name>, e.g. http://localhost:8000/trades")
    clone_parser.add_argument(
        "dir", type=Path, nargs="?", default=None, help="Target directory (default: the repo name)"
    )
    clone_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    clone_parser.add_argument(
        "--query",
        nargs="*",
        action="append",
        default=None,
        help="Clone only files whose path contains these segments (AND within one --query, OR across repeats: "
        "--query year=2024 month=01 --query year=2025 month=02); omit --query for a full mirror (the default)",
    )
    clone_parser.set_defaults(func=cmd_clone)

    remote_parser: argparse.ArgumentParser = subparsers.add_parser(
        "remote",
        help="Show or update the workspace's remote repository: [<server>/<repo> | <repo>]",
    )
    remote_parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="New <server-url>/<repo-name> or <repo-name> on the current server; omit to print the current remote",
    )
    remote_parser.add_argument(
        "--offline",
        action="store_true",
        help="Save the new remote in .bearpond/workspace.sqlite without verifying it against the server first",
    )
    remote_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    remote_parser.set_defaults(func=cmd_remote)

    add_parser: argparse.ArgumentParser = subparsers.add_parser(
        "add", help="Stage files (or directories of files) for the next commit — purely local"
    )
    add_parser.add_argument(
        "-A",
        "--all",
        action="store_true",
        dest="stage_all",
        help="Stage additions, updates, and removals across the workspace (or within the given paths)",
    )
    add_parser.add_argument(
        "paths", type=Path, nargs="*", help="Files or directories to stage (optional when -A / --all is passed)"
    )
    add_parser.set_defaults(func=cmd_add)

    rm_parser: argparse.ArgumentParser = subparsers.add_parser(
        "rm", help="Stage tracked files for removal from the lake — purely local"
    )
    rm_parser.add_argument("paths", type=Path, nargs="+", help="Files to stage for removal")
    rm_parser.set_defaults(func=cmd_rm)

    status_parser: argparse.ArgumentParser = subparsers.add_parser(
        "status", help="Show how the working directory differs from the lake — purely local"
    )
    status_parser.set_defaults(func=cmd_status)

    commit_parser: argparse.ArgumentParser = subparsers.add_parser(
        "commit", help="Upload everything staged and commit it to the lake as one transaction"
    )
    commit_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    commit_parser.add_argument("-m", "--message", default=None, help="Commit message recorded on the commit record")
    commit_parser.add_argument(
        "--if-staged",
        action="store_true",
        help="Exit 0 without contacting the server when nothing is staged",
    )
    commit_parser.set_defaults(func=cmd_commit)

    pull_parser: argparse.ArgumentParser = subparsers.add_parser(
        "pull", help="Pull the latest manifest from the server, updating the local mirror"
    )
    pull_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    pull_parser.add_argument("--dry-run", action="store_true")
    pull_parser.add_argument(
        "--seq", type=int, default=None, help="Pull a specific manifest version instead of the latest"
    )
    pull_parser.add_argument(
        "--query",
        nargs="*",
        action="append",
        default=None,
        help="Pull only files whose path contains these segments (AND within one --query, OR across repeats: "
        "--query year=2024 month=01 --query year=2025 month=02); "
        "pass --query with no values to switch back to a full mirror",
    )
    pull_parser.set_defaults(func=cmd_pull)

    log_parser: argparse.ArgumentParser = subparsers.add_parser(
        "log", help="Show the repository's commit history, newest first: [<server>/<repo>]"
    )
    log_parser.add_argument(
        "url",
        nargs="?",
        default=None,
        help="<server-url>/<repo-name>; omit inside a cloned workspace to inspect its remote",
    )
    log_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    log_parser.add_argument("--limit", type=int, default=20, help="Maximum number of commits to show")
    log_parser.add_argument("--before-seq", type=int, default=None, help="Show commits older than this seq")
    log_parser.set_defaults(func=cmd_log)

    revert_parser: argparse.ArgumentParser = subparsers.add_parser(
        "revert", help="Revert the lake to a prior manifest version, recorded as a new commit"
    )
    revert_parser.add_argument("--token", default=None, help=TOKEN_HELP)
    revert_parser.add_argument("--seq", type=int, required=True, help="The manifest version to revert to")
    revert_parser.add_argument(
        "-m", "--message", default=None, help="Commit message recorded on the resulting commit"
    )
    revert_parser.set_defaults(func=cmd_revert)

    skill_parser: argparse.ArgumentParser = subparsers.add_parser(
        "skill", help="Install or print the bundled agent skill for the bearpond client"
    )
    skill_subparsers: argparse._SubParsersAction = skill_parser.add_subparsers(dest="skill_command", required=True)

    skill_install_parser: argparse.ArgumentParser = skill_subparsers.add_parser(
        "install", help="Write the bearpond agent skill into a skills folder (default: .agents/skills)"
    )
    skill_install_parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_SKILLS_DIR,
        help="Skills directory to install bearpond/SKILL.md under (default: .agents/skills)",
    )
    skill_install_parser.set_defaults(func=cmd_skill_install)

    skill_show_parser: argparse.ArgumentParser = skill_subparsers.add_parser(
        "show", help="Print the bundled bearpond SKILL.md to standard output"
    )
    skill_show_parser.set_defaults(func=cmd_skill_show)

    args: argparse.Namespace = parser.parse_args()
    try:
        args.func(args)
    except server_client.BearpondError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except httpx.TransportError as e:
        # the server could not be reached at all, which is said in a line rather than a traceback
        print(f"Error: cannot reach the server: {e}", file=sys.stderr)
        sys.exit(1)


# ----------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    main()

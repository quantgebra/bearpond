from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import orm
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_protocol import types
from bearpond_server import auth_services
from bearpond_server import commit_record
from bearpond_server import object_record
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from bearpond_server.permissions import permission_definition
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource

_FILES_PER_PAGE: int = 200
_COMMITS_PER_PAGE: int = 50
_RECENT_COMMIT_COUNT: int = 8
_MAX_COMMIT_DETAIL_ROWS: int = 500
_SHORT_HASH_LENGTH: int = 12


# ======================================================================================================================
class RepositoryRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    href: str
    seq: int
    file_count: int
    byte_count: int
    size_text: str
    # when the last commit was made, None for a repository that nothing has been committed to
    committed_at: str | None
    short_commit_hash: str | None


# ======================================================================================================================
class RepositoriesModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    query: str
    rows: list[RepositoryRow]
    repository_count: int
    file_count: int
    size_text: str
    committed_at: str | None
    is_administrator: bool


# ======================================================================================================================
class NewRepositoryModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: str
    server_base_url: str
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class PathCrumb(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    label: str
    href: str


# ======================================================================================================================
class DirectoryRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    href: str


# ======================================================================================================================
class FileRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    # the path below the directory that is shown, which is the whole path where no directory is
    name: str
    short_sha256: str
    sha256: str
    size_text: str
    download_href: str


# ======================================================================================================================
class UpdatedFileRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    old_short_sha256: str
    old_size_text: str
    new_short_sha256: str
    new_size_text: str


# ======================================================================================================================
class CommitRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    seq: int
    href: str
    committed_at: str
    user: str | None
    reason: str | None
    added_count: int
    removed_count: int
    updated_count: int
    short_commit_hash: str


# ======================================================================================================================
class RepositoryModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    seq: int
    file_count: int
    size_text: str
    committed_at: str | None
    short_commit_hash: str | None
    path_crumbs: list[PathCrumb]
    directories: list[DirectoryRow]
    files: list[FileRow]
    # the next page of files in the directory, None on the last one
    next_page_href: str | None
    recent_commits: list[CommitRow]
    commits_href: str
    settings_href: str
    is_administrator: bool


# ======================================================================================================================
class ScopedGrantChip(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    label: str
    rule_index: int
    grant_index: int


# ======================================================================================================================
class RoleAccessRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    role_name: str
    permission_labels: list[str]
    scoped_grants: list[ScopedGrantChip] = []
    is_repository_scoped: bool


# ======================================================================================================================
class RepositorySettingsModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    seq: int
    file_count: int
    size_text: str
    base_url: str
    repository_href: str
    clone_command: str
    remote_update_hint: str
    role_access_rows: list[RoleAccessRow]
    is_server_administrator: bool
    rename_action_path: str
    rename_value: str
    rename_error_message: str | None
    notice_message: str | None
    delete_action_path: str
    csrf_token: str
    is_delete_dialog_open: bool
    error_message: str | None


# ======================================================================================================================
class CommitsModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    commits: list[CommitRow]
    older_href: str | None
    # a link back to the newest commits, on any page but the first
    newest_href: str | None


# ======================================================================================================================
class CommitModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    seq: int
    commit_hash: str
    parent_commit_hash: str | None
    parent_href: str | None
    txn_uuid: str
    committed_at: str
    user: str | None
    reason: str | None
    added: list[FileRow]
    removed: list[FileRow]
    updated: list[UpdatedFileRow]
    added_count: int
    removed_count: int
    updated_count: int


# ======================================================================================================================
class RepositoriesPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_repository_href(repo_name: str) -> str:
        return f"/repositories/{quote(repo_name)}"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_commit_row(repo_name: str, commit: types.CommitSummary) -> CommitRow:
        return CommitRow(
            seq=commit.seq,
            href=f"{RepositoriesPage.make_repository_href(repo_name)}/commits/{commit.seq}",
            committed_at=commit.committed_at,
            user=commit.user,
            reason=commit.reason,
            added_count=commit.files_added_count,
            removed_count=commit.files_removed_count,
            updated_count=commit.files_updated_count,
            short_commit_hash=commit.commit_hash[:_SHORT_HASH_LENGTH],
        )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_path_crumbs(repo_name: str, directory_path: str) -> list[PathCrumb]:
        # the repository's root and then each directory down to the one that is shown, each a link to itself
        repository_href: str = RepositoriesPage.make_repository_href(repo_name)
        path_crumbs: list[PathCrumb] = [PathCrumb(label=repo_name, href=repository_href)]
        walked_path: str = ""
        for segment in directory_path.split("/") if directory_path else []:
            walked_path = f"{walked_path}/{segment}" if walked_path else segment
            path_crumbs.append(PathCrumb(label=segment, href=f"{repository_href}?path={quote_path(walked_path)}"))
        return path_crumbs

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_file_row(repo_name: str, file: types.FileMetadata, prefix: str) -> FileRow:
        return FileRow(
            path=file.path,
            name=file.path[len(prefix) :],
            short_sha256=file.sha256[:_SHORT_HASH_LENGTH],
            sha256=file.sha256,
            size_text=format_size(file.size),
            download_href=f"/repos/{quote(repo_name)}/files/{quote_path(file.path)}",
        )

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route("/repositories", self.show_repositories, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(
            "/repositories/new", self.show_new_repository, methods=["GET"], response_class=HTMLResponse
        )
        router.add_api_route("/repositories", self.create_repository, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            "/repositories/{repo_name}", self.show_repository, methods=["GET"], response_class=HTMLResponse
        )
        router.add_api_route(
            "/repositories/{repo_name}/settings",
            self.show_repository_settings,
            methods=["GET"],
            response_class=HTMLResponse,
        )
        router.add_api_route(
            "/repositories/{repo_name}/rename",
            self.rename_repository,
            methods=["POST"],
            response_class=HTMLResponse,
        )
        router.add_api_route(
            "/repositories/{repo_name}/delete", self.delete_repository, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            "/repositories/{repo_name}/commits", self.show_commits, methods=["GET"], response_class=HTMLResponse
        )
        router.add_api_route(
            "/repositories/{repo_name}/commits/{seq}", self.show_commit, methods=["GET"], response_class=HTMLResponse
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_repositories(
        self,
        request: Request,
        query: str = Query("", alias="q"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        # the repositories that the person may read, whose name has what was searched for in it, with the size and the
        # last commit of each; the totals are over all of them, not only the ones the search kept
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        all_rows: list[RepositoryRow] = []
        for repo_name in dependencies.get_server(request).list_repositories(session):
            if found.actor.can(server_auth.PERMISSION_READ, repo_name):
                row: RepositoryRow = self._make_repository_row(session, repo_name)
                all_rows.append(row)

        # the search only narrows the table
        shown_rows: list[RepositoryRow] = []
        for row in all_rows:
            if query.lower() in row.name.lower():
                shown_rows.append(row)

        # the totals, and the newest of the last commits, for the cards above the table
        file_count: int = 0
        byte_count: int = 0
        committed_at: str | None = None
        for row in all_rows:
            file_count += row.file_count
            byte_count += row.byte_count
            if row.committed_at is not None and (committed_at is None or row.committed_at > committed_at):
                committed_at = row.committed_at

        head: page_renderer.PageHead = self._make_head(
            services, found, "Repositories", "repositories", [page_renderer.Crumb(label="Repositories")]
        )
        model: RepositoriesModel = RepositoriesModel(
            query=query,
            rows=shown_rows,
            repository_count=len(all_rows),
            file_count=file_count,
            size_text=format_size(byte_count),
            committed_at=committed_at,
            is_administrator=head.user.is_administrator if head.user is not None else False,
        )
        return self._send("repositories", head, model)

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_repository(
        self,
        request: Request,
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_new_repository(services, found, "", None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def create_repository(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        repo_name: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        cleaned_name: str = repo_name.strip()
        response: Response
        if cleaned_name:
            try:
                dependencies.get_server(request).create_repository(session, cleaned_name)
                response = RedirectResponse(
                    RepositoriesPage.make_repository_href(cleaned_name), status_code=HTTP_303_SEE_OTHER
                )
            except repository.InvalidRepositoryNameError:
                session.rollback()
                error_text: str
                if cleaned_name.lower() == "new":
                    error_text = f'"{cleaned_name}" is reserved and cannot be used as a repository name.'
                else:
                    error_text = (
                        f'"{cleaned_name}" is not a valid repository name. '
                        "Use letters, digits, hyphens and underscores, starting with a letter or digit."
                    )
                response = self._send_new_repository(services, found, cleaned_name, error_text, 400)
            except repository.RepositoryExistsError:
                session.rollback()
                response = self._send_new_repository(
                    services,
                    found,
                    cleaned_name,
                    f'There is already a repository named "{cleaned_name}".',
                    409,
                )
        else:
            response = self._send_new_repository(services, found, "", "Enter a repository name.", 400)
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def show_repository(
        self,
        request: Request,
        repo_name: str,
        directory_path: str = Query("", alias="path"),
        cursor: str | None = None,
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        # one repository as it is now: the directories and files under the directory that is browsed, a page of files
        # at a time, and the latest commits
        found: token_auth_gate.RequestAuth = self._require_repository_reader(request, services, session, repo_name)
        cleaned_directory_path: str = directory_path.strip("/")
        prefix: str = f"{cleaned_directory_path}/" if cleaned_directory_path else ""
        directory_page: object_record.DirectoryPage = object_record.ObjectRecord.get_directory_page(
            session, repo_name, prefix, _FILES_PER_PAGE, cursor
        )
        if cleaned_directory_path and not directory_page.files and not directory_page.directories:
            raise page_resource.PageRefusedError(
                404, f"There is no directory {cleaned_directory_path} in {repo_name}."
            )

        # the rows of the directories and files under the directory
        repository_href: str = RepositoriesPage.make_repository_href(repo_name)
        directories: list[DirectoryRow] = []
        for directory_name in directory_page.directories:
            directory_href: str = f"{repository_href}?path={quote_path(directory_name)}"
            directories.append(DirectoryRow(name=directory_name[len(prefix) :], href=directory_href))
        files: list[FileRow] = []
        for file in directory_page.files:
            file_row: FileRow = RepositoriesPage.make_file_row(repo_name, file, prefix)
            files.append(file_row)
        next_page_href: str | None = None
        if directory_page.next_cursor is not None:
            next_cursor: str = quote_path(directory_page.next_cursor)
            next_page_href = f"{repository_href}?path={quote_path(cleaned_directory_path)}&cursor={next_cursor}"

        # the latest commits, and the version that the repository is at
        commit_page: types.CommitSummaryHistoryPage = commit_record.CommitRecord.get_commit_summary_page(
            session, repo_name, _RECENT_COMMIT_COUNT
        )
        recent_commits: list[CommitRow] = []
        for commit in commit_page.records:
            commit_row: CommitRow = RepositoriesPage.make_commit_row(repo_name, commit)
            recent_commits.append(commit_row)
        summary: RepositoryRow = self._make_repository_row(session, repo_name)

        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Repositories", href="/repositories"),
            page_renderer.Crumb(label=repo_name),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, repo_name, "repositories", crumbs)
        model: RepositoryModel = RepositoryModel(
            name=repo_name,
            seq=summary.seq,
            file_count=summary.file_count,
            size_text=summary.size_text,
            committed_at=summary.committed_at,
            short_commit_hash=summary.short_commit_hash,
            path_crumbs=RepositoriesPage.make_path_crumbs(repo_name, cleaned_directory_path),
            directories=directories,
            files=files,
            next_page_href=next_page_href,
            recent_commits=recent_commits,
            commits_href=f"{repository_href}/commits",
            settings_href=f"{repository_href}/settings",
            is_administrator=found.actor.can(server_auth.PERMISSION_ADMIN, repo_name),
        )
        return self._send("repository", head, model)

    # ------------------------------------------------------------------------------------------------------------------
    def show_repository_settings(
        self,
        request: Request,
        repo_name: str,
        renamed_from: str = Query(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_repository_administrator(request, services, repo_name)
        self._require_existing_repository(request, session, repo_name)
        notice_message: str | None = None
        cleaned_prior: str = renamed_from.strip()
        if cleaned_prior and cleaned_prior != repo_name:
            base_url: str = services.config.base_url.rstrip("/")
            notice_message = (
                f'Renamed repository "{cleaned_prior}" to "{repo_name}". '
                f"Update existing local clones with `bearpond remote {base_url}/{repo_name}`."
            )
        return self._send_repository_settings(
            services, session, found, repo_name, repo_name, None, notice_message, None, False, 200
        )

    # ------------------------------------------------------------------------------------------------------------------
    def rename_repository(
        self,
        request: Request,
        repo_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        new_name: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_repository_administrator(
            request, services, csrf_token, repo_name
        )
        server: server_module.Server = self._require_existing_repository(request, session, repo_name)
        cleaned_new_name: str = new_name.strip()

        response: Response
        if cleaned_new_name:
            try:
                server.rename_repository(session, repo_name, cleaned_new_name)
                target_settings_href: str = f"{RepositoriesPage.make_repository_href(cleaned_new_name)}/settings"
                if cleaned_new_name != repo_name:
                    target_settings_href = f"{target_settings_href}?renamed_from={quote(repo_name)}"
                response = RedirectResponse(target_settings_href, status_code=HTTP_303_SEE_OTHER)
            except repository.InvalidRepositoryNameError:
                session.rollback()
                error_text: str
                if cleaned_new_name.lower() == "new":
                    error_text = f'"{cleaned_new_name}" is reserved and cannot be used as a repository name.'
                else:
                    error_text = (
                        f'"{cleaned_new_name}" is not a valid repository name. '
                        "Use letters, digits, hyphens and underscores, starting with a letter or digit."
                    )
                response = self._send_repository_settings(
                    services, session, found, repo_name, cleaned_new_name, error_text, None, None, False, 400
                )
            except repository.RepositoryExistsError:
                session.rollback()
                response = self._send_repository_settings(
                    services,
                    session,
                    found,
                    repo_name,
                    cleaned_new_name,
                    f'There is already a repository named "{cleaned_new_name}".',
                    None,
                    None,
                    False,
                    409,
                )
        else:
            response = self._send_repository_settings(
                services, session, found, repo_name, "", "Enter a repository name.", None, None, False, 400
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def delete_repository(
        self,
        request: Request,
        repo_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        confirm_name: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_repository_administrator(
            request, services, csrf_token, repo_name
        )
        server: server_module.Server = self._require_existing_repository(request, session, repo_name)

        response: Response
        if confirm_name.strip() == repo_name:
            try:
                server.delete_repository(session, repo_name)
            except repository.RepositoryNotFoundError as error:
                raise page_resource.PageRefusedError(404, f"There is no repository named {repo_name}.") from error
            response = RedirectResponse("/repositories", status_code=HTTP_303_SEE_OTHER)
        else:
            response = self._send_repository_settings(
                services,
                session,
                found,
                repo_name,
                repo_name,
                None,
                None,
                f'Type "{repo_name}" to confirm deleting this repository.',
                True,
                400,
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def show_commits(
        self,
        request: Request,
        repo_name: str,
        before_seq: int | None = Query(None, alias="before"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        # the history of a repository, newest first, a page at a time
        found: token_auth_gate.RequestAuth = self._require_repository_reader(request, services, session, repo_name)
        commit_page: types.CommitSummaryHistoryPage = commit_record.CommitRecord.get_commit_summary_page(
            session, repo_name, _COMMITS_PER_PAGE, before_seq
        )
        commits: list[CommitRow] = []
        for commit in commit_page.records:
            commit_row: CommitRow = RepositoriesPage.make_commit_row(repo_name, commit)
            commits.append(commit_row)

        repository_href: str = RepositoriesPage.make_repository_href(repo_name)
        model: CommitsModel = CommitsModel(
            name=repo_name,
            commits=commits,
            older_href=(
                f"{repository_href}/commits?before={commit_page.next_cursor}"
                if commit_page.next_cursor is not None
                else None
            ),
            newest_href=f"{repository_href}/commits" if before_seq is not None else None,
        )
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Repositories", href="/repositories"),
            page_renderer.Crumb(label=repo_name, href=repository_href),
            page_renderer.Crumb(label="Commits"),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, f"{repo_name} commits", "repositories", crumbs)
        return self._send("commits", head, model)

    # ------------------------------------------------------------------------------------------------------------------
    def show_commit(
        self,
        request: Request,
        repo_name: str,
        seq: int,
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
        session: orm.Session = Depends(dependencies.get_session, scope="function"),
    ) -> Response:
        # one commit: who made it and why, what it changed, and where it sits in the chain of commits
        found: token_auth_gate.RequestAuth = self._require_repository_reader(request, services, session, repo_name)
        commit: types.CommitRecord | None = commit_record.CommitRecord.get_commit_by_seq(
            session, repo_name, seq
        )
        if commit is None:
            raise page_resource.PageRefusedError(404, f"There is no commit {seq} in {repo_name}.")

        # what the commit added, removed and changed, capped so massive bootstrap commits stay fast in the browser
        added: list[FileRow] = []
        for file in commit.added[:_MAX_COMMIT_DETAIL_ROWS]:
            added_row: FileRow = RepositoriesPage.make_file_row(repo_name, file, "")
            added.append(added_row)
        removed: list[FileRow] = []
        for file in commit.removed[:_MAX_COMMIT_DETAIL_ROWS]:
            removed_row: FileRow = RepositoriesPage.make_file_row(repo_name, file, "")
            removed.append(removed_row)
        updated: list[UpdatedFileRow] = []
        for updated_file in commit.updated[:_MAX_COMMIT_DETAIL_ROWS]:
            updated_row: UpdatedFileRow = UpdatedFileRow(
                path=updated_file.path,
                old_short_sha256=updated_file.old_sha256[:_SHORT_HASH_LENGTH],
                old_size_text=format_size(updated_file.old_size),
                new_short_sha256=updated_file.new_sha256[:_SHORT_HASH_LENGTH],
                new_size_text=format_size(updated_file.new_size),
            )
            updated.append(updated_row)

        repository_href: str = RepositoriesPage.make_repository_href(repo_name)
        model: CommitModel = CommitModel(
            name=repo_name,
            seq=commit.seq,
            commit_hash=commit.commit_hash,
            parent_commit_hash=commit.parent_commit_hash,
            parent_href=f"{repository_href}/commits/{commit.seq - 1}" if commit.seq > 1 else None,
            txn_uuid=commit.txn_uuid,
            committed_at=commit.committed_at,
            user=commit.user,
            reason=commit.reason,
            added=added,
            removed=removed,
            updated=updated,
            added_count=len(commit.added),
            removed_count=len(commit.removed),
            updated_count=len(commit.updated),
        )
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Repositories", href="/repositories"),
            page_renderer.Crumb(label=repo_name, href=repository_href),
            page_renderer.Crumb(label="Commits", href=f"{repository_href}/commits"),
            page_renderer.Crumb(label=str(seq)),
        ]
        head: page_renderer.PageHead = self._make_head(
            services, found, f"{repo_name} commit {seq}", "repositories", crumbs
        )
        return self._send("commit", head, model)

    # ------------------------------------------------------------------------------------------------------------------
    def _make_repository_row(self, session: orm.Session, repo_name: str) -> RepositoryRow:
        # the version a repository is at, how much is in it now, and its last commit
        seq: int = commit_record.CommitRecord.get_current_seq(session, repo_name)
        totals: object_record.LiveStorageTotals = object_record.ObjectRecord.get_live_storage_totals(
            session, repo_name
        )
        head_commit: types.CommitSummary | None = None
        if seq > 0:
            head_commit = commit_record.CommitRecord.get_commit_summary_by_seq(session, repo_name, seq)
        return RepositoryRow(
            name=repo_name,
            href=RepositoriesPage.make_repository_href(repo_name),
            seq=seq,
            file_count=totals.file_count,
            byte_count=totals.byte_count,
            size_text=format_size(totals.byte_count),
            committed_at=head_commit.committed_at if head_commit is not None else None,
            short_commit_hash=head_commit.commit_hash[:_SHORT_HASH_LENGTH] if head_commit is not None else None,
        )

    # ------------------------------------------------------------------------------------------------------------------
    def _send_new_repository(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        repo_name: str,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Repositories", href="/repositories"),
            page_renderer.Crumb(label="New repository"),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, "New repository", "repositories", crumbs)
        model: NewRepositoryModel = NewRepositoryModel(
            repo_name=repo_name,
            server_base_url=services.config.base_url.rstrip("/"),
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("new_repository", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _require_repository_reader(
        self, request: Request, services: auth_services.AuthServices, session: orm.Session, repo_name: str
    ) -> token_auth_gate.RequestAuth:
        # somebody who may read the repository; whether there is one by that name is only said to them
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        if not found.actor.can(server_auth.PERMISSION_READ, repo_name):
            raise page_resource.PageRefusedError(403, f"You may not read the repository {repo_name}.")
        if repo_name not in dependencies.get_server(request).list_repositories(session):
            raise page_resource.PageRefusedError(404, f"There is no repository named {repo_name}.")
        return found

    # ------------------------------------------------------------------------------------------------------------------
    def _require_existing_repository(
        self, request: Request, session: orm.Session, repo_name: str
    ) -> server_module.Server:
        server: server_module.Server = dependencies.get_server(request)
        if repo_name not in server.list_repositories(session):
            raise page_resource.PageRefusedError(404, f"There is no repository named {repo_name}.")
        return server

    # ------------------------------------------------------------------------------------------------------------------
    def _send_repository_settings(
        self,
        services: auth_services.AuthServices,
        session: orm.Session,
        found: token_auth_gate.RequestAuth,
        repo_name: str,
        rename_value: str,
        rename_error_message: str | None,
        notice_message: str | None,
        error_message: str | None,
        is_delete_dialog_open: bool,
        status_code: int,
    ) -> HTMLResponse:
        summary: RepositoryRow = self._make_repository_row(session, repo_name)
        repository_href: str = RepositoriesPage.make_repository_href(repo_name)
        base_url: str = services.config.base_url.rstrip("/")
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Repositories", href="/repositories"),
            page_renderer.Crumb(label=repo_name, href=repository_href),
            page_renderer.Crumb(label="Settings"),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, f"{repo_name} settings", "repositories", crumbs)
        model: RepositorySettingsModel = RepositorySettingsModel(
            name=repo_name,
            seq=summary.seq,
            file_count=summary.file_count,
            size_text=summary.size_text,
            base_url=base_url,
            repository_href=repository_href,
            clone_command=f"bearpond clone {base_url}/{repo_name}",
            remote_update_hint=f"bearpond remote {base_url}/<new-name>",
            role_access_rows=self._make_role_access_rows(services, repo_name),
            is_server_administrator=found.actor.can(server_auth.PERMISSION_ADMIN),
            rename_action_path=f"{repository_href}/rename",
            rename_value=rename_value,
            rename_error_message=rename_error_message,
            notice_message=notice_message,
            delete_action_path=f"{repository_href}/delete",
            csrf_token=head.user.csrf_token if head.user is not None else "",
            is_delete_dialog_open=is_delete_dialog_open,
            error_message=error_message,
        )
        return self._send("repository_settings", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _make_role_access_rows(self, services: auth_services.AuthServices, repo_name: str) -> list[RoleAccessRow]:
        rows: list[RoleAccessRow] = []
        for rule_index, rule in enumerate(services.config.rules):
            global_labels: list[str] = []
            scoped_labels: list[str] = []
            scoped_grants: list[ScopedGrantChip] = []
            for grant_index, each_grant in enumerate(rule.grants):
                definition: permission_definition.PermissionDefinition | None = services.config.catalog.find_definition(
                    each_grant.permission
                )
                label: str = definition.label if definition is not None else each_grant.permission
                if each_grant.subject is None:
                    if label not in global_labels:
                        global_labels.append(label)
                elif each_grant.subject_kind == server_auth.SUBJECT_KIND_REPOSITORY and each_grant.subject == repo_name:
                    if label not in scoped_labels:
                        scoped_labels.append(label)
                        scoped_grants.append(
                            ScopedGrantChip(label=label, rule_index=rule_index, grant_index=grant_index)
                        )
            if global_labels:
                rows.append(
                    RoleAccessRow(
                        role_name=rule.role_name,
                        permission_labels=global_labels,
                        is_repository_scoped=False,
                    )
                )
            if scoped_labels:
                rows.append(
                    RoleAccessRow(
                        role_name=rule.role_name,
                        permission_labels=scoped_labels,
                        scoped_grants=scoped_grants,
                        is_repository_scoped=True,
                    )
                )
        return rows


# ----------------------------------------------------------------------------------------------------------------------
def format_size(byte_count: int) -> str:
    # a size as people read it, in powers of 1024
    units: list[str] = ["B", "KB", "MB", "GB", "TB"]
    size: float = float(byte_count)
    unit_index: int = 0
    while size >= 1024 and unit_index < len(units) - 1:
        size = size / 1024
        unit_index += 1
    text: str = f"{byte_count} B" if unit_index == 0 else f"{size:.1f} {units[unit_index]}"
    return text


# ----------------------------------------------------------------------------------------------------------------------
def quote_path(path: str) -> str:
    # a path in a link, with its slashes and the equal signs of hive partitions left as they are, so it reads plainly
    return quote(path, safe="/=")

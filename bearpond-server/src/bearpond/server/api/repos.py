from fastapi import APIRouter, Depends
from sqlalchemy import orm

from bearpond.protocol import types
from .. import commit_record
from .. import object_record
from .. import repository
from .. import server as server_module
from .. import server_auth
from .. import token_auth_gate
from . import dependencies

router: APIRouter = APIRouter(prefix="/repos", tags=["repos"])


# ----------------------------------------------------------------------------------------------------------------------
def build_repository_summary(session: orm.Session, repo_name: str) -> types.RepositorySummary:
    # the version a repository is at, its live file and byte counts, and the summary of its latest commit
    seq: int = commit_record.CommitRecord.get_current_seq(session, repo_name)
    totals: object_record.LiveStorageTotals = object_record.ObjectRecord.get_live_storage_totals(session, repo_name)
    head_commit: types.CommitRecord | None = None
    if seq > 0:
        head_commit = commit_record.CommitRecord.get_commit_by_seq(session, repo_name, seq)
    latest_commit: types.CommitSummary | None = None
    if head_commit is not None:
        latest_commit = commit_record.CommitRecord.make_commit_summary(head_commit)
    result: types.RepositorySummary = types.RepositorySummary(
        name=repo_name,
        seq=seq,
        file_count=totals.file_count,
        byte_count=totals.byte_count,
        latest_commit=latest_commit,
    )
    return result


# ----------------------------------------------------------------------------------------------------------------------
@router.get("")
def list_repositories(
    found: token_auth_gate.RequestAuth = Depends(dependencies.require_user),
    session: orm.Session = Depends(dependencies.get_session, scope="function"),
    server: server_module.Server = Depends(dependencies.get_server),
) -> list[types.RepositoryInfo]:
    # only the repositories that the person may read
    repos: list[types.RepositoryInfo] = []
    for name in server.list_repositories(session):
        if found.actor.can(server_auth.PERMISSION_READ, name):
            repo_info: types.RepositoryInfo = types.RepositoryInfo(name=name)
            repos.append(repo_info)
    return repos


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/{repo_name}", dependencies=[Depends(dependencies.require_read)])
def get_repository_summary(
    repo_name: str,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.RepositorySummary:
    return build_repository_summary(repo.session, repo.name)


# ----------------------------------------------------------------------------------------------------------------------
@router.post("", status_code=201)
def create_repository(
    request: types.CreateRepositoryRequest,
    found: token_auth_gate.RequestAuth = Depends(dependencies.require_admin),
    session: orm.Session = Depends(dependencies.get_session, scope="function"),
    server: server_module.Server = Depends(dependencies.get_server),
) -> types.RepositoryInfo:
    server.create_repository(session, request.name)
    return types.RepositoryInfo(name=request.name)

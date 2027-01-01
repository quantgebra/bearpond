from fastapi import APIRouter, Depends
from sqlalchemy import orm

from bearpond_protocol import types
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from .. import token_auth_gate
from . import dependencies

router: APIRouter = APIRouter(prefix="/repos", tags=["repos"])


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
    server: server_module.Server = Depends(dependencies.get_server),
) -> types.RepositorySummary:
    return server.get_repository_summary(repo.session, repo.name)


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


# ----------------------------------------------------------------------------------------------------------------------
@router.patch("/{repo_name}")
def rename_repository(
    repo_name: str,
    request: types.RenameRepositoryRequest,
    found: token_auth_gate.RequestAuth = Depends(dependencies.require_repository_admin),
    session: orm.Session = Depends(dependencies.get_session, scope="function"),
    server: server_module.Server = Depends(dependencies.get_server),
) -> types.RepositoryInfo:
    renamed: repository.Repository = server.rename_repository(session, repo_name, request.name)
    return types.RepositoryInfo(name=renamed.name)


# ----------------------------------------------------------------------------------------------------------------------
@router.delete("/{repo_name}", status_code=204)
def delete_repository(
    repo_name: str,
    found: token_auth_gate.RequestAuth = Depends(dependencies.require_repository_admin),
    session: orm.Session = Depends(dependencies.get_session, scope="function"),
    server: server_module.Server = Depends(dependencies.get_server),
) -> None:
    server.delete_repository(session, repo_name)

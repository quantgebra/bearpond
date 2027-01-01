from collections.abc import Iterator

from fastapi import Depends, Request
from sqlalchemy import orm

from bearpond_server import auth_services
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from .. import token_auth_gate


# ----------------------------------------------------------------------------------------------------------------------
def get_server(request: Request) -> server_module.Server:
    srv: server_module.Server = request.app.state.bearpond_server
    return srv


# ----------------------------------------------------------------------------------------------------------------------
def get_auth_gate(request: Request) -> token_auth_gate.TokenAuthGate:
    gate: token_auth_gate.TokenAuthGate = request.app.state.bearpond_auth_gate
    return gate


# ----------------------------------------------------------------------------------------------------------------------
def get_session(srv: server_module.Server = Depends(get_server)) -> Iterator[orm.Session]:
    with orm.Session(srv.engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


# ----------------------------------------------------------------------------------------------------------------------
def get_auth_services(
    srv: server_module.Server = Depends(get_server),
    session: orm.Session = Depends(get_session, scope="function"),
) -> auth_services.AuthServices:
    return srv.auth.bind(session)


# ----------------------------------------------------------------------------------------------------------------------
def get_repository(
    repo_name: str,
    srv: server_module.Server = Depends(get_server),
    session: orm.Session = Depends(get_session, scope="function"),
) -> repository.Repository:
    return srv.get_repository(session, repo_name)


# ----------------------------------------------------------------------------------------------------------------------
def require_user(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate(request).require_api_actor(request, services)


# ----------------------------------------------------------------------------------------------------------------------
def require_read(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate(request).check_api_permission(request, services, server_auth.PERMISSION_READ, "repo_name")


# ----------------------------------------------------------------------------------------------------------------------
def require_write(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate(request).check_api_permission(request, services, server_auth.PERMISSION_WRITE, "repo_name")


# ----------------------------------------------------------------------------------------------------------------------
def require_admin(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate(request).check_api_permission(request, services, server_auth.PERMISSION_ADMIN)


# ----------------------------------------------------------------------------------------------------------------------
def require_repository_admin(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate(request).check_api_permission(request, services, server_auth.PERMISSION_ADMIN, "repo_name")

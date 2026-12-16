from collections.abc import Iterator

from fastapi import Depends, Request
from sqlalchemy import orm

from .. import auth_services
from .. import repository
from .. import server as server_module
from .. import server_auth
from .. import token_auth_gate


# ----------------------------------------------------------------------------------------------------------------------
def get_server() -> server_module.Server:
    return server_module.get_server()


# ----------------------------------------------------------------------------------------------------------------------
def get_session() -> Iterator[orm.Session]:
    server: server_module.Server = server_module.get_server()
    with orm.Session(server.engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


# ----------------------------------------------------------------------------------------------------------------------
def get_auth_services(
    session: orm.Session = Depends(get_session, scope="function"),
) -> auth_services.AuthServices:
    return server_module.get_server().auth.bind(session)


# ----------------------------------------------------------------------------------------------------------------------
def get_repository(
    repo_name: str, session: orm.Session = Depends(get_session, scope="function")
) -> repository.Repository:
    return server_module.get_server().get_repository(session, repo_name)


# ----------------------------------------------------------------------------------------------------------------------
def get_auth_gate() -> token_auth_gate.TokenAuthGate:
    return server_module.get_server().auth.gate


# ----------------------------------------------------------------------------------------------------------------------
def require_user(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate().require_api_actor(request, services)


# ----------------------------------------------------------------------------------------------------------------------
def require_read(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate().check_api_permission(request, services, server_auth.PERMISSION_READ, "repo_name")


# ----------------------------------------------------------------------------------------------------------------------
def require_write(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate().check_api_permission(request, services, server_auth.PERMISSION_WRITE, "repo_name")


# ----------------------------------------------------------------------------------------------------------------------
def require_admin(
    request: Request, services: auth_services.AuthServices = Depends(get_auth_services)
) -> token_auth_gate.RequestAuth:
    return get_auth_gate().check_api_permission(request, services, server_auth.PERMISSION_ADMIN)

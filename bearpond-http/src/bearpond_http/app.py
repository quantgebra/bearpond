from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_500_INTERNAL_SERVER_ERROR,
)

from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from bearpond_server import transaction
from bearpond_server import utils
from . import auth_router
from . import token_auth_gate
from .api import commits, dependencies, files, health, manifest, mcp, repos, skills, transactions, version
from .ui import pages


# ----------------------------------------------------------------------------------------------------------------------
def make_auth_gate(srv: server_module.Server) -> token_auth_gate.TokenAuthGate:
    is_https_base_url: bool = srv.config.auth.base_url.startswith("https://")
    result: token_auth_gate.TokenAuthGate = token_auth_gate.TokenAuthGate(
        srv.config.static_token,
        server_auth.SESSION_COOKIE_NAME,
        True if is_https_base_url else None,
    )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def attach_server(application: FastAPI, srv: server_module.Server) -> None:
    application.state.bearpond_server = srv
    application.state.bearpond_auth_gate = make_auth_gate(srv)


# ----------------------------------------------------------------------------------------------------------------------
def create_app(srv: server_module.Server, owns_server: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(active_app: FastAPI) -> AsyncIterator[None]:
        active_server: server_module.Server = active_app.state.bearpond_server
        active_server.auth.start()
        try:
            yield
        finally:
            if owns_server:
                active_server.close()

    application: FastAPI = FastAPI(lifespan=lifespan)
    attach_server(application, srv)

    application.include_router(version.router)
    application.include_router(health.router)
    auth_endpoints: auth_router.AuthRouter = auth_router.AuthRouter(
        dependencies.get_auth_services,
        dependencies.get_auth_gate,
        "/auth",
        "/login",
        dependencies.get_server,
    )
    application.include_router(auth_endpoints.router)
    application.include_router(repos.router)
    application.include_router(commits.router)
    application.include_router(transactions.router)
    application.include_router(manifest.router)
    application.include_router(files.router)
    application.include_router(mcp.router)
    application.include_router(skills.router)
    pages.mount_pages(application)
    _register_exception_handlers(application)
    return application


# ----------------------------------------------------------------------------------------------------------------------
def _register_exception_handlers(application: FastAPI) -> None:
    # maps plain domain exceptions to HTTP responses in one place so domain modules never know FastAPI exists
    @application.exception_handler(transaction.TransactionNotFoundError)
    def handle_transaction_not_found(
        request: Request, exc: transaction.TransactionNotFoundError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @application.exception_handler(transaction.TransactionValidationError)
    def handle_transaction_validation_error(
        request: Request, exc: transaction.TransactionValidationError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    @application.exception_handler(transaction.TransactionConflictError)
    def handle_transaction_conflict(
        request: Request, exc: transaction.TransactionConflictError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_409_CONFLICT, content={"detail": str(exc)})

    @application.exception_handler(repository.RepositoryNotFoundError)
    def handle_repository_not_found(
        request: Request, exc: repository.RepositoryNotFoundError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @application.exception_handler(repository.RepositoryExistsError)
    def handle_repository_exists(
        request: Request, exc: repository.RepositoryExistsError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_409_CONFLICT, content={"detail": str(exc)})

    @application.exception_handler(repository.InvalidRepositoryNameError)
    def handle_invalid_repository_name(
        request: Request, exc: repository.InvalidRepositoryNameError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    @application.exception_handler(repository.FileNotFoundInRepositoryError)
    def handle_file_not_found_in_repository(
        request: Request, exc: repository.FileNotFoundInRepositoryError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @application.exception_handler(repository.RepositoryError)
    def handle_repository_error(
        request: Request, exc: repository.RepositoryError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_500_INTERNAL_SERVER_ERROR, content={"detail": str(exc)})

    @application.exception_handler(utils.InvalidPathError)
    def handle_invalid_path(
        request: Request, exc: utils.InvalidPathError
    ) -> JSONResponse:
        return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

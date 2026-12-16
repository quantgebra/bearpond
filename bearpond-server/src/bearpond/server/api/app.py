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

from .. import auth_router, repository, server as server_module, transaction, utils
from ..ui import pages
from . import commits, dependencies, files, health, manifest, mcp, repos, skills, transactions, version


# ----------------------------------------------------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # the metadata store (Postgres/SQLite) is the source of truth and recovers itself; no startup reconciliation is
    # required now that exported manifest files and staging directories have been removed; what authentication needs
    # at startup is to say how the first administrator gets in, when the server has nobody who can log in yet
    server_module.get_server().auth.start()
    yield


app: FastAPI = FastAPI(lifespan=lifespan)
app.include_router(version.router)
app.include_router(health.router)
auth_endpoints: auth_router.AuthRouter = auth_router.AuthRouter(
    dependencies.get_auth_services, dependencies.get_auth_gate, "/auth", "/login"
)
app.include_router(auth_endpoints.router)
app.include_router(repos.router)
app.include_router(commits.router)
app.include_router(transactions.router)
app.include_router(manifest.router)
app.include_router(files.router)
app.include_router(mcp.router)
app.include_router(skills.router)
pages.mount_pages(app)


# ----------------------------------------------------------------------------------------------------------------------
# maps Transaction's plain domain exceptions to HTTP responses, in one place, so the route handlers never need to know
# these exceptions exist — this is what makes Transaction usable and testable without any of FastAPI in the picture
@app.exception_handler(transaction.TransactionNotFoundError)
def handle_transaction_not_found(request: Request, exc: transaction.TransactionNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_404_NOT_FOUND, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
@app.exception_handler(transaction.TransactionValidationError)
def handle_transaction_validation_error(request: Request, exc: transaction.TransactionValidationError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
@app.exception_handler(transaction.TransactionConflictError)
def handle_transaction_conflict(request: Request, exc: transaction.TransactionConflictError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_409_CONFLICT, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
# a RepositoryNotFoundError is a client-side 404; any other RepositoryError means the lake's own bookkeeping is
# broken — surface it as a 500 so a client fails loudly instead of mistaking corruption for an empty lake
@app.exception_handler(repository.RepositoryNotFoundError)
def handle_repository_not_found(request: Request, exc: repository.RepositoryNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_404_NOT_FOUND, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
@app.exception_handler(repository.RepositoryExistsError)
def handle_repository_exists(request: Request, exc: repository.RepositoryExistsError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_409_CONFLICT, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
@app.exception_handler(repository.InvalidRepositoryNameError)
def handle_invalid_repository_name(request: Request, exc: repository.InvalidRepositoryNameError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
@app.exception_handler(repository.RepositoryError)
def handle_repository_error(request: Request, exc: repository.RepositoryError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_500_INTERNAL_SERVER_ERROR, content={"detail": str(exc)})


# ----------------------------------------------------------------------------------------------------------------------
@app.exception_handler(utils.InvalidPathError)
def handle_invalid_path(request: Request, exc: utils.InvalidPathError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

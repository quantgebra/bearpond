import asyncio
import hashlib
import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI
import pytest
import sqlalchemy
import uvicorn
from testcontainers.community import postgres
from sqlalchemy import orm

from bearpond_client import workspace_store
from bearpond_http import app as http_app
from bearpond_protocol import types
from bearpond_server import config
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import transaction

REPO_NAME: str = "testrepo"


# ======================================================================================================================
class ServerSlot:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, srv: server_module.Server) -> None:
        self.current: server_module.Server = srv
        self.application: FastAPI = http_app.create_app(srv)

    # ------------------------------------------------------------------------------------------------------------------
    def replace(self, srv: server_module.Server) -> None:
        previous: server_module.Server = self.current
        self.current = srv
        http_app.attach_server(self.application, srv)
        previous.close()

    # ------------------------------------------------------------------------------------------------------------------
    def close(self) -> None:
        self.current.close()


# ----------------------------------------------------------------------------------------------------------------------
def sha256_hex(content: bytes) -> types.Sha256:
    return types.Sha256(hashlib.sha256(content).hexdigest())


# ----------------------------------------------------------------------------------------------------------------------
def file_meta(rel_path: str, content: bytes) -> types.FileMetadata:
    # builds the wire shape a client would send for a file with the given content
    return types.FileMetadata(path=rel_path, sha256=sha256_hex(content), size=len(content))


# ----------------------------------------------------------------------------------------------------------------------
def commit_files(repo: repository.Repository, files: dict[str, bytes]) -> types.CommitResponse:
    # drives files through the full transaction machinery — the standard way tests set up lake state
    added: list[types.FileMetadata] = []
    for path, content in files.items():
        added.append(file_meta(path, content))
    txn: transaction.Transaction = repo.begin_transaction(types.TransactionManifest(added=added))
    for path, content in files.items():
        upload_bytes(repo, txn, path, content)
    result: types.CommitResponse = repo.commit(txn)
    repo.session.commit()
    return result


# ----------------------------------------------------------------------------------------------------------------------
def remove_files(repo: repository.Repository, files: dict[str, bytes]) -> types.CommitResponse:
    # a removal-only transaction over files known to be in the lake with the given content
    removed: list[types.FileMetadata] = []
    for path, content in files.items():
        removed.append(file_meta(path, content))
    txn: transaction.Transaction = repo.begin_transaction(types.TransactionManifest(removed=removed))
    result: types.CommitResponse = repo.commit(txn)
    repo.session.commit()
    return result


# ----------------------------------------------------------------------------------------------------------------------
def object_path(repo: repository.Repository, content: bytes) -> Path:
    # where the object store keeps the given content — the name is the hash
    return repo.object_store.get_location_for_address(sha256_hex(content))


# ----------------------------------------------------------------------------------------------------------------------
def current_manifest(repo: repository.Repository) -> types.Manifest | None:
    # the manifest at the lake's current seq — None on a never-committed lake
    return repo.get_manifest(repo.get_current_seq())


# ----------------------------------------------------------------------------------------------------------------------
async def one_chunk_stream(data: bytes) -> AsyncIterator[bytes]:
    yield data


# ----------------------------------------------------------------------------------------------------------------------
def upload_bytes(
    repo: repository.Repository, txn: transaction.Transaction, rel_path: str, data: bytes
) -> types.FileMetadata:
    # Repository.upload_file is async (it streams the request body); tests drive it synchronously
    return asyncio.run(repo.upload_file(txn, rel_path, one_chunk_stream(data)))


# ----------------------------------------------------------------------------------------------------------------------
@contextmanager
def running_server(srv: server_module.Server, application: FastAPI | None = None) -> Iterator[str]:
    # a real uvicorn on a loopback port, lifespan included — the sync httpx client can't ride an ASGI transport,
    # so HTTP-level tests exercise the actual stack instead of a test double
    sock: socket.socket = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port: int = sock.getsockname()[1]
    sock.close()

    active_app: FastAPI = application if application is not None else http_app.create_app(srv)
    uvicorn_server: uvicorn.Server = uvicorn.Server(
        uvicorn.Config(active_app, host="127.0.0.1", port=port, log_level="error")
    )
    thread: threading.Thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()

    try:
        deadline: float = time.monotonic() + 10
        while not uvicorn_server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        uvicorn_server.should_exit = True
        thread.join(timeout=5)


# ----------------------------------------------------------------------------------------------------------------------
def write_workspace_config(workdir: Path, server: str, repo: str = REPO_NAME) -> None:
    # bind workdir to a remote server and repository in .bearpond/workspace.sqlite as clone would
    store: workspace_store.WorkspaceStore = workspace_store.WorkspaceStore(workdir)
    store.save_remote_config(server, repo)


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    # the server's repos root — one subdirectory per repository
    root: Path = tmp_path / "repos"
    root.mkdir(parents=True)
    return root


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    # one throwaway PostgreSQL for the whole run; skipped where there is no docker to start it with
    try:
        container: postgres.PostgresContainer = postgres.PostgresContainer("postgres:17-alpine", driver="psycopg")
        container.start()
    except Exception as error:
        pytest.skip(f"no PostgreSQL to test with: {error}")
    try:
        yield container.get_connection_url()
    finally:
        container.stop()


# ----------------------------------------------------------------------------------------------------------------------
def empty_postgres_tables(database_url: str) -> None:
    # every test starts with nothing in the tables, whoever made them
    engine: sqlalchemy.Engine = sqlalchemy.create_engine(database_url)
    with engine.begin() as connection:
        table_names: list[str] = []
        for schema_name in ("bearpond", "auth"):
            for table_name in sqlalchemy.inspect(connection).get_table_names(schema=schema_name):
                if not table_name.endswith("_alembic_version"):
                    table_names.append(f"{schema_name}.{table_name}")
        if table_names:
            connection.execute(sqlalchemy.text(f"TRUNCATE {', '.join(table_names)} RESTART IDENTITY CASCADE"))
    engine.dispose()


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def server_slot(
    request: pytest.FixtureRequest, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ServerSlot]:
    monkeypatch.delenv("BEARPOND_TOKEN", raising=False)
    database_url: str | None = None
    if request.param == "postgres":
        database_url = request.getfixturevalue("postgres_url")
    srv: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=repo_root / "bearpond.sqlite",
            object_store_root=repo_root / "objects",
            database_url=database_url,
        )
    )
    slot: ServerSlot = ServerSlot(srv)
    yield slot
    slot.close()
    if database_url is not None:
        empty_postgres_tables(database_url)


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def repo(server_slot: ServerSlot) -> Iterator[repository.Repository]:
    session: orm.Session = orm.Session(server_slot.current.engine, expire_on_commit=False)
    instance: repository.Repository = server_slot.current.create_repository(session, REPO_NAME)
    session.commit()
    yield instance
    session.close()


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def reconfigure(
    repo_root: Path, server_slot: ServerSlot, repo: repository.Repository
) -> Callable[[str | None, config.AuthSettings | None], None]:
    # replaces the server bound to the test's FastAPI app with one carrying the given static token and auth settings
    # over the same underlying storage
    database_url: str = server_slot.current.engine.url.render_as_string(hide_password=False)

    def replace_server(static_token: str | None, auth: config.AuthSettings | None) -> None:
        replacement: server_module.Server = server_module.Server(
            config.ServerConfig(
                db_path=repo_root / "bearpond.sqlite",
                object_store_root=repo_root / "objects",
                database_url=database_url,
                auth=auth or config.AuthSettings(),
                static_token=static_token,
            )
        )
        server_slot.replace(replacement)

    return replace_server


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def live_server(server_slot: ServerSlot, repo: repository.Repository) -> Iterator[str]:
    with running_server(server_slot.current, server_slot.application) as url:
        yield url

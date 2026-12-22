import argparse
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import orm

import conftest
from bearpond_http import cli
from bearpond_server import config
from bearpond_server import server as server_module

SERVER_YAML: str = """auth:
  mode: enforced
  base_url: http://127.0.0.1:8800
"""


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # a folder with a server.yaml in it, as a deploy writes one, and nothing about the server in the environment
    folder: Path = tmp_path / "config"
    folder.mkdir()
    (folder / "server.yaml").write_text(SERVER_YAML, encoding="utf-8")
    for env_var in [
        cli.CONFIG_DIR_ENV_VAR,
        cli.STATIC_TOKEN_ENV_VAR,
        cli.DATABASE_URL_ENV_VAR,
        cli.AUTH_MODE_ENV_VAR,
        cli.BASE_URL_ENV_VAR,
        cli.HOST_ENV_VAR,
        cli.PORT_ENV_VAR,
    ]:
        monkeypatch.delenv(env_var, raising=False)
    return folder


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def enforced_url(config_dir: Path) -> Iterator[str]:
    srv: server_module.Server = server_module.Server(cli.resolve_server_config(config_dir))
    try:
        with conftest.running_server(srv) as url:
            yield url
    finally:
        srv.close()


# ----------------------------------------------------------------------------------------------------------------------
def test_01_the_health_check_answers_before_anyone_has_logged_in(enforced_url: str) -> None:
    with httpx.Client(base_url=enforced_url, timeout=30.0) as client:
        health: httpx.Response = client.get("/health")
        repositories: httpx.Response = client.get("/repos")

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert repositories.status_code == 401


# ----------------------------------------------------------------------------------------------------------------------
def test_02_the_settings_are_those_of_the_folder_given_or_named_by_the_environment(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_dir: Path = tmp_path / "other"
    other_dir.mkdir()
    (other_dir / "server.yaml").write_text("db_path: elsewhere.sqlite\n", encoding="utf-8")
    monkeypatch.setenv(cli.CONFIG_DIR_ENV_VAR, str(other_dir))

    from_environment: config.ServerConfig = cli.resolve_server_config(None)
    from_option: config.ServerConfig = cli.resolve_server_config(config_dir)

    assert from_environment.db_path == other_dir / "elsewhere.sqlite"
    assert from_option.db_path == config_dir / "bearpond.sqlite"
    assert from_option.auth.mode == "enforced"


# ----------------------------------------------------------------------------------------------------------------------
def test_03_the_database_address_and_the_shared_token_come_from_the_environment(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(cli.DATABASE_URL_ENV_VAR, "postgresql+psycopg://bearpond:secret@db.internal/bearpond")
    monkeypatch.setenv(cli.STATIC_TOKEN_ENV_VAR, "shared-token")

    server_config: config.ServerConfig = cli.resolve_server_config(config_dir)

    assert server_config.database_url == "postgresql+psycopg://bearpond:secret@db.internal/bearpond"
    assert server_config.static_token == "shared-token"


# ----------------------------------------------------------------------------------------------------------------------
def test_04_without_a_folder_there_is_nothing_to_run(config_dir: Path) -> None:
    with pytest.raises(SystemExit, match="--config-dir"):
        cli.resolve_server_config(None)


# ----------------------------------------------------------------------------------------------------------------------
def test_05_the_person_who_runs_the_server_makes_links_with_the_auth_command(
    config_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first_exit_code: int = cli.cmd_auth(argparse.Namespace(config_dir=config_dir, auth_args=["first-administrator"]))
    first_printed: str = capsys.readouterr().out
    invite_exit_code: int = cli.cmd_auth(
        argparse.Namespace(config_dir=config_dir, auth_args=["create-invite", "carol"])
    )
    invite_printed: str = capsys.readouterr().out
    unknown_exit_code: int = cli.cmd_auth(argparse.Namespace(config_dir=config_dir, auth_args=["reset-link", "nobody"]))

    assert first_exit_code == 0
    assert "http://127.0.0.1:8800/invite/" in first_printed
    assert invite_exit_code == 0
    assert 'The account "carol" is made.' in invite_printed
    assert unknown_exit_code == 1


# ----------------------------------------------------------------------------------------------------------------------
def test_06_bearpond_server_domain_imports_no_http_or_web_packages() -> None:
    # importing the domain package must never load FastAPI, Starlette, Uvicorn, Jinja2, barnowl_http, or bearpond_http,
    # and bearpond_server exposes no cli module of its own
    check_code: str = (
        "import importlib.util, sys\n"
        "import bearpond_server\n"
        "import bearpond_server.auth_services\n"
        "import bearpond_server.auth_tool\n"
        "import bearpond_server.config\n"
        "import bearpond_server.repository\n"
        "import bearpond_server.server_auth\n"
        "assert importlib.util.find_spec('bearpond_server.cli') is None\n"
        "forbidden = ('fastapi', 'starlette', 'uvicorn', 'jinja2', 'barnowl_http', 'bearpond_http')\n"
        "loaded = [name for name in sys.modules if any(name == f or name.startswith(f + '.') for f in forbidden)]\n"
        "assert not loaded, f'domain imported web modules: {loaded}'\n"
    )
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, "-c", check_code], capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr


# ----------------------------------------------------------------------------------------------------------------------
def test_07_two_independent_servers_and_http_apps_coexist_in_one_process(tmp_path: Path) -> None:
    srv_a: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=tmp_path / "a" / "bearpond.sqlite",
            object_store_root=tmp_path / "a" / "objects",
        )
    )
    srv_b: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=tmp_path / "b" / "bearpond.sqlite",
            object_store_root=tmp_path / "b" / "objects",
        )
    )
    try:
        with orm.Session(srv_a.engine, expire_on_commit=False) as session_a:
            srv_a.create_repository(session_a, "only-on-a")
            session_a.commit()
        with orm.Session(srv_b.engine, expire_on_commit=False) as session_b:
            srv_b.create_repository(session_b, "only-on-b")
            session_b.commit()

        with conftest.running_server(srv_a) as url_a, conftest.running_server(srv_b) as url_b:
            repos_a: list[dict[str, str]] = httpx.get(f"{url_a}/repos", timeout=10.0).json()
            repos_b: list[dict[str, str]] = httpx.get(f"{url_b}/repos", timeout=10.0).json()

        assert [r["name"] for r in repos_a] == ["only-on-a"]
        assert [r["name"] for r in repos_b] == ["only-on-b"]
    finally:
        srv_a.close()
        srv_b.close()


# ----------------------------------------------------------------------------------------------------------------------
def test_08_an_empty_data_folder_and_environment_overrides_configure_a_container_without_server_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir: Path = tmp_path / "data"
    data_dir.mkdir()
    for env_var in [
        cli.CONFIG_DIR_ENV_VAR,
        cli.STATIC_TOKEN_ENV_VAR,
        cli.DATABASE_URL_ENV_VAR,
        cli.AUTH_MODE_ENV_VAR,
        cli.BASE_URL_ENV_VAR,
    ]:
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv(cli.CONFIG_DIR_ENV_VAR, str(data_dir))
    monkeypatch.setenv(cli.AUTH_MODE_ENV_VAR, "enforced")
    monkeypatch.setenv(cli.BASE_URL_ENV_VAR, "https://bearpond.quantelligent.ai")

    resolved: config.ServerConfig = cli.resolve_server_config(None)

    assert resolved.db_path == data_dir / "bearpond.sqlite"
    assert resolved.object_store_root == data_dir / "objects"
    assert resolved.auth.mode == "enforced"
    assert resolved.auth.base_url == "https://bearpond.quantelligent.ai"

    with pytest.raises(FileNotFoundError):
        config.load_server_config(tmp_path / "missing")

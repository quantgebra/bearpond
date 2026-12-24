import argparse
import dataclasses
import logging
import os
import sys
from pathlib import Path

from fastapi import FastAPI
import uvicorn

from bearpond_server import auth_tool
from bearpond_server import config
from bearpond_server import server as server_module
from . import app as app_module

CONFIG_DIR_ENV_VAR: str = "BEARPOND_CONFIG_DIR"
STATIC_TOKEN_ENV_VAR: str = "BEARPOND_TOKEN"
# the database the server keeps everything in, when it is not the one in server.yaml: a PostgreSQL address has a
# password in it, which belongs in the environment of the process rather than in a file
DATABASE_URL_ENV_VAR: str = "BEARPOND_DATABASE_URL"
AUTH_MODE_ENV_VAR: str = "BEARPOND_AUTH_MODE"
BASE_URL_ENV_VAR: str = "BEARPOND_BASE_URL"
HOST_ENV_VAR: str = "BEARPOND_HOST"
PORT_ENV_VAR: str = "BEARPOND_PORT"
CONFIG_DIR_HELP: str = f"the folder that holds server.yaml or server data (default: ${CONFIG_DIR_ENV_VAR})"


# ----------------------------------------------------------------------------------------------------------------------
def resolve_server_config(cli_config_dir: Path | None) -> config.ServerConfig:
    # the settings in server.yaml of the folder given (or defaults when server.yaml is absent), overlaid with
    # environment overrides for container and production deployments
    env_config_dir: str | None = os.environ.get(CONFIG_DIR_ENV_VAR)
    config_dir: Path | None = Path(env_config_dir).expanduser().resolve() if env_config_dir else None
    if cli_config_dir is not None:
        config_dir = cli_config_dir.expanduser().resolve()
    if config_dir is None:
        raise SystemExit(f"error: give --config-dir, or set {CONFIG_DIR_ENV_VAR}")

    static_token: str | None = os.environ.get(STATIC_TOKEN_ENV_VAR) or None
    server_config: config.ServerConfig = config.load_server_config(config_dir, static_token)

    database_url: str | None = os.environ.get(DATABASE_URL_ENV_VAR)
    if database_url:
        server_config = dataclasses.replace(server_config, database_url=database_url)

    auth_settings: config.AuthSettings = server_config.auth
    env_auth_mode: str = (os.environ.get(AUTH_MODE_ENV_VAR) or "").strip()
    if env_auth_mode != "":
        if env_auth_mode not in config.AUTH_MODES:
            raise ValueError(f"{AUTH_MODE_ENV_VAR} must be one of {config.AUTH_MODES}, not {env_auth_mode}")
        auth_settings = dataclasses.replace(auth_settings, mode=env_auth_mode)

    env_base_url: str = (os.environ.get(BASE_URL_ENV_VAR) or "").strip()
    if env_base_url != "":
        auth_settings = dataclasses.replace(auth_settings, base_url=env_base_url, is_base_url_configured=True)

    if auth_settings != server_config.auth:
        server_config = dataclasses.replace(server_config, auth=auth_settings)
    return server_config


# ----------------------------------------------------------------------------------------------------------------------
def create_app_from_env() -> FastAPI:
    # ASGI factory for `uvicorn --factory bearpond_http.cli:create_app_from_env`
    srv: server_module.Server = server_module.Server(resolve_server_config(None))
    return app_module.create_app(srv, owns_server=True)


# ----------------------------------------------------------------------------------------------------------------------
def cmd_serve(args: argparse.Namespace) -> int:
    # the server runs until it is stopped; what it logs, the link for the first administrator among it, goes to the
    # standard error with the time in front, for the log file that whoever started it keeps
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    srv: server_module.Server = server_module.Server(resolve_server_config(args.config_dir))
    application: FastAPI = app_module.create_app(srv, owns_server=True)
    uvicorn.run(application, host=args.host, port=args.port, log_config=None)
    return 0


# ----------------------------------------------------------------------------------------------------------------------
def cmd_auth(args: argparse.Namespace) -> int:
    # what the person who runs the server does when nobody can log in: the library's program, on the server's database
    srv: server_module.Server = server_module.Server(resolve_server_config(args.config_dir))
    try:
        tool: auth_tool.AuthTool = auth_tool.AuthTool(srv.auth, srv.engine, print)
        exit_code: int = tool.run(args.auth_args)
    finally:
        srv.close()
    return exit_code


# ----------------------------------------------------------------------------------------------------------------------
def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Bearpond HTTP server")
    subparsers: argparse._SubParsersAction = parser.add_subparsers(dest="command", required=True)

    default_host: str = (os.environ.get(HOST_ENV_VAR) or "").strip() or "127.0.0.1"
    raw_env_port: str = (os.environ.get(PORT_ENV_VAR) or "").strip()
    default_port: int = int(raw_env_port) if raw_env_port != "" else 8000

    serve_parser: argparse.ArgumentParser = subparsers.add_parser("serve", help="Run the HTTP server")
    serve_parser.add_argument("--config-dir", type=Path, default=None, help=CONFIG_DIR_HELP)
    serve_parser.add_argument("--host", default=default_host, help="the address to listen on (default: 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=default_port, help="the port to listen on (default: 8000)")
    serve_parser.set_defaults(func=cmd_serve)

    auth_parser: argparse.ArgumentParser = subparsers.add_parser(
        "auth",
        help="Make an account, a link to choose a new password, or the first administrator's link: "
        "auth {create-invite,reset-link,first-administrator} ...",
    )
    auth_parser.add_argument("--config-dir", type=Path, default=None, help=CONFIG_DIR_HELP)
    auth_parser.add_argument("auth_args", nargs=argparse.REMAINDER, help="the command and its arguments")
    auth_parser.set_defaults(func=cmd_auth)

    args: argparse.Namespace = parser.parse_args()
    sys.exit(args.func(args))


# ----------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    main()

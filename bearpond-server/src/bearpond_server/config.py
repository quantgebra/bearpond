from dataclasses import dataclass, field
from pathlib import Path

import yaml

AUTH_MODES: list[str] = ["none", "enforced"]
DEFAULT_BASE_URL: str = "http://127.0.0.1:8000"


# ======================================================================================================================
@dataclass
class AuthSettings:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    # "none" lets everyone in (for local use), "enforced" makes people log in
    mode: str = "none"
    # the address that people reach the server at, which invitation links and login redirects are made from
    base_url: str = DEFAULT_BASE_URL
    # whether base_url was explicitly configured (via server.yaml or BEARPOND_BASE_URL) rather than left at default
    is_base_url_configured: bool = False
    # how long a login lasts
    session_duration_minutes: int = 480
    # the folder that legacy file client secrets of OIDC providers are imported from; None puts it next to db_path
    secrets_dir: Path | None = None


# ======================================================================================================================
@dataclass
class ServerConfig:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    # path to the server-wide SQLite metadata database; defaults to bearpond.sqlite in the config dir
    db_path: Path
    # path to the server-wide content-addressed object store; defaults to objects/ in the config dir
    object_store_root: Path
    # where everything that the server keeps in a database is: a SQLAlchemy url, such as sqlite:///bearpond.sqlite or
    # postgresql+psycopg://user:password@host/database; None means the SQLite file at db_path
    database_url: str | None = None
    # how people log in and what they may do
    auth: AuthSettings = field(default_factory=AuthSettings)
    # the one shared secret that scripts and the command line send as a bearer token until they have tokens of their
    # own; None means there is none
    static_token: str | None = None


# ----------------------------------------------------------------------------------------------------------------------
def _resolve_path(raw_path: str, config_dir: Path) -> Path:
    # relative paths resolve against the config dir, not the process's cwd
    resolved: Path = Path(raw_path).expanduser()
    if not resolved.is_absolute():
        resolved = (config_dir / resolved).resolve()
    return resolved


# ----------------------------------------------------------------------------------------------------------------------
def _load_auth_settings(raw_auth: dict[str, object], config_dir: Path) -> AuthSettings:
    mode: str = str(raw_auth.get("mode", "none"))
    if mode not in AUTH_MODES:
        raise ValueError(f"auth.mode must be one of {AUTH_MODES}, not {mode}")

    raw_duration: object = raw_auth.get("session_duration_minutes", 480)
    session_duration_minutes: int = int(str(raw_duration))

    raw_base_url: object = raw_auth.get("base_url")
    has_explicit_base_url: bool = raw_base_url is not None and str(raw_base_url).strip() != ""
    resolved_base_url: str = str(raw_base_url).strip() if has_explicit_base_url else DEFAULT_BASE_URL

    return AuthSettings(
        mode=mode,
        base_url=resolved_base_url,
        is_base_url_configured=has_explicit_base_url,
        session_duration_minutes=session_duration_minutes,
        secrets_dir=_resolve_path(str(raw_auth.get("secrets_dir", "auth-secrets")), config_dir),
    )


# ----------------------------------------------------------------------------------------------------------------------
def load_server_config(config_dir: Path, static_token: str | None = None) -> ServerConfig:
    if not config_dir.is_dir():
        raise FileNotFoundError(f"config dir does not exist: {config_dir}")

    # server.yaml is optional when the folder itself exists, so a fresh /data container volume works with defaults
    config_path: Path = config_dir / "server.yaml"
    loaded_yaml: object = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.is_file() else None
    raw: dict[str, object] = loaded_yaml if isinstance(loaded_yaml, dict) else {}

    # db_path defaults to bearpond.sqlite next to the config file; relative paths resolve against the config dir,
    # not the process's cwd — so the same config works regardless of where the server happens to be launched from
    db_path: Path = _resolve_path(str(raw.get("db_path", "bearpond.sqlite")), config_dir)

    # object_store_root defaults to objects/ next to the config file; relative paths resolve against the config dir
    object_store_root: Path = _resolve_path(str(raw.get("object_store_root", "objects")), config_dir)

    # the auth section is optional: without it everyone is let in, as before there was any
    loaded_auth: object = raw.get("auth")
    raw_auth: dict[str, object] = loaded_auth if isinstance(loaded_auth, dict) else {}
    auth_settings: AuthSettings = _load_auth_settings(raw_auth, config_dir)

    raw_database_url: object = raw.get("database_url")
    database_url: str | None = str(raw_database_url) if raw_database_url is not None else None

    return ServerConfig(
        db_path=db_path,
        object_store_root=object_store_root,
        database_url=database_url,
        auth=auth_settings,
        static_token=static_token,
    )

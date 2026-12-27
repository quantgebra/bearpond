import importlib.metadata
import json
from pathlib import Path

from fastapi import APIRouter

from bearpond_protocol import types

BUILD_INFO_PATH: Path = Path("/opt/bearpond/build-info.json")

# no auth dependency here, deliberately — checking protocol compatibility shouldn't require already knowing
# whether a token is needed
router: APIRouter = APIRouter(tags=["version"])


# ----------------------------------------------------------------------------------------------------------------------
def get_server_version() -> str:
    result: str = "unknown"
    if BUILD_INFO_PATH.is_file():
        try:
            payload: object = json.loads(BUILD_INFO_PATH.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                raw_version: object = payload.get("version")
                if isinstance(raw_version, str) and raw_version.strip():
                    result = raw_version.strip()
        except (OSError, json.JSONDecodeError):
            pass
    if result == "unknown":
        try:
            result = importlib.metadata.version("bearpond-server")
        except importlib.metadata.PackageNotFoundError:
            pass
    return result


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/version")
def get_version() -> types.VersionInfo:
    return types.VersionInfo(protocol_version=types.PROTOCOL_VERSION, server_version=get_server_version())

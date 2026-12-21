import importlib.resources
import io
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.status import HTTP_401_UNAUTHORIZED, HTTP_403_FORBIDDEN

from bearpond.server import auth_services
from .. import token_auth_gate
from ..ui import page_resource
from . import dependencies

router: APIRouter = APIRouter(prefix="/skills", tags=["skills"])

SERVER_SKILL_NAME: str = "bearpond-server"
SKILL_MARKDOWN_FILENAME: str = "SKILL.md"
SKILL_ARCHIVE_FILENAME: str = "bearpond-server-skill.zip"


# ----------------------------------------------------------------------------------------------------------------------
def read_bundled_server_skill_text() -> str:
    return (
        importlib.resources.files("bearpond.http")
        .joinpath("skills")
        .joinpath(SERVER_SKILL_NAME)
        .joinpath(SKILL_MARKDOWN_FILENAME)
        .read_text(encoding="utf-8")
    )


# ----------------------------------------------------------------------------------------------------------------------
def build_server_skill_zip_bytes() -> bytes:
    # packs bearpond-server/SKILL.md so unzipping into .agents/skills/ creates .agents/skills/bearpond-server/SKILL.md
    buffer: io.BytesIO = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{SERVER_SKILL_NAME}/{SKILL_MARKDOWN_FILENAME}", read_bundled_server_skill_text())
    return buffer.getvalue()


# ----------------------------------------------------------------------------------------------------------------------
def _require_skill_downloader(
    request: Request,
    services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
) -> token_auth_gate.RequestAuth:
    # downloadable both from the web UI (via login cookie) and from curl/scripts (via Authorization: Bearer)
    gate: token_auth_gate.TokenAuthGate = dependencies.get_auth_gate(request)
    request_auth: token_auth_gate.RequestAuth | None = gate.recognize_api(request, services)
    if request_auth is None:
        request_auth = gate.recognize_page(request, services)
    if request_auth is None:
        has_bearer_header: bool = "authorization" in request.headers
        wants_html: bool = "text/html" in request.headers.get("accept", "")
        if wants_html and not has_bearer_header:
            raise page_resource.LoginRequiredError(request.url.path)
        raise HTTPException(HTTP_401_UNAUTHORIZED, "unauthenticated")
    baseline_name: str | None = services.config.catalog.baseline_name
    if baseline_name is not None:
        if not request_auth.actor.can(baseline_name):
            raise HTTPException(HTTP_403_FORBIDDEN, "no_access")
    return request_auth


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/bearpond-server/SKILL.md")
def download_server_skill_markdown(
    request_auth: token_auth_gate.RequestAuth = Depends(_require_skill_downloader),
) -> Response:
    content: str = read_bundled_server_skill_text()
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{SKILL_MARKDOWN_FILENAME}"'},
    )


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/bearpond-server.zip")
def download_server_skill_archive(
    request_auth: token_auth_gate.RequestAuth = Depends(_require_skill_downloader),
) -> Response:
    archive_bytes: bytes = build_server_skill_zip_bytes()
    return Response(
        content=archive_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{SKILL_ARCHIVE_FILENAME}"'},
    )

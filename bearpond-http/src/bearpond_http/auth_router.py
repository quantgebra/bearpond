import logging
from collections.abc import Iterator
from typing import Callable
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from barnowl_auth.core import auth_error
from barnowl_auth.core import auth_service
from barnowl_auth.core import login_session_record
from barnowl_auth.core import user_record
from barnowl_auth.local import local_authentication
from barnowl_auth.oidc import oidc_provider
from barnowl_auth.oidc import oidc_provider_record
from barnowl_auth.oidc import oidc_provider_settings
from barnowl_http import oidc_login_flow
from barnowl_rbac import role_mapping_record
from barnowl_rbac import role_record
from sqlalchemy import orm
from starlette.status import (
    HTTP_204_NO_CONTENT,
    HTTP_303_SEE_OTHER,
    HTTP_400_BAD_REQUEST,
    HTTP_401_UNAUTHORIZED,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_429_TOO_MANY_REQUESTS,
)

from bearpond_server import auth_services
from bearpond_server import server as server_module
from bearpond_server.permissions import actor
from . import token_auth_gate
from .ui import page_renderer
from .ui import page_resource

logger: logging.Logger = logging.getLogger(__name__)

_LOGIN_FAILED_MESSAGE: str = "Logging in failed. Try again, or ask an administrator."
_NOT_STARTED_MESSAGE: str = "The login was not started here, or took too long. Try again."
LOGIN_FAILURE_MESSAGES: dict[str, str] = {
    "failed": _LOGIN_FAILED_MESSAGE,
    "expired": _NOT_STARTED_MESSAGE,
    "cancelled": "The login was cancelled at the provider.",
    "disabled": "This account has been disabled.",
    "unknown_provider": "There is no such login method.",
}
_STATUS_BY_KIND: dict[str, int] = {
    "invalid_request": HTTP_400_BAD_REQUEST,
    "invalid_credentials": HTTP_401_UNAUTHORIZED,
    "invalid_invite": HTTP_400_BAD_REQUEST,
    "weak_password": HTTP_400_BAD_REQUEST,
    "throttled": HTTP_429_TOO_MANY_REQUESTS,
    "disabled": HTTP_403_FORBIDDEN,
    "forbidden": HTTP_403_FORBIDDEN,
    "unauthenticated": HTTP_401_UNAUTHORIZED,
    "not_found": HTTP_404_NOT_FOUND,
    "conflict": HTTP_409_CONFLICT,
}


# ----------------------------------------------------------------------------------------------------------------------
def to_http_exception(error: auth_error.AuthError) -> HTTPException:
    return HTTPException(_STATUS_BY_KIND.get(error.kind, HTTP_400_BAD_REQUEST), error.message)


# ----------------------------------------------------------------------------------------------------------------------
def make_safe_next_path(next_path: str) -> str:
    result: str = "/"
    if next_path.startswith("/") and not next_path.startswith("//") and "\\" not in next_path:
        result = next_path
    return result


# ======================================================================================================================
class LoginBody(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    username: str
    password: str


# ======================================================================================================================
class AcceptInviteBody(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    password: str


# ======================================================================================================================
class ChangePasswordBody(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    current_password: str
    new_password: str


# ======================================================================================================================
class ProviderOption(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    label: str


# ======================================================================================================================
class AuthOptions(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    mode: str
    is_local_enabled: bool
    providers: list[ProviderOption]


# ======================================================================================================================
class MeResponse(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user_id: str
    username: str
    display_name: str
    issuer: str
    role_names: list[str]
    csrf_token: str


# ======================================================================================================================
class LogoutResponse(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    redirect_url: str | None


# ======================================================================================================================
class OidcInspectModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    is_ok: bool
    provider_name: str
    provider_label: str
    issuer: str = ""
    subject: str = ""
    username: str = ""
    display_name: str = ""
    email: str | None = None
    provider_group_names: list[str] = []
    mapped_role_names: list[str] = []
    available_role_names: list[str] = []
    error_detail: str | None = None


# ======================================================================================================================
class AuthRouter:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        services_dependency: Callable[..., Iterator[auth_services.AuthServices] | auth_services.AuthServices],
        gate_provider: Callable[[Request], token_auth_gate.TokenAuthGate],
        prefix: str = "/auth",
        login_page_path: str | None = None,
        server_provider: Callable[[Request], server_module.Server] | None = None,
        session_factory: Callable[[], orm.Session] | None = None,
    ) -> None:
        self._get_gate: Callable[[Request], token_auth_gate.TokenAuthGate] = gate_provider
        self._prefix: str = prefix
        self._login_page_path: str | None = login_page_path
        self._get_server: Callable[[Request], server_module.Server] | None = server_provider
        self._session_factory: Callable[[], orm.Session] | None = session_factory

        def attach_services(
            request: Request,
            services: auth_services.AuthServices = Depends(services_dependency, scope="function"),
        ) -> None:
            request.state.auth_services = services

        self.router: APIRouter = APIRouter(prefix=prefix, tags=["auth"], dependencies=[Depends(attach_services)])
        self.router.add_api_route("/options", self.get_options, methods=["GET"])
        self.router.add_api_route("/login", self.log_in, methods=["POST"])
        self.router.add_api_route("/logout", self.log_out, methods=["POST"])
        self.router.add_api_route("/me", self.get_me, methods=["GET"])
        self.router.add_api_route("/password", self.change_password, methods=["POST"], status_code=HTTP_204_NO_CONTENT)
        self.router.add_api_route("/invite/{token}", self.get_invite, methods=["GET"])
        self.router.add_api_route("/invite/{token}", self.accept_invite, methods=["POST"])
        self.router.add_api_route("/oidc/{provider_name}/login", self.begin_oidc_login, methods=["GET"])
        self.router.add_api_route("/oidc/{provider_name}/inspect", self.begin_oidc_inspect, methods=["GET"])
        self.router.add_api_route("/oidc/{provider_name}/callback", self.finish_oidc_login, methods=["GET"])

    # ------------------------------------------------------------------------------------------------------------------
    def get_options(self, request: Request) -> AuthOptions:
        services: auth_services.AuthServices = self._get_services(request)
        provider_options: list[ProviderOption] = []
        for stored_option in oidc_provider_record.OidcProviderRecord.get_all_options(services.session):
            option: ProviderOption = ProviderOption(
                provider_name=stored_option.provider_name, label=stored_option.label
            )
            provider_options.append(option)
        return AuthOptions(
            mode=services.config.mode,
            is_local_enabled=services.config.is_local_enabled,
            providers=provider_options,
        )

    # ------------------------------------------------------------------------------------------------------------------
    def log_in(self, body: LoginBody, request: Request, response: Response) -> MeResponse:
        services: auth_services.AuthServices = self._get_services(request)
        gate: token_auth_gate.TokenAuthGate = self._get_gate(request)
        gate.check_origin(request, services)
        if not services.config.is_local_enabled:
            raise HTTPException(HTTP_401_UNAUTHORIZED, "Logging in with an account of this server is not enabled.")
        address: str = request.client.host if request.client is not None else "unknown"
        try:
            login_session: login_session_record.LoginSessionRecord = services.local.login(
                services.session, body.username, body.password, address
            )
        except auth_error.AuthError as error:
            raise to_http_exception(error) from error
        gate.cookie.set(request, response, login_session)
        return self._make_me_response(services, login_session)

    # ------------------------------------------------------------------------------------------------------------------
    def log_out(self, request: Request, response: Response) -> LogoutResponse:
        services: auth_services.AuthServices = self._get_services(request)
        gate: token_auth_gate.TokenAuthGate = self._get_gate(request)
        gate.check_origin(request, services)
        token: str | None = gate.cookie.get_token(request)
        redirect_url: str | None = None
        if token is not None:
            login_session: login_session_record.LoginSessionRecord | None = services.auth.get_login_session_for_token(
                services.session, token
            )
            if login_session is not None:
                provider: oidc_provider.OidcProvider | None = services.providers.find_provider_by_id(
                    services.session, login_session.provider_id
                )
                if provider is not None:
                    redirect_url = provider.get_logout_url(services.config.base_url)
            services.auth.end_login_session(services.session, token)
        gate.cookie.clear(request, response)
        return LogoutResponse(redirect_url=redirect_url)

    # ------------------------------------------------------------------------------------------------------------------
    def get_me(self, request: Request) -> MeResponse:
        found: token_auth_gate.RequestAuth = self._get_gate(request).require_page_login(
            request, self._get_services(request)
        )
        csrf_token: str = "" if found.session is None else found.session.csrf_token
        return MeResponse(
            user_id=found.actor.user_id,
            username=found.actor.username,
            display_name=found.actor.display_name,
            issuer=found.actor.issuer,
            role_names=found.actor.role_names,
            csrf_token=csrf_token,
        )

    # ------------------------------------------------------------------------------------------------------------------
    def change_password(self, body: ChangePasswordBody, request: Request) -> None:
        services: auth_services.AuthServices = self._get_services(request)
        found: token_auth_gate.RequestAuth = self._get_gate(request).require_page_login(request, services)
        if found.session is None:
            raise HTTPException(HTTP_400_BAD_REQUEST, "There is no login to change the password of.")
        try:
            services.local.change_password(
                services.session, found.session, body.current_password, body.new_password
            )
        except auth_error.AuthError as error:
            raise to_http_exception(error) from error

    # ------------------------------------------------------------------------------------------------------------------
    def get_invite(self, token: str, request: Request) -> local_authentication.InviteInfo:
        info: local_authentication.InviteInfo | None = self._get_services(request).local.get_invite_info(
            self._get_services(request).session, token
        )
        if info is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "This link has been used, has expired, or is not right.")
        return info

    # ------------------------------------------------------------------------------------------------------------------
    def accept_invite(self, token: str, body: AcceptInviteBody, request: Request, response: Response) -> MeResponse:
        services: auth_services.AuthServices = self._get_services(request)
        gate: token_auth_gate.TokenAuthGate = self._get_gate(request)
        gate.check_origin(request, services)
        try:
            login_session: login_session_record.LoginSessionRecord = services.local.accept_invite(
                services.session, token, body.password
            )
        except auth_error.AuthError as error:
            raise to_http_exception(error) from error
        gate.cookie.set(request, response, login_session)
        return self._make_me_response(services, login_session)

    # ------------------------------------------------------------------------------------------------------------------
    def begin_oidc_login(
        self, provider_name: str, request: Request, next_path: str = Query("/", alias="next")
    ) -> RedirectResponse:
        services: auth_services.AuthServices = self._get_services(request)
        safe_next_path: str = make_safe_next_path(next_path)
        flow: oidc_login_flow.OidcLoginFlow = self._make_oidc_flow(request, services)
        response: RedirectResponse
        try:
            provider_url: str | None = flow.begin(request, provider_name, safe_next_path)
            if provider_url is not None:
                response = RedirectResponse(provider_url, status_code=HTTP_303_SEE_OTHER)
            else:
                response = self._refuse_login(HTTP_404_NOT_FOUND, "unknown_provider", safe_next_path, None)
        except (oidc_provider.OidcLoginError, auth_error.AuthError) as error:
            logger.error(f"could not start a login through the provider {provider_name}: {error}")
            response = self._refuse_login(HTTP_400_BAD_REQUEST, "failed", safe_next_path, error)
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def begin_oidc_inspect(self, provider_name: str, request: Request) -> RedirectResponse:
        services: auth_services.AuthServices = self._get_services(request)
        self._get_gate(request).require_page_administrator(request, services)
        flow: oidc_login_flow.OidcLoginFlow = self._make_oidc_flow(request, services)
        try:
            provider_url: str | None = flow.begin_inspect(request, provider_name)
        except (oidc_provider.OidcLoginError, auth_error.AuthError) as error:
            logger.error(f"could not start claim inspection through the provider {provider_name}: {error}")
            raise HTTPException(HTTP_400_BAD_REQUEST, str(error)) from error
        if provider_url is None:
            raise HTTPException(HTTP_404_NOT_FOUND, LOGIN_FAILURE_MESSAGES["unknown_provider"])
        return RedirectResponse(provider_url, status_code=HTTP_303_SEE_OTHER)

    # ------------------------------------------------------------------------------------------------------------------
    def finish_oidc_login(self, provider_name: str, request: Request) -> Response:
        services: auth_services.AuthServices = self._get_services(request)
        flow: oidc_login_flow.OidcLoginFlow = self._make_oidc_flow(request, services)
        redirect: RedirectResponse = RedirectResponse("/", status_code=HTTP_303_SEE_OTHER)
        outcome: oidc_login_flow.OidcLoginOutcome = flow.finish(request, redirect, provider_name)
        result: Response
        if outcome.kind == "logged-in":
            redirect.headers["location"] = outcome.next_path or "/"
            result = redirect
        elif outcome.kind == "inspected":
            result = self._render_oidc_inspected(request, services, provider_name, outcome)
        elif outcome.kind == "inspect-failed":
            result = self._render_oidc_inspect_failed(request, services, provider_name, outcome.detail)
        else:
            failure_code: str = "failed"
            if outcome.error_code is not None and outcome.error_code in LOGIN_FAILURE_MESSAGES:
                failure_code = outcome.error_code
            result = self._refuse_login(
                HTTP_400_BAD_REQUEST, failure_code, outcome.next_path or "/", None
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _get_services(self, request: Request) -> auth_services.AuthServices:
        services: auth_services.AuthServices = request.state.auth_services
        return services

    # ------------------------------------------------------------------------------------------------------------------
    def _make_oidc_flow(
        self, request: Request, services: auth_services.AuthServices
    ) -> oidc_login_flow.OidcLoginFlow:
        session_factory: Callable[[], orm.Session]
        if self._session_factory is not None:
            session_factory = self._session_factory
        elif self._get_server is not None:
            session_factory = self._get_server(request).auth.make_session
        else:
            raise RuntimeError("AuthRouter requires either session_factory or server_provider")
        result: oidc_login_flow.OidcLoginFlow = oidc_login_flow.OidcLoginFlow(
            providers=services.providers,
            oidc=services.oidc,
            cookie=self._get_gate(request).cookie,
            base_path=f"{self._prefix}/oidc",
            session_factory=session_factory,
            base_url=services.config.configured_base_url,
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _refuse_login(
        self, status_code: int, failure_code: str, next_path: str, error: Exception | None
    ) -> RedirectResponse:
        if self._login_page_path is None:
            raise HTTPException(status_code, LOGIN_FAILURE_MESSAGES[failure_code]) from error
        location: str = f"{self._login_page_path}?error={failure_code}&next={quote(next_path, safe='/')}"
        return RedirectResponse(location, status_code=HTTP_303_SEE_OTHER)

    # ------------------------------------------------------------------------------------------------------------------
    def _render_oidc_inspected(
        self,
        request: Request,
        services: auth_services.AuthServices,
        provider_name: str,
        outcome: oidc_login_flow.OidcLoginOutcome,
    ) -> Response:
        assert outcome.identity is not None
        provider_settings: oidc_provider_settings.OidcProviderSettings | None = outcome.provider_settings
        resolved_name: str = provider_settings.provider_name if provider_settings is not None else provider_name
        provider_label: str = provider_settings.label if provider_settings is not None else resolved_name
        mapped_role_names: list[str] = []
        provider_record: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(services.session, resolved_name)
        )
        if provider_record is not None:
            mapped_role_names = role_mapping_record.RoleMappingRecord.get_mapped_role_names(
                services.session, provider_record.provider_id, outcome.identity.provider_group_names
            )
        available_role_names: list[str] = []
        for role in role_record.RoleRecord.get_all(services.session):
            available_role_names.append(role.role_name)
        model: OidcInspectModel = OidcInspectModel(
            is_ok=True,
            provider_name=resolved_name,
            provider_label=provider_label,
            issuer=outcome.identity.issuer,
            subject=outcome.identity.subject,
            username=outcome.identity.username,
            display_name=outcome.identity.display_name,
            email=outcome.identity.email,
            provider_group_names=outcome.identity.provider_group_names,
            mapped_role_names=mapped_role_names,
            available_role_names=available_role_names,
        )
        return self._send_oidc_inspect_response(request, services, model, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def _render_oidc_inspect_failed(
        self,
        request: Request,
        services: auth_services.AuthServices,
        provider_name: str,
        detail: str | None,
    ) -> Response:
        error_detail: str = detail or "OIDC claim inspection failed."
        if self._wants_json_inspect_response(request):
            raise HTTPException(HTTP_400_BAD_REQUEST, error_detail)
        model: OidcInspectModel = OidcInspectModel(
            is_ok=False,
            provider_name=provider_name,
            provider_label=provider_name,
            error_detail=error_detail,
        )
        return self._send_oidc_inspect_response(request, services, model, HTTP_400_BAD_REQUEST)

    # ------------------------------------------------------------------------------------------------------------------
    def _send_oidc_inspect_response(
        self,
        request: Request,
        services: auth_services.AuthServices,
        model: OidcInspectModel,
        status_code: int,
    ) -> Response:
        result: Response
        if self._wants_json_inspect_response(request):
            result = JSONResponse(model.model_dump(), status_code=status_code)
        else:
            found: token_auth_gate.RequestAuth | None = self._get_gate(request).recognize_page(request, services)
            user_menu: page_renderer.UserMenu | None = None
            if found is not None:
                user_menu = page_renderer.UserMenu(
                    display_name=found.actor.display_name,
                    initials=page_resource.PageResource.compute_initials(found.actor.display_name),
                    csrf_token=found.session.csrf_token if found.session is not None else "",
                    is_administrator=found.actor.can(services.config.catalog.admin_name),
                    is_development=services.config.mode == "none" and found.actor.issuer == auth_service.AuthService.LOCAL,
                )
            head: page_renderer.PageHead = page_renderer.PageHead(
                title=f"Inspect {model.provider_name}",
                section="admin-auth",
                crumbs=[
                    page_renderer.Crumb(label="Admin"),
                    page_renderer.Crumb(label="Authentication", href="/admin/auth"),
                    page_renderer.Crumb(label=f"Inspect {model.provider_name}"),
                ],
                user=user_menu,
                is_bare=user_menu is None,
            )
            renderer: page_renderer.PageRenderer = page_renderer.PageRenderer()
            result = HTMLResponse(renderer.render("oidc_inspect", head, model), status_code=status_code)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _wants_json_inspect_response(self, request: Request) -> bool:
        accept_header: str = request.headers.get("accept", "")
        result: bool = self._login_page_path is None or "application/json" in accept_header
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _make_me_response(
        self, services: auth_services.AuthServices, login_session: login_session_record.LoginSessionRecord
    ) -> MeResponse:
        user: user_record.UserRecord | None = login_session.get_user(services.session)
        if user is None:
            raise HTTPException(HTTP_401_UNAUTHORIZED, "The login that was just made cannot be used.")
        request_actor: actor.Actor = services.make_actor_of_login(services.session, user, login_session)
        return MeResponse(
            user_id=user.user_id,
            username=user.username,
            display_name=user.display_name,
            issuer=user.issuer,
            role_names=request_actor.role_names,
            csrf_token=login_session.csrf_token,
        )

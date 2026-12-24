from typing import NamedTuple

from fastapi import HTTPException, Request
from barnowl_auth.core import login_session_record
from barnowl_auth.core import token_secrets
from barnowl_auth.core import user_record
from barnowl_http import api_key_gate
from barnowl_http import login_session_gate
from barnowl_http import session_cookie
from barnowl_http import user_login_session_and_actors
from starlette.status import HTTP_403_FORBIDDEN

from bearpond_server import auth_services
from bearpond_server.permissions import actor


# ======================================================================================================================
class RequestAuth(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    actor: actor.Actor
    session: login_session_record.LoginSessionRecord | None = None
    user: user_record.UserRecord | None = None


# ======================================================================================================================
class TokenAuthGate:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        static_token: str | None,
        cookie_name: str = "bearpond_session",
        is_secure_cookie: bool | None = None,
    ) -> None:
        self._static_token: str | None = static_token
        self.cookie_name: str = cookie_name
        self.cookie: session_cookie.SessionCookie = session_cookie.SessionCookie(
            cookie_name, is_secure=is_secure_cookie
        )

    # ------------------------------------------------------------------------------------------------------------------
    def require_page_login(self, request: Request, services: auth_services.AuthServices) -> RequestAuth:
        self._get_session_gate(services).check_origin(request)
        result: RequestAuth | None = self.recognize_page(request, services)
        if result is None:
            raise HTTPException(401, "unauthenticated")
        if result.session is not None:
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                sent_token: str = request.headers.get("x-csrf-token", "")
                if not token_secrets.is_same_token(sent_token, result.session.csrf_token):
                    raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_page_actor(self, request: Request, services: auth_services.AuthServices) -> RequestAuth:
        result: RequestAuth = self.require_page_login(request, services)
        baseline_name: str | None = services.config.catalog.baseline_name
        if baseline_name is not None:
            if not result.actor.can(baseline_name):
                raise HTTPException(HTTP_403_FORBIDDEN, "no_access")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_page_administrator(self, request: Request, services: auth_services.AuthServices) -> RequestAuth:
        result: RequestAuth = self.require_page_login(request, services)
        if not result.actor.can(services.config.catalog.admin_name):
            raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_api_actor(self, request: Request, services: auth_services.AuthServices) -> RequestAuth:
        gate: api_key_gate.ApiKeyGate[actor.Actor] = self._get_api_key_gate(services)
        gate.check_origin(request)
        result: RequestAuth | None = self.recognize_api(request, services)
        if result is None:
            raise HTTPException(401, "unauthenticated")
        baseline_name: str | None = services.config.catalog.baseline_name
        if baseline_name is not None:
            if not result.actor.can(baseline_name):
                raise HTTPException(HTTP_403_FORBIDDEN, "no_access")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def check_api_permission(
        self,
        request: Request,
        services: auth_services.AuthServices,
        permission_name: str,
        subject_parameter: str | None = None,
    ) -> RequestAuth:
        result: RequestAuth = self.require_api_actor(request, services)
        subject_ids: list[str] = []
        if subject_parameter is not None:
            subject_ids.append(str(request.path_params.get(subject_parameter, "")))
        if not result.actor.can(permission_name, *subject_ids):
            raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def recognize_page(self, request: Request, services: auth_services.AuthServices) -> RequestAuth | None:
        result: RequestAuth | None = self._recognize_special(request, services)
        if result is None:
            found: user_login_session_and_actors.UserLoginSessionAndActor[actor.Actor] | None = (
                self._get_session_gate(services).recognize(request, services.session)
            )
            if found is not None:
                result = RequestAuth(actor=found.actor, session=found.login_session, user=found.user)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def recognize_api(self, request: Request, services: auth_services.AuthServices) -> RequestAuth | None:
        result: RequestAuth | None = self._recognize_special(request, services)
        if result is None:
            found: user_login_session_and_actors.UserAndActor[actor.Actor] | None = self._get_api_key_gate(
                services
            ).recognize(request, services.session)
            if found is not None:
                result = RequestAuth(actor=found.actor, user=found.user)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def check_origin(self, request: Request, services: auth_services.AuthServices) -> None:
        self._get_session_gate(services).check_origin(request)

    # ------------------------------------------------------------------------------------------------------------------
    def _recognize_special(self, request: Request, services: auth_services.AuthServices) -> RequestAuth | None:
        result: RequestAuth | None = None
        sent_token: str = api_key_gate.read_bearer_token(request)
        if self._static_token is not None:
            if token_secrets.is_same_token(sent_token, self._static_token):
                result = RequestAuth(actor=services.make_token_actor())
        elif services.config.mode == "none":
            result = RequestAuth(actor=services.make_development_actor())
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _get_session_gate(
        self, services: auth_services.AuthServices
    ) -> login_session_gate.LoginSessionGate[actor.Actor]:
        settings: login_session_gate.LoginSessionGateSettings[actor.Actor] = (
            login_session_gate.LoginSessionGateSettings(
                actor_of=services.make_actor_of_login,
                can_enter=lambda request_actor: self._can_enter(services, request_actor),
                is_administrator=lambda request_actor: request_actor.can(services.config.catalog.admin_name),
                public_prefixes=["/login", "/auth/", "/invite/"],
                login_path="/login",
                base_url=services.config.configured_base_url,
            )
        )
        result: login_session_gate.LoginSessionGate[actor.Actor] = login_session_gate.LoginSessionGate(
            services.auth, self.cookie, settings
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _get_api_key_gate(self, services: auth_services.AuthServices) -> api_key_gate.ApiKeyGate[actor.Actor]:
        settings: api_key_gate.ApiKeyGateSettings[actor.Actor] = api_key_gate.ApiKeyGateSettings(
            actor_of=services.make_actor_of_api_key,
            can_enter=lambda request_actor: self._can_enter(services, request_actor),
            base_url=services.config.configured_base_url,
        )
        result: api_key_gate.ApiKeyGate[actor.Actor] = api_key_gate.ApiKeyGate(services.api_keys, settings)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _can_enter(self, services: auth_services.AuthServices, request_actor: actor.Actor) -> bool:
        baseline_name: str | None = services.config.catalog.baseline_name
        result: bool = baseline_name is None or request_actor.can(baseline_name)
        return result

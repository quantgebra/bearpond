from collections.abc import Callable
from typing import Generic, TypeVar

from fastapi import HTTPException, Request
from quantgebra.auth.core import auth_service
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import token_secrets
from quantgebra.auth.core import user_record
from sqlalchemy import orm
from starlette.status import HTTP_401_UNAUTHORIZED, HTTP_403_FORBIDDEN

from . import request_origin
from . import session_cookie
from . import user_login_session_and_actors

TActor = TypeVar("TActor")
_SAFE_METHODS: set[str] = {"GET", "HEAD", "OPTIONS"}
_CSRF_HEADER: str = "x-csrf-token"


# ======================================================================================================================
class LoginSessionGateSettings(Generic[TActor]):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        actor_of: Callable[
            [orm.Session, user_record.UserRecord, login_session_record.LoginSessionRecord], TActor
        ],
        can_enter: Callable[[TActor], bool],
        is_administrator: Callable[[TActor], bool],
        public_prefixes: list[str] | None = None,
        login_path: str = "/login",
    ) -> None:
        self.actor_of: Callable[
            [orm.Session, user_record.UserRecord, login_session_record.LoginSessionRecord], TActor
        ] = actor_of
        self.can_enter: Callable[[TActor], bool] = can_enter
        self.is_administrator: Callable[[TActor], bool] = is_administrator
        self.public_prefixes: list[str] = public_prefixes or []
        self.login_path: str = login_path


# ======================================================================================================================
class LoginSessionGate(Generic[TActor]):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        auth: auth_service.AuthService,
        cookie: session_cookie.SessionCookie,
        settings: LoginSessionGateSettings[TActor],
    ) -> None:
        self._auth: auth_service.AuthService = auth
        self.cookie: session_cookie.SessionCookie = cookie
        self._settings: LoginSessionGateSettings[TActor] = settings

    # ------------------------------------------------------------------------------------------------------------------
    def recognize(
        self, request: Request, session: orm.Session
    ) -> user_login_session_and_actors.UserLoginSessionAndActor[TActor] | None:
        result: user_login_session_and_actors.UserLoginSessionAndActor[TActor] | None = None
        token: str | None = self.cookie.get_token(request)
        if token is not None:
            login_session: login_session_record.LoginSessionRecord | None = self._auth.get_login_session_for_token(
                session, token
            )
            if login_session is not None:
                user: user_record.UserRecord | None = login_session.get_user(session)
                if user is not None:
                    request_actor: TActor = self._settings.actor_of(session, user, login_session)
                    result = user_login_session_and_actors.UserLoginSessionAndActor(
                        user=user, login_session=login_session, actor=request_actor
                    )
        user_login_session_and_actors.attach_user_login_session_and_actor(request, result)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_login(
        self, request: Request, session: orm.Session
    ) -> user_login_session_and_actors.UserLoginSessionAndActor[TActor]:
        self.check_origin(request)
        result: user_login_session_and_actors.UserLoginSessionAndActor[TActor] | None = self.recognize(
            request, session
        )
        if result is None:
            raise HTTPException(HTTP_401_UNAUTHORIZED, "unauthenticated")
        if request.method not in _SAFE_METHODS:
            sent_token: str = request.headers.get(_CSRF_HEADER, "")
            if not token_secrets.is_same_token(sent_token, result.login_session.csrf_token):
                raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_actor(
        self, request: Request, session: orm.Session
    ) -> user_login_session_and_actors.UserLoginSessionAndActor[TActor]:
        result: user_login_session_and_actors.UserLoginSessionAndActor[TActor] = self.require_login(request, session)
        if not self._settings.can_enter(result.actor):
            raise HTTPException(HTTP_403_FORBIDDEN, "no_access")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_administrator(
        self, request: Request, session: orm.Session
    ) -> user_login_session_and_actors.UserLoginSessionAndActor[TActor]:
        result: user_login_session_and_actors.UserLoginSessionAndActor[TActor] = self.require_login(request, session)
        if not self._settings.is_administrator(result.actor):
            raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def check_origin(self, request: Request) -> None:
        origin: str | None = request.headers.get("origin")
        if request.method not in _SAFE_METHODS:
            if origin is not None:
                if origin != request_origin.get_origin(request):
                    raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")

    # ------------------------------------------------------------------------------------------------------------------
    def is_public_path(self, path: str) -> bool:
        result: bool = False
        for prefix in self._settings.public_prefixes:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                result = True
        return result

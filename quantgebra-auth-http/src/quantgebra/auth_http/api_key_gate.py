import re
from collections.abc import Callable
from typing import Generic, TypeVar

from fastapi import HTTPException, Request
from quantgebra.auth.apikey import api_key_authentication
from quantgebra.auth.core import user_record
from sqlalchemy import orm
from starlette.status import HTTP_401_UNAUTHORIZED, HTTP_403_FORBIDDEN

from . import request_origin
from . import user_login_session_and_actors

TActor = TypeVar("TActor")
_SAFE_METHODS: set[str] = {"GET", "HEAD", "OPTIONS"}
_BEARER_REGEXP: re.Pattern[str] = re.compile(r"^Bearer +(\S+)$", re.IGNORECASE)


# ======================================================================================================================
class ApiKeyGateSettings(Generic[TActor]):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        actor_of: Callable[[orm.Session, user_record.UserRecord], TActor],
        can_enter: Callable[[TActor], bool],
    ) -> None:
        self.actor_of: Callable[[orm.Session, user_record.UserRecord], TActor] = actor_of
        self.can_enter: Callable[[TActor], bool] = can_enter


# ======================================================================================================================
class ApiKeyGate(Generic[TActor]):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        api_keys: api_key_authentication.ApiKeyAuthentication,
        settings: ApiKeyGateSettings[TActor],
    ) -> None:
        self._api_keys: api_key_authentication.ApiKeyAuthentication = api_keys
        self._settings: ApiKeyGateSettings[TActor] = settings

    # ------------------------------------------------------------------------------------------------------------------
    def recognize(
        self, request: Request, session: orm.Session
    ) -> user_login_session_and_actors.UserAndActor[TActor] | None:
        result: user_login_session_and_actors.UserAndActor[TActor] | None = None
        bearer_token: str = read_bearer_token(request)
        if bearer_token != "":
            user: user_record.UserRecord | None = self._api_keys.authenticate(session, bearer_token)
            if user is not None:
                request_actor: TActor = self._settings.actor_of(session, user)
                result = user_login_session_and_actors.UserAndActor(user=user, actor=request_actor)
        user_login_session_and_actors.attach_user_and_actor(request, result)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def require_actor(
        self, request: Request, session: orm.Session
    ) -> user_login_session_and_actors.UserAndActor[TActor]:
        self.check_origin(request)
        result: user_login_session_and_actors.UserAndActor[TActor] | None = self.recognize(request, session)
        if result is None:
            raise HTTPException(HTTP_401_UNAUTHORIZED, "unauthenticated")
        if not self._settings.can_enter(result.actor):
            raise HTTPException(HTTP_403_FORBIDDEN, "no_access")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def check_origin(self, request: Request) -> None:
        origin: str | None = request.headers.get("origin")
        if request.method not in _SAFE_METHODS:
            if origin is not None:
                if origin != request_origin.get_origin(request):
                    raise HTTPException(HTTP_403_FORBIDDEN, "forbidden")


# ----------------------------------------------------------------------------------------------------------------------
def read_bearer_token(request: Request) -> str:
    header: str = request.headers.get("authorization", "")
    match: re.Match[str] | None = _BEARER_REGEXP.fullmatch(header)
    result: str = match.group(1) if match is not None else ""
    return result

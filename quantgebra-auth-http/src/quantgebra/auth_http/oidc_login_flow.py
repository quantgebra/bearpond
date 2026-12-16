import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import login_session_record
from quantgebra.auth.oidc import external_identity
from quantgebra.auth.oidc import oidc_authentication
from quantgebra.auth.oidc import oidc_provider
from quantgebra.auth.oidc import oidc_providers
from quantgebra.auth.oidc import pending_login_record
from sqlalchemy import orm

from . import request_origin
from . import session_cookie

logger: logging.Logger = logging.getLogger(__name__)
_LOGIN_MINUTES: int = 10
_NOT_STARTED_HERE_MESSAGE: str = "The login was not started here, or took too long. Try again."
_LOGIN_FAILED_MESSAGE: str = "Logging in failed. Try again, or ask an administrator."


# ======================================================================================================================
class OidcLoginOutcome(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    kind: Literal["logged-in", "failed"]
    next_path: str | None = None
    message: str | None = None


# ======================================================================================================================
class ProviderAndPendingLogin(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider: oidc_provider.OidcProvider
    pending_login: pending_login_record.PendingLoginRecord


# ======================================================================================================================
class OidcLoginFlow:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        providers: oidc_providers.OidcProviders,
        oidc: oidc_authentication.OidcAuthentication,
        cookie: session_cookie.SessionCookie,
        base_path: str,
        session_factory: Callable[[], orm.Session],
    ) -> None:
        self._providers: oidc_providers.OidcProviders = providers
        self._oidc: oidc_authentication.OidcAuthentication = oidc
        self._cookie: session_cookie.SessionCookie = cookie
        self._base_path: str = base_path
        self._session_factory: Callable[[], orm.Session] = session_factory

    # ------------------------------------------------------------------------------------------------------------------
    def begin(self, request: Request, provider_name: str, next_path: str) -> str | None:
        result: str | None = None
        with self._session_factory() as session:
            provider: oidc_provider.OidcProvider | None = self._providers.find_provider(session, provider_name)
        if provider is not None:
            start: oidc_provider.LoginStart = provider.begin(self._get_callback_address(request, provider_name))
            now_datetime: datetime = datetime.now(timezone.utc)
            with self._session_factory() as session:
                pending_login_record.PendingLoginRecord.delete_expired_before(session, now_datetime)
                pending_login_record.PendingLoginRecord.create(
                    session=session,
                    provider_id=provider.settings.provider_id,
                    pending=start.pending,
                    next_path=next_path,
                    expires_datetime=now_datetime + timedelta(minutes=_LOGIN_MINUTES),
                )
                session.commit()
            result = start.url
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def finish(self, request: Request, response: Response, provider_name: str) -> OidcLoginOutcome:
        started: ProviderAndPendingLogin | None = self._take_started(
            request.query_params.get("state", ""), provider_name
        )
        result: OidcLoginOutcome
        if started is None:
            result = OidcLoginOutcome(kind="failed", message=_NOT_STARTED_HERE_MESSAGE)
        elif request.query_params.get("error") is not None:
            logger.error(
                f'The provider "{provider_name}" refused the login: {request.query_params.get("error", "")}'
            )
            result = OidcLoginOutcome(kind="failed", next_path=started.pending_login.next_path, message="The provider did not log you in.")
        else:
            result = self._login_through(request, response, started)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _get_callback_address(self, request: Request, provider_name: str) -> str:
        result: str = f"{request_origin.get_origin(request)}{self._base_path}/{provider_name}/callback"
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _take_started(self, state: str, provider_name: str) -> ProviderAndPendingLogin | None:
        result: ProviderAndPendingLogin | None = None
        with self._session_factory() as session:
            provider: oidc_provider.OidcProvider | None = self._providers.find_provider(session, provider_name)
            if provider is not None:
                pending: pending_login_record.PendingLoginRecord | None = pending_login_record.PendingLoginRecord.take(
                    session, state, provider.settings.provider_id, datetime.now(timezone.utc)
                )
                if pending is not None:
                    result = ProviderAndPendingLogin(provider=provider, pending_login=pending)
            session.commit()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _login_through(
        self, request: Request, response: Response, started: ProviderAndPendingLogin
    ) -> OidcLoginOutcome:
        result: OidcLoginOutcome = OidcLoginOutcome(
            kind="failed", next_path=started.pending_login.next_path, message=_LOGIN_FAILED_MESSAGE
        )
        provider: oidc_provider.OidcProvider = started.provider
        pending: pending_login_record.PendingLoginRecord = started.pending_login
        try:
            callback_url: str = (
                f"{self._get_callback_address(request, provider.settings.provider_name)}?{request.url.query}"
            )
            identity: external_identity.ExternalIdentity = provider.finish(callback_url, pending.to_pending_login())
            with self._session_factory() as session:
                login_session: login_session_record.LoginSessionRecord = self._oidc.login(
                    session, provider.settings, identity
                )
                session.commit()
            self._cookie.set(request, response, login_session)
            result = OidcLoginOutcome(kind="logged-in", next_path=pending.next_path)
        except (auth_error.AuthError, oidc_provider.OidcLoginError) as error:
            logger.error(f'Logging in through the provider "{provider.settings.provider_name}" failed: {error}')
        return result

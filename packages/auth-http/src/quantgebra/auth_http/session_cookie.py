from fastapi import Request, Response
from quantgebra.auth.core import login_session_record

from . import request_origin


# ======================================================================================================================
class SessionCookie:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, name: str) -> None:
        self.name: str = name

    # ------------------------------------------------------------------------------------------------------------------
    def get_token(self, request: Request) -> str | None:
        result: str | None = request.cookies.get(self.name)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def set(
        self, request: Request, response: Response, login_session: login_session_record.LoginSessionRecord
    ) -> None:
        max_age_seconds: int = int((login_session.expires_datetime - login_session.created_datetime).total_seconds())
        response.set_cookie(
            key=self.name,
            value=login_session.token,
            max_age=max_age_seconds,
            path="/",
            httponly=True,
            samesite="lax",
            secure=request_origin.is_secure(request),
        )

    # ------------------------------------------------------------------------------------------------------------------
    def clear(self, request: Request, response: Response) -> None:
        response.delete_cookie(
            key=self.name,
            path="/",
            httponly=True,
            samesite="lax",
            secure=request_origin.is_secure(request),
        )

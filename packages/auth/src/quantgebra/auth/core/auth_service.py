from datetime import datetime, timedelta, timezone

from sqlalchemy import orm

from . import login_session_record
from . import token_secrets
from . import user_record


# ======================================================================================================================
class AuthService:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    LOCAL: str = user_record.UserRecord.LOCAL_ISSUER
    SERVICE: str = user_record.UserRecord.SERVICE_ISSUER
    API_KEY: str = "api-key"

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, session_duration_minutes: int) -> None:
        self.session_duration_minutes: int = session_duration_minutes

    # ------------------------------------------------------------------------------------------------------------------
    def create_login_session(
        self,
        session: orm.Session,
        user: user_record.UserRecord,
        provider_id: str,
        provider_group_names: list[str],
    ) -> login_session_record.LoginSessionRecord:
        now_datetime: datetime = datetime.now(timezone.utc)
        login_session_record.LoginSessionRecord.delete_expired_before(session, now_datetime)
        user.last_login_datetime = now_datetime
        result: login_session_record.LoginSessionRecord = login_session_record.LoginSessionRecord.create(
            session=session,
            token=token_secrets.new_token(),
            user_id=user.user_id,
            provider_id=provider_id,
            provider_group_names=provider_group_names,
            csrf_token=token_secrets.new_token(),
            created_datetime=now_datetime,
            expires_datetime=now_datetime + timedelta(minutes=self.session_duration_minutes),
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_login_session_for_token(
        self, session: orm.Session, token: str
    ) -> login_session_record.LoginSessionRecord | None:
        result: login_session_record.LoginSessionRecord | None = None
        login_session: login_session_record.LoginSessionRecord | None = (
            login_session_record.LoginSessionRecord.get_by_token(session, token)
        )
        if login_session is not None:
            if login_session.expires_datetime > datetime.now(timezone.utc):
                user: user_record.UserRecord | None = login_session.get_user(session)
                if user is not None:
                    if not user.is_disabled:
                        result = login_session
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def end_login_session(self, session: orm.Session, token: str) -> None:
        login_session_record.LoginSessionRecord.delete_by_token(session, token)

from datetime import datetime
from typing import ClassVar

import sqlalchemy
from sqlalchemy import orm

from . import base
from . import token_secrets
from . import user_record
from . import utc_datetime


# ======================================================================================================================
class LoginSessionRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "sessions"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def create(
        session: orm.Session,
        token: str,
        user_id: str,
        provider_id: str,
        provider_group_names: list[str],
        csrf_token: str,
        created_datetime: datetime,
        expires_datetime: datetime,
    ) -> "LoginSessionRecord":
        result: LoginSessionRecord = LoginSessionRecord(
            token_hash=token_secrets.hash_token(token),
            user_id=user_id,
            provider_id=provider_id,
            provider_group_names=provider_group_names,
            csrf_token=csrf_token,
            created_datetime=created_datetime,
            expires_datetime=expires_datetime,
        )
        result._token = token
        session.add(result)
        session.flush()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_token(session: orm.Session, token: str) -> "LoginSessionRecord | None":
        token_hash: str = token_secrets.hash_token(token)
        result: LoginSessionRecord | None = session.get(LoginSessionRecord, token_hash)
        if result is not None:
            result._restore_token(token)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_token(session: orm.Session, token: str) -> None:
        token_hash: str = token_secrets.hash_token(token)
        statement: sqlalchemy.Delete = sqlalchemy.delete(LoginSessionRecord).where(
            LoginSessionRecord.token_hash == token_hash
        )
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_user_id_keeping(session: orm.Session, user_id: str, keep_token_hash: str | None) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(LoginSessionRecord).where(
            LoginSessionRecord.user_id == user_id
        )
        if keep_token_hash is not None:
            statement = statement.where(LoginSessionRecord.token_hash != keep_token_hash)
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_expired_before(session: orm.Session, now_datetime: datetime) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(LoginSessionRecord).where(
            LoginSessionRecord.expires_datetime < now_datetime
        )
        session.execute(statement)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    token_hash: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    user_id: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.ForeignKey(user_record.UserRecord.user_id, ondelete="CASCADE"), index=True
    )
    provider_id: orm.Mapped[str]
    provider_group_names: orm.Mapped[list[str]] = orm.mapped_column(sqlalchemy.JSON)
    csrf_token: orm.Mapped[str]
    created_datetime: orm.Mapped[datetime] = orm.mapped_column(utc_datetime.UtcDatetime())
    expires_datetime: orm.Mapped[datetime] = orm.mapped_column(utc_datetime.UtcDatetime(), index=True)
    _token: ClassVar[str | None] = None

    # ------------------------------------------------------------------------------------------------------------------
    @property
    def token(self) -> str:
        if self._token is None:
            raise RuntimeError("The login session was not found by its token, so it does not carry that secret.")
        return self._token

    # ------------------------------------------------------------------------------------------------------------------
    def get_user(self, session: orm.Session) -> user_record.UserRecord | None:
        return user_record.UserRecord.get_by_user_id(session, self.user_id)

    # ------------------------------------------------------------------------------------------------------------------
    def _restore_token(self, token: str) -> None:
        if token_secrets.hash_token(token) != self.token_hash:
            raise RuntimeError("The token is not the one whose hash the login keeps.")
        self._token = token

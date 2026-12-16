from datetime import datetime

import sqlalchemy
from sqlalchemy import orm

from ..core import base
from ..core import utc_datetime
from . import oidc_provider


# ======================================================================================================================
class PendingLoginRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "oidc_pending_logins"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def create(
        session: orm.Session,
        provider_id: str,
        pending: oidc_provider.PendingLogin,
        next_path: str,
        expires_datetime: datetime,
    ) -> "PendingLoginRecord":
        result: PendingLoginRecord = PendingLoginRecord(
            state=pending.state,
            provider_id=provider_id,
            nonce=pending.nonce,
            verifier=pending.verifier,
            redirect_uri=pending.redirect_uri,
            next_path=next_path,
            expires_datetime=expires_datetime,
        )
        session.add(result)
        session.flush()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def take(
        session: orm.Session, state: str, provider_id: str, now_datetime: datetime
    ) -> "PendingLoginRecord | None":
        result: PendingLoginRecord | None = None
        pending: PendingLoginRecord | None = session.get(PendingLoginRecord, state)
        if pending is not None:
            session.delete(pending)
            session.flush()
            if pending.provider_id == provider_id:
                if pending.expires_datetime >= now_datetime:
                    result = pending
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_expired_before(session: orm.Session, now_datetime: datetime) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(PendingLoginRecord).where(
            PendingLoginRecord.expires_datetime < now_datetime
        )
        session.execute(statement)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_provider_id(session: orm.Session, provider_id: str) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(PendingLoginRecord).where(
            PendingLoginRecord.provider_id == provider_id
        )
        session.execute(statement)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    state: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    provider_id: orm.Mapped[str] = orm.mapped_column(index=True)
    nonce: orm.Mapped[str]
    verifier: orm.Mapped[str] = orm.mapped_column(sqlalchemy.Text)
    redirect_uri: orm.Mapped[str] = orm.mapped_column(sqlalchemy.Text)
    next_path: orm.Mapped[str] = orm.mapped_column(sqlalchemy.Text)
    expires_datetime: orm.Mapped[datetime] = orm.mapped_column(utc_datetime.UtcDatetime())

    # ------------------------------------------------------------------------------------------------------------------
    def to_pending_login(self) -> oidc_provider.PendingLogin:
        result: oidc_provider.PendingLogin = oidc_provider.PendingLogin(
            state=self.state,
            nonce=self.nonce,
            verifier=self.verifier,
            redirect_uri=self.redirect_uri,
        )
        return result

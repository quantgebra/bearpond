import re
import uuid
from datetime import datetime, timezone

import sqlalchemy
from pydantic import BaseModel
from sqlalchemy import orm

from . import auth_error
from . import base
from . import utc_datetime

_USER_NAME_REGEXP: re.Pattern[str] = re.compile(r"^[a-z0-9][a-z0-9._+@-]{1,253}$")


# ======================================================================================================================
class ServiceAccountInput(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    username: str
    display_name: str


# ======================================================================================================================
class UserRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "users"
    __table_args__ = (
        sqlalchemy.UniqueConstraint("issuer", "subject", name="users_issuer_subject_unique"),
        sqlalchemy.Index(
            "users_local_username_unique",
            "username",
            unique=True,
            postgresql_where=sqlalchemy.text("issuer = 'local'"),
            sqlite_where=sqlalchemy.text("issuer = 'local'"),
        ),
    )
    LOCAL_ISSUER: str = "local"
    SERVICE_ISSUER: str = "service"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def sanitize_username(username: str) -> str:
        result: str = username.strip().lower()
        if _USER_NAME_REGEXP.fullmatch(result) is None:
            raise auth_error.AuthError(
                "invalid_request",
                "A user name is 2 to 254 characters, such as an email address: lower case letters, digits and "
                ". _ - + @ only, starting with a letter or a digit.",
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def create_service_account(session: orm.Session, request: ServiceAccountInput) -> "UserRecord":
        username: str = UserRecord.sanitize_username(request.username)
        existing: UserRecord | None = UserRecord.get_by_issuer_and_username(
            session, UserRecord.SERVICE_ISSUER, username
        )
        if existing is not None:
            raise auth_error.AuthError("conflict", f'There is already a service account named "{username}".')
        user_id: str = uuid.uuid4().hex
        result: UserRecord = UserRecord(
            user_id=user_id,
            issuer=UserRecord.SERVICE_ISSUER,
            subject=user_id,
            username=username,
            display_name=request.display_name.strip() or username,
            email=None,
            is_disabled=False,
            created_datetime=datetime.now(timezone.utc),
        )
        result.save(session)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_user_id(session: orm.Session, user_id: str) -> "UserRecord | None":
        return session.get(UserRecord, user_id)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_user_id_or_refuse(session: orm.Session, user_id: str) -> "UserRecord":
        result: UserRecord | None = UserRecord.get_by_user_id(session, user_id)
        if result is None:
            raise auth_error.AuthError("invalid_request", "There is no such user.")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_issuer_and_subject(session: orm.Session, issuer: str, subject: str) -> "UserRecord | None":
        statement: sqlalchemy.Select = sqlalchemy.select(UserRecord).where(
            UserRecord.issuer == issuer, UserRecord.subject == subject
        )
        return session.scalars(statement).first()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_issuer_and_username(session: orm.Session, issuer: str, username: str) -> "UserRecord | None":
        statement: sqlalchemy.Select = sqlalchemy.select(UserRecord).where(
            UserRecord.issuer == issuer, UserRecord.username == username.lower()
        )
        return session.scalars(statement).first()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_by_user_ids(session: orm.Session, user_ids: list[str]) -> dict[str, "UserRecord"]:
        result: dict[str, UserRecord] = {}
        if user_ids:
            statement: sqlalchemy.Select = sqlalchemy.select(UserRecord).where(UserRecord.user_id.in_(set(user_ids)))
            for user in session.scalars(statement):
                result[user.user_id] = user
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all(session: orm.Session) -> "list[UserRecord]":
        statement: sqlalchemy.Select = sqlalchemy.select(UserRecord).order_by(UserRecord.username)
        return list(session.scalars(statement))

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def count_all(session: orm.Session) -> int:
        statement: sqlalchemy.Select = sqlalchemy.select(sqlalchemy.func.count()).select_from(UserRecord)
        return int(session.scalar(statement) or 0)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def count_active_by_issuer(session: orm.Session, issuer: str) -> int:
        statement: sqlalchemy.Select = (
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(UserRecord)
            .where(UserRecord.issuer == issuer, UserRecord.is_disabled.is_(False))
        )
        return int(session.scalar(statement) or 0)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user_id: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    issuer: orm.Mapped[str]
    subject: orm.Mapped[str]
    username: orm.Mapped[str] = orm.mapped_column(index=True)
    display_name: orm.Mapped[str]
    email: orm.Mapped[str | None]
    is_disabled: orm.Mapped[bool]
    created_datetime: orm.Mapped[datetime] = orm.mapped_column(utc_datetime.UtcDatetime())
    last_login_datetime: orm.Mapped[datetime | None] = orm.mapped_column(utc_datetime.UtcDatetime())

    # ------------------------------------------------------------------------------------------------------------------
    def save(self, session: orm.Session) -> None:
        session.add(self)
        session.flush()

    # ------------------------------------------------------------------------------------------------------------------
    def disable(self, session: orm.Session, acting_user: "UserRecord") -> None:
        if self.user_id == acting_user.user_id:
            raise auth_error.AuthError("invalid_request", "You cannot disable your own account.")
        from . import login_session_record

        self.is_disabled = True
        login_session_record.LoginSessionRecord.delete_by_user_id_keeping(session, self.user_id, None)

    # ------------------------------------------------------------------------------------------------------------------
    def enable(self) -> None:
        self.is_disabled = False

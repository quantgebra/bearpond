import re
import uuid
from datetime import datetime

import sqlalchemy
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import base
from quantgebra.auth.core import utc_datetime
from sqlalchemy import orm

_ROLE_NAME_REGEXP: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


# ======================================================================================================================
class RoleRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "roles"
    ADMINISTRATORS: str = "administrators"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def sanitize_role_names(role_names: list[str]) -> list[str]:
        result: list[str] = []
        for role_name in role_names:
            trimmed_name: str = role_name.strip()
            if trimmed_name != "":
                if not RoleRecord.is_valid_role_name(trimmed_name):
                    raise auth_error.AuthError(
                        "invalid_request",
                        f'"{trimmed_name}" is not a role name: use letters, digits and . _ : - only, up to 64 characters.',
                    )
                if trimmed_name not in result:
                    result.append(trimmed_name)
        result.sort()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def is_valid_role_name(role_name: str) -> bool:
        return _ROLE_NAME_REGEXP.fullmatch(role_name) is not None

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def create(
        session: orm.Session,
        role_name: str,
        description: str,
        created_datetime: datetime,
        generated_kind: str | None = None,
        generated_subject: str | None = None,
    ) -> "RoleRecord":
        result: RoleRecord = RoleRecord(
            role_id=uuid.uuid4().hex,
            role_name=role_name,
            description=description,
            created_datetime=created_datetime,
            generated_kind=generated_kind,
            generated_subject=generated_subject,
        )
        session.add(result)
        session.flush()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_role_id(session: orm.Session, role_id: str) -> "RoleRecord | None":
        return session.get(RoleRecord, role_id)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_role_name(session: orm.Session, role_name: str) -> "RoleRecord | None":
        statement: sqlalchemy.Select = sqlalchemy.select(RoleRecord).where(RoleRecord.role_name == role_name)
        return session.scalars(statement).first()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_by_role_names(session: orm.Session, role_names: list[str]) -> "list[RoleRecord]":
        result: list[RoleRecord] = []
        if role_names:
            statement: sqlalchemy.Select = sqlalchemy.select(RoleRecord).where(RoleRecord.role_name.in_(role_names))
            result = list(session.scalars(statement))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_by_role_names_or_refuse(session: orm.Session, role_names: list[str]) -> "list[RoleRecord]":
        result: list[RoleRecord] = RoleRecord.get_all_by_role_names(session, role_names)
        found_names: set[str] = {role.role_name for role in result}
        missing_names: list[str] = []
        for role_name in role_names:
            if role_name not in found_names:
                missing_names.append(role_name)
        if missing_names:
            quoted_names: str = ", ".join(f'"{role_name}"' for role_name in missing_names)
            raise auth_error.AuthError("invalid_request", f"There is no role named {quoted_names}: add it on the Roles page.")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_by_role_ids(session: orm.Session, role_ids: list[str]) -> "list[RoleRecord]":
        result: list[RoleRecord] = []
        if role_ids:
            statement: sqlalchemy.Select = sqlalchemy.select(RoleRecord).where(RoleRecord.role_id.in_(role_ids))
            result = list(session.scalars(statement))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all(session: orm.Session) -> "list[RoleRecord]":
        statement: sqlalchemy.Select = sqlalchemy.select(RoleRecord).order_by(RoleRecord.role_name)
        return list(session.scalars(statement))

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_generated_by_role_names(session: orm.Session, role_names: list[str]) -> "list[RoleRecord]":
        result: list[RoleRecord] = []
        if role_names:
            statement: sqlalchemy.Select = sqlalchemy.select(RoleRecord).where(
                RoleRecord.role_name.in_(role_names), RoleRecord.generated_kind.is_not(None)
            )
            result = list(session.scalars(statement))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_missing_role_names(session: orm.Session, role_names: list[str]) -> list[str]:
        records: list[RoleRecord] = RoleRecord.get_all_by_role_names(session, role_names)
        found_names: set[str] = {role.role_name for role in records}
        result: list[str] = []
        for role_name in role_names:
            if role_name not in found_names:
                result.append(role_name)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def ensure_exist(session: orm.Session, role_names: list[str], created_datetime: datetime) -> None:
        distinct_names: list[str] = sorted(set(role_names))
        missing_names: list[str] = RoleRecord.get_missing_role_names(session, distinct_names)
        for role_name in missing_names:
            RoleRecord.create(session, role_name, "", created_datetime)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    role_id: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    role_name: orm.Mapped[str] = orm.mapped_column(unique=True)
    description: orm.Mapped[str]
    created_datetime: orm.Mapped[datetime] = orm.mapped_column(utc_datetime.UtcDatetime())
    generated_kind: orm.Mapped[str | None]
    generated_subject: orm.Mapped[str | None]

    # ------------------------------------------------------------------------------------------------------------------
    def is_generated(self) -> bool:
        return self.generated_kind is not None and self.generated_subject is not None

    # ------------------------------------------------------------------------------------------------------------------
    def delete(self, session: orm.Session) -> None:
        session.delete(self)

    # ------------------------------------------------------------------------------------------------------------------
    def rename(self, role_name: str) -> None:
        self.role_name = role_name

    # ------------------------------------------------------------------------------------------------------------------
    def __eq__(self, other: object) -> bool:
        result: bool = False
        if isinstance(other, RoleRecord):
            result = self.role_id == other.role_id
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def __hash__(self) -> int:
        return hash(self.role_id)

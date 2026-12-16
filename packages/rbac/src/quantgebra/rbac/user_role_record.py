import uuid

import sqlalchemy
from quantgebra.auth.core import base
from quantgebra.auth.core import user_record
from sqlalchemy import orm

from . import role_record


# ======================================================================================================================
class UserRoleRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "user_roles"
    __table_args__ = (sqlalchemy.UniqueConstraint("user_id", "role_id", name="user_roles_user_role_unique"),)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def create(session: orm.Session, user_id: str, role_id: str) -> "UserRoleRecord":
        result: UserRoleRecord = UserRoleRecord(membership_id=uuid.uuid4().hex, user_id=user_id, role_id=role_id)
        session.add(result)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_role_names_by_user_id(session: orm.Session, user_id: str) -> list[str]:
        role_names_by_user: dict[str, list[str]] = UserRoleRecord.get_role_names_by_user_ids(session, [user_id])
        return role_names_by_user.get(user_id, [])

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_role_names_by_user_ids(session: orm.Session, user_ids: list[str]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {user_id: [] for user_id in user_ids}
        if user_ids:
            statement: sqlalchemy.Select = (
                sqlalchemy.select(UserRoleRecord.user_id, role_record.RoleRecord.role_name)
                .join(role_record.RoleRecord, role_record.RoleRecord.role_id == UserRoleRecord.role_id)
                .where(UserRoleRecord.user_id.in_(user_ids))
                .order_by(role_record.RoleRecord.role_name)
            )
            for row in session.execute(statement):
                user_id: str = row[0]
                role_name: str = row[1]
                role_names: list[str] = result[user_id]
                role_names.append(role_name)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_counts_by_role_id(session: orm.Session, role_ids: list[str]) -> dict[str, int]:
        result: dict[str, int] = {role_id: 0 for role_id in role_ids}
        if role_ids:
            statement: sqlalchemy.Select = (
                sqlalchemy.select(UserRoleRecord.role_id, sqlalchemy.func.count())
                .where(UserRoleRecord.role_id.in_(role_ids))
                .group_by(UserRoleRecord.role_id)
            )
            for row in session.execute(statement):
                result[row[0]] = int(row[1])
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_by_user_id(session: orm.Session, user_id: str) -> "list[UserRoleRecord]":
        statement: sqlalchemy.Select = sqlalchemy.select(UserRoleRecord).where(UserRoleRecord.user_id == user_id)
        return list(session.scalars(statement))

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def set_user_roles(
        session: orm.Session, user: user_record.UserRecord, roles: list[role_record.RoleRecord]
    ) -> None:
        current_memberships: list[UserRoleRecord] = UserRoleRecord.get_all_by_user_id(session, user.user_id)
        unchanged_roles: set[role_record.RoleRecord] = set()
        for membership in current_memberships:
            wanted_roles: list[role_record.RoleRecord] = []
            for role in roles:
                if role.role_id == membership.role_id:
                    wanted_roles.append(role)
            if wanted_roles:
                unchanged_roles.add(wanted_roles[0])
            else:
                membership.delete(session)
        for role in roles:
            if role not in unchanged_roles:
                UserRoleRecord.create(session, user.user_id, role.role_id)
        session.flush()

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    membership_id: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    user_id: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.ForeignKey(user_record.UserRecord.user_id, ondelete="CASCADE"), index=True
    )
    role_id: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.ForeignKey(role_record.RoleRecord.role_id, ondelete="CASCADE"), index=True
    )

    # ------------------------------------------------------------------------------------------------------------------
    def delete(self, session: orm.Session) -> None:
        session.delete(self)

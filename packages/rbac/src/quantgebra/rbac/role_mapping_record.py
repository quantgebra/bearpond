import uuid

import sqlalchemy
from quantgebra.auth.core import base
from sqlalchemy import orm

from . import role_record


# ======================================================================================================================
class RoleMappingRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "role_mappings"
    __table_args__ = (
        sqlalchemy.UniqueConstraint("provider_id", "provider_group_name", "role_id", name="role_mappings_unique"),
    )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def create(session: orm.Session, provider_id: str, provider_group_name: str, role_id: str) -> "RoleMappingRecord":
        result: RoleMappingRecord = RoleMappingRecord(
            mapping_id=uuid.uuid4().hex,
            provider_id=provider_id,
            provider_group_name=provider_group_name,
            role_id=role_id,
        )
        session.add(result)
        session.flush()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_provider_group_and_role(
        session: orm.Session, provider_id: str, provider_group_name: str, role_id: str
    ) -> "RoleMappingRecord | None":
        statement: sqlalchemy.Select = sqlalchemy.select(RoleMappingRecord).where(
            RoleMappingRecord.provider_id == provider_id,
            RoleMappingRecord.provider_group_name == provider_group_name,
            RoleMappingRecord.role_id == role_id,
        )
        return session.scalars(statement).first()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all(session: orm.Session) -> "list[RoleMappingRecord]":
        statement: sqlalchemy.Select = sqlalchemy.select(RoleMappingRecord).order_by(
            RoleMappingRecord.provider_id, RoleMappingRecord.provider_group_name, RoleMappingRecord.role_id
        )
        return list(session.scalars(statement))

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_counts_by_role_id(session: orm.Session, role_ids: list[str]) -> dict[str, int]:
        result: dict[str, int] = {role_id: 0 for role_id in role_ids}
        if role_ids:
            statement: sqlalchemy.Select = (
                sqlalchemy.select(RoleMappingRecord.role_id, sqlalchemy.func.count())
                .where(RoleMappingRecord.role_id.in_(role_ids))
                .group_by(RoleMappingRecord.role_id)
            )
            for row in session.execute(statement):
                result[row[0]] = int(row[1])
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_mapped_role_names(
        session: orm.Session, provider_id: str, provider_group_names: list[str]
    ) -> list[str]:
        result: list[str] = []
        if provider_group_names:
            statement: sqlalchemy.Select = (
                sqlalchemy.select(role_record.RoleRecord.role_name)
                .select_from(RoleMappingRecord)
                .join(role_record.RoleRecord, role_record.RoleRecord.role_id == RoleMappingRecord.role_id)
                .where(
                    RoleMappingRecord.provider_id == provider_id,
                    RoleMappingRecord.provider_group_name.in_(provider_group_names),
                )
                .distinct()
                .order_by(role_record.RoleRecord.role_name)
            )
            result = list(session.scalars(statement))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_provider_id(session: orm.Session, provider_id: str) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(RoleMappingRecord).where(
            RoleMappingRecord.provider_id == provider_id
        )
        session.execute(statement)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    mapping_id: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    provider_id: orm.Mapped[str] = orm.mapped_column(index=True)
    provider_group_name: orm.Mapped[str]
    role_id: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.ForeignKey(role_record.RoleRecord.role_id, ondelete="CASCADE"), index=True
    )

    # ------------------------------------------------------------------------------------------------------------------
    def delete(self, session: orm.Session) -> None:
        session.delete(self)

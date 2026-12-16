import uuid
from datetime import datetime

import sqlalchemy
from sqlalchemy import orm

from . import base
from . import utc_datetime


# ======================================================================================================================
class ProviderGroupRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "provider_groups"
    __table_args__ = (
        sqlalchemy.UniqueConstraint("provider_id", "provider_group_name", name="provider_groups_unique"),
    )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def sanitize_group_name_lengths(provider_group_names: list[str]) -> list[str]:
        kept_names: set[str] = set()
        for provider_group_name in provider_group_names:
            if 0 < len(provider_group_name) <= 256:
                kept_names.add(provider_group_name)
        return sorted(kept_names)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def record_seen(
        session: orm.Session, provider_id: str, provider_group_names: list[str], seen_datetime: datetime
    ) -> None:
        known_groups: list[ProviderGroupRecord] = []
        if provider_group_names:
            statement: sqlalchemy.Select = sqlalchemy.select(ProviderGroupRecord).where(
                ProviderGroupRecord.provider_id == provider_id,
                ProviderGroupRecord.provider_group_name.in_(provider_group_names),
            )
            known_groups = list(session.scalars(statement))
        known_names: set[str] = {record.provider_group_name for record in known_groups}
        for record in known_groups:
            record.seen_datetime = seen_datetime
        for provider_group_name in set(provider_group_names):
            if provider_group_name not in known_names:
                session.add(
                    ProviderGroupRecord(
                        provider_group_id=uuid.uuid4().hex,
                        provider_id=provider_id,
                        provider_group_name=provider_group_name,
                        seen_datetime=seen_datetime,
                    )
                )
        session.flush()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all(session: orm.Session) -> "list[ProviderGroupRecord]":
        statement: sqlalchemy.Select = sqlalchemy.select(ProviderGroupRecord).order_by(
            ProviderGroupRecord.provider_id, ProviderGroupRecord.provider_group_name
        )
        return list(session.scalars(statement))

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def delete_by_provider_id(session: orm.Session, provider_id: str) -> None:
        statement: sqlalchemy.Delete = sqlalchemy.delete(ProviderGroupRecord).where(
            ProviderGroupRecord.provider_id == provider_id
        )
        session.execute(statement)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_group_id: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    provider_id: orm.Mapped[str] = orm.mapped_column(index=True)
    provider_group_name: orm.Mapped[str]
    seen_datetime: orm.Mapped[datetime] = orm.mapped_column(utc_datetime.UtcDatetime())

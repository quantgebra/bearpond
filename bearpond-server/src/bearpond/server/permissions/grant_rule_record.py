import sqlalchemy
from quantgebra.auth.core import base
from quantgebra.rbac import role_record
from sqlalchemy import orm

from . import grant
from . import grant_rule


# ======================================================================================================================
class GrantRuleRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "grant_rules"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_rules(session: orm.Session) -> list[grant_rule.GrantRule]:
        statement: sqlalchemy.Select = sqlalchemy.select(GrantRuleRecord).order_by(GrantRuleRecord.rule_id)
        records: list[GrantRuleRecord] = list(session.scalars(statement))
        role_ids: list[str] = [record.role_id for record in records]
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_ids(session, role_ids)
        role_names_by_id: dict[str, str] = {role.role_id: role.role_name for role in roles}
        result: list[grant_rule.GrantRule] = []
        for record in records:
            stored_grant: grant.Grant = grant.Grant(
                permission=record.permission, subject=record.subject, subject_kind=record.subject_kind
            )
            result.append(
                grant_rule.GrantRule(
                    role_name=role_names_by_id.get(record.role_id, record.role_id), grants=[stored_grant]
                )
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def replace_all(session: orm.Session, rules: list[grant_rule.GrantRule]) -> None:
        role_names: list[str] = [rule.role_name for rule in rules]
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
            session, role_names
        )
        role_ids_by_name: dict[str, str] = {role.role_name: role.role_id for role in roles}
        session.execute(sqlalchemy.delete(GrantRuleRecord))
        for rule in rules:
            for each_grant in rule.grants:
                session.add(
                    GrantRuleRecord(
                        role_id=role_ids_by_name[rule.role_name],
                        permission=each_grant.permission,
                        subject=each_grant.subject,
                        subject_kind=each_grant.subject_kind,
                    )
                )
        session.flush()

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    rule_id: orm.Mapped[int] = orm.mapped_column(primary_key=True, autoincrement=True)
    role_id: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.ForeignKey(role_record.RoleRecord.role_id, ondelete="CASCADE"), index=True
    )
    permission: orm.Mapped[str]
    subject: orm.Mapped[str | None]
    subject_kind: orm.Mapped[str | None]

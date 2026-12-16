from datetime import datetime, timezone

from pydantic import BaseModel
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import provider_group_record
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record
from quantgebra.auth.oidc import oidc_provider_record
from sqlalchemy import orm

from . import role_mapping_record
from . import role_policy
from . import role_record
from . import user_role_record


# ======================================================================================================================
class RoleInput(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    role_name: str
    description: str


# ======================================================================================================================
class MappingInput(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    provider_group_name: str
    role_name: str


# ======================================================================================================================
class MappedFromView(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    provider_group_name: str


# ======================================================================================================================
class RoleView(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    role_name: str
    description: str
    created_datetime: datetime
    is_generated: bool
    member_count: int
    rule_count: int
    mapped_from: list[MappedFromView]


# ======================================================================================================================
class ProviderGroupView(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    provider_group_name: str
    last_seen_datetime: datetime
    mapped_to_role_names: list[str]


# ======================================================================================================================
class RoleService:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def start_up(session: orm.Session) -> bool:
        result: bool = role_record.RoleRecord.get_by_role_name(session, role_record.RoleRecord.ADMINISTRATORS) is None
        role_record.RoleRecord.ensure_exist(
            session, [role_record.RoleRecord.ADMINISTRATORS], datetime.now(timezone.utc)
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_role_names_of_user(session: orm.Session, user: user_record.UserRecord) -> list[str]:
        result: list[str] = user_role_record.UserRoleRecord.get_role_names_by_user_id(session, user.user_id)
        result.sort()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_role_names_of_login(
        session: orm.Session, user: user_record.UserRecord, login_session: login_session_record.LoginSessionRecord
    ) -> list[str]:
        given_role_names: list[str] = RoleService.get_role_names_of_user(session, user)
        provider_role_names: list[str] = role_mapping_record.RoleMappingRecord.get_mapped_role_names(
            session, login_session.provider_id, login_session.provider_group_names
        )
        result: list[str] = sorted(set(provider_role_names) | set(given_role_names))
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, policy: role_policy.RolePolicy) -> None:
        self._policy: role_policy.RolePolicy = policy

    # ------------------------------------------------------------------------------------------------------------------
    def get_roles(self, session: orm.Session) -> list[RoleView]:
        result: list[RoleView] = []
        records: list[role_record.RoleRecord] = role_record.RoleRecord.get_all(session)
        mappings: list[role_mapping_record.RoleMappingRecord] = role_mapping_record.RoleMappingRecord.get_all(session)
        provider_names_by_id: dict[str, str] = self._get_provider_names_by_id(session)
        role_ids: list[str] = [record.role_id for record in records]
        member_counts: dict[str, int] = user_role_record.UserRoleRecord.get_counts_by_role_id(session, role_ids)
        rule_counts: dict[str, int] = self._policy.get_rule_counts_by_role_name(session)

        for record in records:
            mapped_from: list[MappedFromView] = []
            for mapping in mappings:
                if mapping.role_id == record.role_id:
                    mapped_from.append(
                        MappedFromView(
                            provider_name=provider_names_by_id.get(mapping.provider_id, mapping.provider_id),
                            provider_group_name=mapping.provider_group_name,
                        )
                    )
            mapped_from.sort(key=lambda view: (view.provider_name, view.provider_group_name))
            result.append(
                RoleView(
                    role_name=record.role_name,
                    description=record.description,
                    created_datetime=record.created_datetime,
                    is_generated=record.is_generated(),
                    member_count=member_counts.get(record.role_id, 0),
                    rule_count=rule_counts.get(record.role_name, 0),
                    mapped_from=mapped_from,
                )
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_provider_groups(self, session: orm.Session) -> list[ProviderGroupView]:
        records: list[provider_group_record.ProviderGroupRecord] = provider_group_record.ProviderGroupRecord.get_all(
            session
        )
        mappings: list[role_mapping_record.RoleMappingRecord] = role_mapping_record.RoleMappingRecord.get_all(session)
        provider_names_by_id: dict[str, str] = self._get_provider_names_by_id(session)
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all(session)
        role_names_by_id: dict[str, str] = {role.role_id: role.role_name for role in roles}
        result: list[ProviderGroupView] = []
        for record in records:
            mapped_to_role_names: list[str] = []
            for mapping in mappings:
                if mapping.provider_id == record.provider_id:
                    if mapping.provider_group_name == record.provider_group_name:
                        mapped_to_role_names.append(role_names_by_id.get(mapping.role_id, mapping.role_id))
            mapped_to_role_names.sort()
            result.append(
                ProviderGroupView(
                    provider_name=provider_names_by_id.get(record.provider_id, record.provider_id),
                    provider_group_name=record.provider_group_name,
                    last_seen_datetime=record.seen_datetime,
                    mapped_to_role_names=mapped_to_role_names,
                )
            )
        result.sort(key=lambda view: (view.provider_name, view.provider_group_name))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def create_role(self, session: orm.Session, request: RoleInput) -> None:
        cleaned_names: list[str] = role_record.RoleRecord.sanitize_role_names([request.role_name])
        role_name: str = cleaned_names[0] if cleaned_names else ""
        if role_name == "":
            raise auth_error.AuthError("invalid_request", "A role needs a name.")
        if self._policy.is_reserved_role_name(role_name):
            raise auth_error.AuthError(
                "invalid_request", f'"{role_name}" is a name that is kept for the roles that the server makes.'
            )
        if role_record.RoleRecord.get_by_role_name(session, role_name) is not None:
            raise auth_error.AuthError("conflict", f'There is already a role named "{role_name}".')
        role_record.RoleRecord.create(session, role_name, request.description.strip(), datetime.now().astimezone())

    # ------------------------------------------------------------------------------------------------------------------
    def change_description(self, session: orm.Session, role_name: str, description: str) -> None:
        role: role_record.RoleRecord | None = role_record.RoleRecord.get_by_role_name(session, role_name)
        if role is None:
            raise auth_error.AuthError("not_found", f'There is no role named "{role_name}".')
        if role.is_generated():
            raise auth_error.AuthError(
                "invalid_request",
                f'The server made "{role_name}" and writes its description itself, so it cannot be changed.',
            )
        role.description = description.strip()

    # ------------------------------------------------------------------------------------------------------------------
    def remove_role(self, session: orm.Session, role_name: str) -> None:
        role_view: RoleView | None = None
        for view in self.get_roles(session):
            if view.role_name == role_name:
                role_view = view
        record: role_record.RoleRecord | None = role_record.RoleRecord.get_by_role_name(session, role_name)
        if role_view is None or record is None:
            raise auth_error.AuthError("not_found", f'There is no role named "{role_name}".')
        if role_name == role_record.RoleRecord.ADMINISTRATORS:
            raise auth_error.AuthError("conflict", f'"{role_name}" is the role of the administrators, which is always there.')
        if role_view.member_count > 0:
            raise auth_error.AuthError(
                "conflict", f'{role_view.member_count} user(s) are in "{role_name}": take them out of it first.'
            )
        if role_view.rule_count > 0:
            raise auth_error.AuthError(
                "conflict", f'{role_view.rule_count} rule(s) name "{role_name}": remove them first.'
            )
        if role_view.mapped_from:
            raise auth_error.AuthError(
                "conflict",
                f'{len(role_view.mapped_from)} provider group(s) are mapped to "{role_name}": remove the mappings first.',
            )
        record.delete(session)

    # ------------------------------------------------------------------------------------------------------------------
    def add_mapping(self, session: orm.Session, request: MappingInput) -> None:
        provider_name: str = request.provider_name.strip()
        provider_group_name: str = request.provider_group_name.strip()
        role_name: str = request.role_name.strip()
        provider: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(session, provider_name)
        )
        role: role_record.RoleRecord | None = role_record.RoleRecord.get_by_role_name(session, role_name)
        if provider is None:
            raise auth_error.AuthError("invalid_request", f'There is no provider named "{provider_name}".')
        if provider_group_name == "" or len(provider_group_name) > 256:
            raise auth_error.AuthError("invalid_request", "A provider group is named with up to 256 characters.")
        if role is None:
            raise auth_error.AuthError("invalid_request", f'There is no role named "{role_name}": add it first.')
        existing: role_mapping_record.RoleMappingRecord | None = (
            role_mapping_record.RoleMappingRecord.get_by_provider_group_and_role(
                session, provider.provider_id, provider_group_name, role.role_id
            )
        )
        if existing is None:
            role_mapping_record.RoleMappingRecord.create(
                session, provider.provider_id, provider_group_name, role.role_id
            )

    # ------------------------------------------------------------------------------------------------------------------
    def remove_mapping(self, session: orm.Session, request: MappingInput) -> None:
        provider: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(session, request.provider_name)
        )
        role: role_record.RoleRecord | None = role_record.RoleRecord.get_by_role_name(session, request.role_name)
        mapping: role_mapping_record.RoleMappingRecord | None = None
        if provider is not None:
            if role is not None:
                mapping = role_mapping_record.RoleMappingRecord.get_by_provider_group_and_role(
                    session, provider.provider_id, request.provider_group_name, role.role_id
                )
        if mapping is not None:
            mapping.delete(session)

    # ------------------------------------------------------------------------------------------------------------------
    def _get_provider_names_by_id(self, session: orm.Session) -> dict[str, str]:
        providers: list[oidc_provider_record.OidcProviderRecord] = oidc_provider_record.OidcProviderRecord.get_all(
            session
        )
        result: dict[str, str] = {provider.provider_id: provider.provider_name for provider in providers}
        return result

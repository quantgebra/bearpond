from datetime import datetime, timezone

from pydantic import BaseModel
from barnowl_auth.core import auth_error
from barnowl_rbac import role_mapping_record
from barnowl_rbac import role_record
from sqlalchemy import orm

from . import auth_config
from . import auth_settings_record
from .permissions import grant
from .permissions import grant_rule
from .permissions import grant_rule_record
from .permissions import permission_definition

_LONGEST_SESSION_MINUTES: int = 43200


# ======================================================================================================================
class DanglingGrant(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    role_name: str
    grant: grant.Grant
    problem: str


# ======================================================================================================================
class AuthSettingsService:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, current_config: auth_config.CurrentAuthConfig) -> None:
        self._current_config: auth_config.CurrentAuthConfig = current_config

    # ------------------------------------------------------------------------------------------------------------------
    def load_stored_settings(self, session: orm.Session) -> None:
        stored_settings: auth_config.StoredAuthSettings | None = (
            auth_settings_record.AuthSettingsRecord.get_stored_settings(session)
        )
        if stored_settings is not None:
            stored_rules: list[grant_rule.GrantRule] = grant_rule_record.GrantRuleRecord.get_all_rules(session)
            self._current_config.config = self._current_config.config.with_settings(stored_settings, stored_rules)

    # ------------------------------------------------------------------------------------------------------------------
    def update_settings(self, session: orm.Session, settings: auth_config.StoredAuthSettings) -> None:
        if not 1 <= settings.session_duration_minutes <= _LONGEST_SESSION_MINUTES:
            raise auth_error.AuthError(
                "invalid_request", f"A login lasts from 1 to {_LONGEST_SESSION_MINUTES} minutes."
            )
        new_config: auth_config.AuthConfig = self._current_config.config.with_settings(
            settings, self._current_config.config.rules
        )
        self._check_somebody_can_administer(session, new_config)
        self._ensure_roles_of(session, self._current_config.config.rules)
        auth_settings_record.AuthSettingsRecord.save_stored_settings(session, settings)
        grant_rule_record.GrantRuleRecord.replace_all(session, self._current_config.config.rules)
        self._current_config.config = new_config

    # ------------------------------------------------------------------------------------------------------------------
    def replace_rules(self, session: orm.Session, rules: list[grant_rule.GrantRule]) -> None:
        role_names: list[str] = []
        for rule in rules:
            role_names.append(rule.role_name)
            self._check_grants_are_known(rule)
        missing_names: list[str] = role_record.RoleRecord.get_missing_role_names(session, role_names)
        if missing_names:
            raise auth_error.AuthError(
                "invalid_request", f"There is no role named {', '.join(missing_names)}: add it first."
            )
        current_settings: auth_config.StoredAuthSettings = auth_config.StoredAuthSettings(
            session_duration_minutes=self._current_config.config.session_duration_minutes,
            is_local_enabled=self._current_config.config.is_local_enabled,
        )
        new_config: auth_config.AuthConfig = self._current_config.config.with_settings(current_settings, rules)
        self._check_somebody_can_administer(session, new_config)
        auth_settings_record.AuthSettingsRecord.save_stored_settings(session, current_settings)
        grant_rule_record.GrantRuleRecord.replace_all(session, rules)
        self._current_config.config = new_config

    # ------------------------------------------------------------------------------------------------------------------
    def rename_subject_grants(
        self, session: orm.Session, subject_kind: str, old_subject: str, new_subject: str
    ) -> None:
        has_renamed_grants: bool = False
        updated_rules: list[grant_rule.GrantRule] = []
        for rule in self._current_config.config.rules:
            updated_grants: list[grant.Grant] = []
            for each_grant in rule.grants:
                is_matching_subject: bool = (
                    each_grant.subject_kind == subject_kind and each_grant.subject == old_subject
                )
                if is_matching_subject:
                    has_renamed_grants = True
                    rewritten_grant: grant.Grant = grant.Grant(
                        permission=each_grant.permission,
                        subject=new_subject,
                        subject_kind=each_grant.subject_kind,
                    )
                    if rewritten_grant not in updated_grants:
                        updated_grants.append(rewritten_grant)
                elif each_grant not in updated_grants:
                    updated_grants.append(each_grant)
            if updated_grants:
                updated_rule: grant_rule.GrantRule = grant_rule.GrantRule(
                    role_name=rule.role_name, grants=updated_grants
                )
                updated_rules.append(updated_rule)

        if has_renamed_grants:
            current_settings: auth_config.StoredAuthSettings = auth_config.StoredAuthSettings(
                session_duration_minutes=self._current_config.config.session_duration_minutes,
                is_local_enabled=self._current_config.config.is_local_enabled,
            )
            new_config: auth_config.AuthConfig = self._current_config.config.with_settings(
                current_settings, updated_rules
            )
            self._ensure_roles_of(session, updated_rules)
            auth_settings_record.AuthSettingsRecord.save_stored_settings(session, current_settings)
            grant_rule_record.GrantRuleRecord.replace_all(session, updated_rules)
            self._current_config.config = new_config

    # ------------------------------------------------------------------------------------------------------------------
    def remove_subject_grants(self, session: orm.Session, subject_kind: str, subject: str) -> None:
        has_removed_grants: bool = False
        kept_rules: list[grant_rule.GrantRule] = []
        for rule in self._current_config.config.rules:
            kept_grants: list[grant.Grant] = []
            for each_grant in rule.grants:
                is_matching_subject: bool = (
                    each_grant.subject_kind == subject_kind and each_grant.subject == subject
                )
                if is_matching_subject:
                    has_removed_grants = True
                else:
                    kept_grants.append(each_grant)
            if kept_grants:
                kept_rule: grant_rule.GrantRule = grant_rule.GrantRule(role_name=rule.role_name, grants=kept_grants)
                kept_rules.append(kept_rule)

        if has_removed_grants:
            current_settings: auth_config.StoredAuthSettings = auth_config.StoredAuthSettings(
                session_duration_minutes=self._current_config.config.session_duration_minutes,
                is_local_enabled=self._current_config.config.is_local_enabled,
            )
            new_config: auth_config.AuthConfig = self._current_config.config.with_settings(
                current_settings, kept_rules
            )
            self._ensure_roles_of(session, kept_rules)
            auth_settings_record.AuthSettingsRecord.save_stored_settings(session, current_settings)
            grant_rule_record.GrantRuleRecord.replace_all(session, kept_rules)
            self._current_config.config = new_config

    # ------------------------------------------------------------------------------------------------------------------
    def find_dangling_grants(self) -> list[DanglingGrant]:
        result: list[DanglingGrant] = []
        for rule in self._current_config.config.rules:
            for each_grant in rule.grants:
                problem: str | None = self._find_problem_with(each_grant)
                if problem is not None:
                    result.append(DanglingGrant(role_name=rule.role_name, grant=each_grant, problem=problem))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _check_grants_are_known(self, rule: grant_rule.GrantRule) -> None:
        for each_grant in rule.grants:
            problem: str | None = self._find_problem_with(each_grant)
            if problem is not None:
                raise auth_error.AuthError("invalid_request", problem)

    # ------------------------------------------------------------------------------------------------------------------
    def _find_problem_with(self, each_grant: grant.Grant) -> str | None:
        definition: permission_definition.PermissionDefinition | None = self._current_config.config.catalog.find_definition(
            each_grant.permission
        )
        problem: str | None = None
        if definition is None:
            problem = f'There is no permission "{each_grant.permission}".'
        elif each_grant.subject_kind is not None:
            if each_grant.subject_kind not in definition.subject_kinds:
                problem = f'The permission "{each_grant.permission}" cannot be limited to a {each_grant.subject_kind}.'
        return problem

    # ------------------------------------------------------------------------------------------------------------------
    def _check_somebody_can_administer(self, session: orm.Session, new_config: auth_config.AuthConfig) -> None:
        administrators_role: role_record.RoleRecord | None = role_record.RoleRecord.get_by_role_name(
            session, new_config.administrators_role_name
        )
        has_provider_administrators: bool = False
        if administrators_role is not None:
            counts: dict[str, int] = role_mapping_record.RoleMappingRecord.get_counts_by_role_id(
                session, [administrators_role.role_id]
            )
            has_provider_administrators = counts.get(administrators_role.role_id, 0) > 0
        if not new_config.can_have_administrator(has_provider_administrators):
            raise auth_error.AuthError(
                "invalid_request",
                "These settings would leave nobody who can administer, which would lock everyone out.",
            )

    # ------------------------------------------------------------------------------------------------------------------
    def _ensure_roles_of(self, session: orm.Session, rules: list[grant_rule.GrantRule]) -> None:
        role_names: list[str] = [rule.role_name for rule in rules]
        role_record.RoleRecord.ensure_exist(session, role_names, datetime.now(timezone.utc))

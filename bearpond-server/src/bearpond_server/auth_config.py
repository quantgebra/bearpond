from typing import Literal

from pydantic import BaseModel

from .permissions import grant
from .permissions import grant_rule
from .permissions import permission_definition_catalog


# ======================================================================================================================
class StoredAuthSettings(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    session_duration_minutes: int
    is_local_enabled: bool


# ======================================================================================================================
class AuthConfig:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        mode: Literal["none", "enforced"],
        base_url: str,
        administrators_role_name: str,
        catalog: permission_definition_catalog.PermissionDefinitionCatalog,
        session_duration_minutes: int,
        is_local_enabled: bool,
        rules: list[grant_rule.GrantRule],
        api_key_prefix: str = "key_",
        configured_base_url: str | None = None,
    ) -> None:
        self.mode: Literal["none", "enforced"] = mode
        self.base_url: str = base_url
        self.administrators_role_name: str = administrators_role_name
        self.catalog: permission_definition_catalog.PermissionDefinitionCatalog = catalog
        self.session_duration_minutes: int = session_duration_minutes
        self.is_local_enabled: bool = is_local_enabled
        self.rules: list[grant_rule.GrantRule] = rules
        self.api_key_prefix: str = api_key_prefix
        self.configured_base_url: str | None = configured_base_url

    # ------------------------------------------------------------------------------------------------------------------
    def with_settings(self, settings: StoredAuthSettings, rules: list[grant_rule.GrantRule]) -> "AuthConfig":
        result: AuthConfig = AuthConfig(
            self.mode,
            self.base_url,
            self.administrators_role_name,
            self.catalog,
            settings.session_duration_minutes,
            settings.is_local_enabled,
            rules,
            self.api_key_prefix,
            self.configured_base_url,
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def does_give_administrators_the_admin_permission(self) -> bool:
        grants: list[grant.Grant] = grant_rule.GrantRule.get_grants_for(
            self.rules, [self.administrators_role_name]
        )
        result: bool = False
        for each_grant in grants:
            if each_grant.permission == self.catalog.admin_name and each_grant.subject is None:
                result = True
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def can_have_administrator(self, has_provider_administrators: bool) -> bool:
        has_local_administrators: bool = self.is_local_enabled and self.does_give_administrators_the_admin_permission()
        result: bool = self.mode == "none" or has_local_administrators or has_provider_administrators
        return result


# ======================================================================================================================
class CurrentAuthConfig:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, config: AuthConfig) -> None:
        self.config: AuthConfig = config

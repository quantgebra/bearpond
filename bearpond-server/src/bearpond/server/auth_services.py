from barnowl.auth.apikey import api_key_authentication
from barnowl.auth.apikey import api_key_record
from barnowl.auth.core import auth_service
from barnowl.auth.core import login_session_record
from barnowl.auth.core import user_record
from barnowl.auth.local import local_authentication
from barnowl.auth.local import login_throttle
from barnowl.auth.oidc import oidc_authentication
from barnowl.auth.oidc import oidc_providers
from barnowl.auth.oidc import oidc_settings
from barnowl.rbac import role_service
from sqlalchemy import orm

from . import auth_config
from . import auth_settings_service
from .permissions import actor
from .permissions import grant
from .permissions import grant_rule


# ======================================================================================================================
class AuthServices:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        session: orm.Session,
        current_config: auth_config.CurrentAuthConfig,
        throttle: login_throttle.LoginThrottle,
        providers: oidc_providers.OidcProviders,
    ) -> None:
        self.session: orm.Session = session
        self.current_config: auth_config.CurrentAuthConfig = current_config
        self.auth: auth_service.AuthService = auth_service.AuthService(
            current_config.config.session_duration_minutes
        )
        self.local: local_authentication.LocalAuthentication = local_authentication.LocalAuthentication(
            self.auth, throttle
        )
        self.oidc: oidc_authentication.OidcAuthentication = oidc_authentication.OidcAuthentication(self.auth)
        self.roles: role_service.RoleService = role_service.RoleService(self)
        self.settings: auth_settings_service.AuthSettingsService = auth_settings_service.AuthSettingsService(
            current_config
        )
        self.providers: oidc_providers.OidcProviders = providers
        self.oidc_settings: oidc_settings.OidcSettings = oidc_settings.OidcSettings(providers)
        self.api_keys: api_key_authentication.ApiKeyAuthentication = api_key_authentication.ApiKeyAuthentication(
            current_config.config.api_key_prefix
        )

    # ------------------------------------------------------------------------------------------------------------------
    @property
    def config(self) -> auth_config.AuthConfig:
        return self.current_config.config

    # ------------------------------------------------------------------------------------------------------------------
    def make_actor_of_user(self, session: orm.Session, user: user_record.UserRecord) -> actor.Actor:
        role_names: list[str] = role_service.RoleService.get_role_names_of_user(session, user)
        result: actor.Actor = self._make_actor_with_role_names(user, role_names)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def make_actor_of_api_key(
        self,
        session: orm.Session,
        user: user_record.UserRecord,
        key: api_key_record.ApiKeyRecord,
    ) -> actor.Actor:
        role_names: list[str] = role_service.RoleService.get_role_names_of_user(session, user)
        allowed_permissions: set[str] | None = None
        if key.is_read_only:
            allowed_permissions = self._make_read_only_permission_names()
        result: actor.Actor = self._make_actor_with_role_names(user, role_names, allowed_permissions)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def make_actor_of_login(
        self,
        session: orm.Session,
        user: user_record.UserRecord,
        login_session: login_session_record.LoginSessionRecord,
    ) -> actor.Actor:
        role_names: list[str] = role_service.RoleService.get_role_names_of_login(session, user, login_session)
        result: actor.Actor = self._make_actor_with_role_names(user, role_names)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def make_development_actor(self) -> actor.Actor:
        result: actor.Actor = self._make_system_actor("development", "developer", "Development user", "none")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def make_token_actor(self) -> actor.Actor:
        result: actor.Actor = self._make_system_actor("token", "token", "Shared token", "token")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_rule_counts_by_role_name(self, session: orm.Session) -> dict[str, int]:
        result: dict[str, int] = {}
        for rule in self.config.rules:
            result[rule.role_name] = result.get(rule.role_name, 0) + 1
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def is_reserved_role_name(self, role_name: str) -> bool:
        return False

    # ------------------------------------------------------------------------------------------------------------------
    def _make_actor_with_role_names(
        self,
        user: user_record.UserRecord,
        role_names: list[str],
        allowed_permissions: set[str] | None = None,
    ) -> actor.Actor:
        grants: list[grant.Grant] = grant_rule.GrantRule.get_grants_for(self.config.rules, role_names)
        result: actor.Actor = actor.Actor(
            user_id=user.user_id,
            username=user.username,
            display_name=user.display_name,
            issuer=user.issuer,
            role_names=role_names,
            grants=grants,
            catalog=self.config.catalog,
            allowed_permissions=allowed_permissions,
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _make_read_only_permission_names(self) -> set[str]:
        # a read-only key keeps baseline visibility and repository read permissions while excluding write and admin
        result: set[str] = {"read"}
        if self.config.catalog.baseline_name is not None:
            result.add(self.config.catalog.baseline_name)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _make_system_actor(self, user_id: str, username: str, display_name: str, issuer: str) -> actor.Actor:
        admin_grant: grant.Grant = grant.Grant(permission=self.config.catalog.admin_name)
        result: actor.Actor = actor.Actor(
            user_id=user_id,
            username=username,
            display_name=display_name,
            issuer=issuer,
            role_names=[self.config.administrators_role_name],
            grants=[admin_grant],
            catalog=self.config.catalog,
        )
        return result

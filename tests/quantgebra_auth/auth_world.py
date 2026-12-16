from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import httpx
import sqlalchemy
from bearpond.server import auth_config
from bearpond.server import auth_services
from bearpond.server import auth_settings_service
from bearpond.server.permissions import actor
from bearpond.server.permissions import grant
from bearpond.server.permissions import grant_rule
from bearpond.server.permissions import permission_definition
from bearpond.server.permissions import permission_definition_catalog
from quantgebra.auth.core import auth_service
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record
from quantgebra.auth.local import local_authentication
from quantgebra.auth.local import login_throttle
from quantgebra.auth.oidc import oidc_providers
from quantgebra.rbac import role_record
from quantgebra.rbac import role_service
from quantgebra.rbac import user_role_record
from sqlalchemy import orm

WorldFactory = Callable[[login_throttle.LoginThrottle | None], "AuthWorld"]

BASE_URL: str = "http://127.0.0.1:8420"
STRONG_PASSWORD: str = "correct horse battery staple"


# ----------------------------------------------------------------------------------------------------------------------
def make_catalog() -> permission_definition_catalog.PermissionDefinitionCatalog:
    definitions: list[permission_definition.PermissionDefinition] = [
        permission_definition.PermissionDefinition(
            name="read", label="Read", description="read repositories", subject_kinds=["repository"]
        ),
        permission_definition.PermissionDefinition(
            name="write", label="Write", description="write repositories", subject_kinds=["repository"]
        ),
        permission_definition.PermissionDefinition(name="admin", label="Administer", description="everything"),
    ]
    return permission_definition_catalog.PermissionDefinitionCatalog(definitions, "admin", "read")


# ----------------------------------------------------------------------------------------------------------------------
def make_rules() -> list[grant_rule.GrantRule]:
    rules: list[grant_rule.GrantRule] = [
        grant_rule.GrantRule(role_name="readers", grants=[grant.Grant(permission="read")]),
        grant_rule.GrantRule(role_name="writers", grants=[grant.Grant(permission="write")]),
        grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="admin")]),
    ]
    return rules


# ----------------------------------------------------------------------------------------------------------------------
def make_config() -> auth_config.AuthConfig:
    return auth_config.AuthConfig("enforced", BASE_URL, "administrators", make_catalog(), 480, True, make_rules())


# ======================================================================================================================
class AuthWorld:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        engine: sqlalchemy.Engine,
        secrets_directory: Path,
        throttle: login_throttle.LoginThrottle | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.engine: sqlalchemy.Engine = engine
        self.config: auth_config.AuthConfig = make_config()
        self.current_config: auth_config.CurrentAuthConfig = auth_config.CurrentAuthConfig(make_config())
        self.throttle: login_throttle.LoginThrottle = throttle or login_throttle.LoginThrottle()
        self.providers: oidc_providers.OidcProviders = oidc_providers.OidcProviders(transport)
        self.session: orm.Session = orm.Session(engine, expire_on_commit=False)
        self.services: auth_services.AuthServices = self.bind(self.session)
        self.auth: auth_service.AuthService = self.services.auth
        self.local: local_authentication.LocalAuthentication = self.services.local
        self.roles: role_service.RoleService = self.services.roles
        self.settings: auth_settings_service.AuthSettingsService = self.services.settings
        self._other_sessions: list[orm.Session] = []

    # ------------------------------------------------------------------------------------------------------------------
    def bind(self, session: orm.Session) -> auth_services.AuthServices:
        result: auth_services.AuthServices = auth_services.AuthServices(
            session, self.current_config, self.throttle, self.providers
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def make_session(self) -> orm.Session:
        return orm.Session(self.engine, expire_on_commit=False)

    # ------------------------------------------------------------------------------------------------------------------
    def start(self) -> local_authentication.FirstAdministratorOutcome:
        role_names: list[str] = [rule.role_name for rule in self.current_config.config.rules]
        role_record.RoleRecord.ensure_exist(self.session, role_names, datetime.now(timezone.utc))
        outcome: local_authentication.FirstAdministratorOutcome = self.local.ensure_first_administrator(self.session)
        if outcome.user is not None:
            administrator_roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
                self.session, ["administrators"]
            )
            user_role_record.UserRoleRecord.set_user_roles(self.session, outcome.user, administrator_roles)
        return outcome

    # ------------------------------------------------------------------------------------------------------------------
    def make_other_request(self) -> auth_services.AuthServices:
        other_session: orm.Session = orm.Session(self.engine, expire_on_commit=False)
        self._other_sessions.append(other_session)
        return self.bind(other_session)

    # ------------------------------------------------------------------------------------------------------------------
    def close(self) -> None:
        for other_session in self._other_sessions:
            other_session.rollback()
            other_session.close()
        self.session.rollback()
        self.session.close()

    # ------------------------------------------------------------------------------------------------------------------
    def make_administrator(self) -> actor.Actor:
        outcome: local_authentication.FirstAdministratorOutcome = self.start()
        assert outcome.link is not None
        login_session: login_session_record.LoginSessionRecord = self.local.accept_invite(
            self.session, token_of(outcome.link), STRONG_PASSWORD
        )
        result: actor.Actor = self.actor_of(login_session)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def make_user(
        self, administrator: actor.Actor, username: str, role_names: list[str]
    ) -> login_session_record.LoginSessionRecord:
        creator: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
            self.session, administrator.user_id
        )
        request: local_authentication.InviteRequest = local_authentication.InviteRequest(
            username=username, display_name=username.title()
        )
        user_and_link: local_authentication.UserAndInviteLink = self.local.invite(self.session, creator, request)
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
            self.session, role_names
        )
        user_role_record.UserRoleRecord.set_user_roles(self.session, user_and_link.user, roles)
        result: login_session_record.LoginSessionRecord = self.local.accept_invite(
            self.session, token_of(user_and_link.link), STRONG_PASSWORD
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def actor_of(self, login_session: login_session_record.LoginSessionRecord) -> actor.Actor:
        user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
            self.session, login_session.user_id
        )
        result: actor.Actor = self.services.make_actor_of_login(self.session, user, login_session)
        return result


# ----------------------------------------------------------------------------------------------------------------------
def token_of(link: local_authentication.InviteLink) -> str:
    return link.path.rsplit("/", 1)[1]

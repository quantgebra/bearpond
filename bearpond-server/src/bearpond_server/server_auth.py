import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy
from barnowl_auth.local import local_authentication
from barnowl_auth.local import login_throttle
from barnowl_auth.oidc import oidc_provider_record
from barnowl_auth.oidc import oidc_providers
from barnowl_rbac import role_record
from barnowl_rbac import role_service
from barnowl_rbac import user_role_record
from sqlalchemy import orm
from sqlalchemy import exc as sqlalchemy_exc

from . import auth_config
from . import auth_services
from . import config
from .permissions import grant
from .permissions import grant_rule
from .permissions import permission_definition
from .permissions import permission_definition_catalog

logger: logging.Logger = logging.getLogger(__name__)

PERMISSION_VIEW: str = "view"
PERMISSION_READ: str = "read"
PERMISSION_WRITE: str = "write"
PERMISSION_ADMIN: str = "admin"
SUBJECT_KIND_REPOSITORY: str = "repository"
ADMINISTRATORS_ROLE: str = role_record.RoleRecord.ADMINISTRATORS
ADMINISTRATORS_GROUP: str = ADMINISTRATORS_ROLE
API_KEY_PREFIX: str = "bp_"
SESSION_COOKIE_NAME: str = "bearpond_session"


# ======================================================================================================================
class ServerAuth:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_catalog() -> permission_definition_catalog.PermissionDefinitionCatalog:
        definitions: list[permission_definition.PermissionDefinition] = [
            permission_definition.PermissionDefinition(
                name=PERMISSION_VIEW, label="View", description="see that the server is there and who you are"
            ),
            permission_definition.PermissionDefinition(
                name=PERMISSION_READ,
                label="Read",
                description="see a repository and pull from it",
                subject_kinds=[SUBJECT_KIND_REPOSITORY],
            ),
            permission_definition.PermissionDefinition(
                name=PERMISSION_WRITE,
                label="Write",
                description="commit to a repository, and revert it",
                subject_kinds=[SUBJECT_KIND_REPOSITORY],
            ),
            permission_definition.PermissionDefinition(
                name=PERMISSION_ADMIN,
                label="Administer",
                description="administer a repository (rename, delete, role rules) or, across every repository, the entire server",
                subject_kinds=[SUBJECT_KIND_REPOSITORY],
            ),
        ]
        return permission_definition_catalog.PermissionDefinitionCatalog(definitions, PERMISSION_ADMIN, PERMISSION_VIEW)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_default_rules() -> list[grant_rule.GrantRule]:
        rules: list[grant_rule.GrantRule] = [
            grant_rule.GrantRule(role_name="viewers", grants=[grant.Grant(permission=PERMISSION_READ)]),
            grant_rule.GrantRule(
                role_name="writers",
                grants=[grant.Grant(permission=PERMISSION_READ), grant.Grant(permission=PERMISSION_WRITE)],
            ),
            grant_rule.GrantRule(
                role_name=ADMINISTRATORS_ROLE, grants=[grant.Grant(permission=PERMISSION_ADMIN)]
            ),
        ]
        return rules

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, server_config: config.ServerConfig, engine: sqlalchemy.Engine) -> None:
        settings: config.AuthSettings = server_config.auth
        has_configured_origin: bool = (
            settings.is_base_url_configured or settings.base_url != config.DEFAULT_BASE_URL
        )
        configured_base_url: str | None = settings.base_url if has_configured_origin else None
        initial_config: auth_config.AuthConfig = auth_config.AuthConfig(
            "enforced" if settings.mode == "enforced" else "none",
            settings.base_url,
            ADMINISTRATORS_ROLE,
            ServerAuth.make_catalog(),
            settings.session_duration_minutes,
            True,
            ServerAuth.make_default_rules(),
            API_KEY_PREFIX,
            configured_base_url,
        )
        self.engine: sqlalchemy.Engine = engine
        self.current_config: auth_config.CurrentAuthConfig = auth_config.CurrentAuthConfig(initial_config)
        self.throttle: login_throttle.LoginThrottle = login_throttle.LoginThrottle()
        self.providers: oidc_providers.OidcProviders = oidc_providers.OidcProviders()
        self.legacy_secrets_dir: Path = settings.secrets_dir or (server_config.db_path.parent / "auth-secrets")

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
    def start(self) -> None:
        outcome: local_authentication.FirstAdministratorOutcome = local_authentication.FirstAdministratorOutcome(
            kind="not_needed"
        )
        with self.make_session() as session:
            services: auth_services.AuthServices = self.bind(session)
            services.settings.load_stored_settings(session)
            self._import_legacy_secrets(session)
            role_service.RoleService.start_up(session)

            role_names: list[str] = [self.current_config.config.administrators_role_name]
            for rule in self.current_config.config.rules:
                role_names.append(rule.role_name)
            role_record.RoleRecord.ensure_exist(session, role_names, datetime.now(timezone.utc))

            for dangling_grant in services.settings.find_dangling_grants():
                logger.warning(
                    f"the rule for the role {dangling_grant.role_name} gives {dangling_grant.grant.permission}, "
                    f"which does nothing: {dangling_grant.problem}"
                )

            try:
                if self.current_config.config.mode == "enforced":
                    if self.current_config.config.is_local_enabled:
                        outcome = services.local.ensure_first_administrator(session)
                        if outcome.user is not None:
                            administrator_roles: list[role_record.RoleRecord] = (
                                role_record.RoleRecord.get_all_by_role_names_or_refuse(
                                    session, [self.current_config.config.administrators_role_name]
                                )
                            )
                            user_role_record.UserRoleRecord.set_user_roles(
                                session, outcome.user, administrator_roles
                            )
                session.commit()
            except sqlalchemy_exc.IntegrityError:
                session.rollback()
                logger.warning("another server made the first administrator at the same time")

        if outcome.link is not None and outcome.user is not None:
            url: str = f"{self.current_config.config.base_url.rstrip('/')}{outcome.link.path}"
            logger.warning(
                f'the first administrator "{outcome.user.username}" chooses a password at {url} '
                f"(works once, until {outcome.link.expires_datetime.isoformat()})"
            )
        if not self.current_config.config.does_give_administrators_the_admin_permission():
            logger.warning(
                f'the rules do not give the role "{self.current_config.config.administrators_role_name}" the '
                f'"{self.current_config.config.catalog.admin_name}" permission'
            )

    # ------------------------------------------------------------------------------------------------------------------
    @contextmanager
    def open_services(self) -> Iterator[auth_services.AuthServices]:
        with self.make_session() as session:
            try:
                yield self.bind(session)
                session.commit()
            except BaseException:
                session.rollback()
                raise

    # ------------------------------------------------------------------------------------------------------------------
    def _import_legacy_secrets(self, session: orm.Session) -> None:
        providers: list[oidc_provider_record.OidcProviderRecord] = oidc_provider_record.OidcProviderRecord.get_all(
            session
        )
        for provider in providers:
            if not provider.has_secret():
                secret_path: Path = self.legacy_secrets_dir / provider.provider_name
                if secret_path.is_file():
                    provider.client_secret = secret_path.read_text(encoding="utf-8").strip()

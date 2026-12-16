from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import sqlalchemy
from bearpond.server import auth_config
from bearpond.server import auth_router
from bearpond.server import auth_services
from bearpond.server import token_auth_gate
from bearpond.server.permissions import actor
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record
from quantgebra.auth.local import local_authentication
from quantgebra.auth.local import login_throttle
from quantgebra.auth.oidc import oidc_providers
from quantgebra.rbac import role_record
from quantgebra.rbac import user_role_record
from sqlalchemy import orm

from . import auth_world
from . import fake_oidc_provider
from . import oidc_world


# ======================================================================================================================
class HttpWorld:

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
        mode: str = "enforced",
        login_page_path: str | None = None,
    ) -> None:
        self.fake_provider: fake_oidc_provider.FakeOidcProvider = fake_oidc_provider.FakeOidcProvider()
        self.engine: sqlalchemy.Engine = engine
        config: auth_config.AuthConfig = auth_config.AuthConfig(
            "none" if mode == "none" else "enforced",
            auth_world.BASE_URL,
            "administrators",
            auth_world.make_catalog(),
            480,
            True,
            auth_world.make_rules(),
        )
        self.current_config: auth_config.CurrentAuthConfig = auth_config.CurrentAuthConfig(config)
        self.throttle: login_throttle.LoginThrottle = login_throttle.LoginThrottle()
        self.providers: oidc_providers.OidcProviders = oidc_providers.OidcProviders(self.fake_provider.transport)
        self.gate: token_auth_gate.TokenAuthGate = token_auth_gate.TokenAuthGate(None)
        self.app: FastAPI = FastAPI()

        def get_services() -> Iterator[auth_services.AuthServices]:
            with self.make_session() as session:
                try:
                    yield self.bind(session)
                    session.commit()
                except BaseException:
                    session.rollback()
                    raise

        endpoints: auth_router.AuthRouter = auth_router.AuthRouter(
            get_services, lambda: self.gate, "/auth", login_page_path, self.make_session
        )
        self.app.include_router(endpoints.router)

        def require_read(
            request: Request, services: auth_services.AuthServices = Depends(get_services)
        ) -> token_auth_gate.RequestAuth:
            return self.gate.check_api_permission(request, services, "read", "repo_name")

        def require_write(
            request: Request, services: auth_services.AuthServices = Depends(get_services)
        ) -> token_auth_gate.RequestAuth:
            return self.gate.check_api_permission(request, services, "write", "repo_name")

        @self.app.get("/repos/{repo_name}")
        def read_repository(
            repo_name: str, found: token_auth_gate.RequestAuth = Depends(require_read)
        ) -> dict[str, str]:
            return {"repo": repo_name, "user": found.actor.username}

        @self.app.post("/repos/{repo_name}")
        def write_repository(
            repo_name: str, found: token_auth_gate.RequestAuth = Depends(require_write)
        ) -> dict[str, str]:
            return {"repo": repo_name, "user": found.actor.username}

        self.client: TestClient = TestClient(self.app, base_url=auth_world.BASE_URL, follow_redirects=False)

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
        outcome: local_authentication.FirstAdministratorOutcome = local_authentication.FirstAdministratorOutcome(
            kind="not_needed"
        )
        with self.make_session() as session:
            services: auth_services.AuthServices = self.bind(session)
            role_names: list[str] = [rule.role_name for rule in self.current_config.config.rules]
            role_record.RoleRecord.ensure_exist(session, role_names, datetime.now(timezone.utc))
            if self.current_config.config.mode == "enforced":
                if self.current_config.config.is_local_enabled:
                    outcome = services.local.ensure_first_administrator(session)
                    if outcome.user is not None:
                        administrator_roles: list[role_record.RoleRecord] = (
                            role_record.RoleRecord.get_all_by_role_names_or_refuse(session, ["administrators"])
                        )
                        user_role_record.UserRoleRecord.set_user_roles(session, outcome.user, administrator_roles)
            session.commit()
        return outcome

    # ------------------------------------------------------------------------------------------------------------------
    def make_other_client(self) -> TestClient:
        return TestClient(self.app, base_url=auth_world.BASE_URL, follow_redirects=False)

    # ------------------------------------------------------------------------------------------------------------------
    def log_first_administrator_in(self, client: TestClient) -> str:
        outcome: local_authentication.FirstAdministratorOutcome = self.start()
        assert outcome.link is not None
        response: httpx.Response = client.post(
            f"/auth/invite/{auth_world.token_of(outcome.link)}", json={"password": auth_world.STRONG_PASSWORD}
        )
        assert response.status_code == 200, response.text
        return str(response.json()["csrf_token"])

    # ------------------------------------------------------------------------------------------------------------------
    @contextmanager
    def open_services(self) -> Iterator[auth_services.AuthServices]:
        with self.make_session() as session:
            yield self.bind(session)
            session.commit()

    # ------------------------------------------------------------------------------------------------------------------
    def get_actor(self, services: auth_services.AuthServices, client: TestClient) -> actor.Actor:
        token: str | None = client.cookies.get(self.gate.cookie_name)
        assert token is not None
        login_session: login_session_record.LoginSessionRecord | None = services.auth.get_login_session_for_token(
            services.session, token
        )
        assert login_session is not None
        user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
            services.session, login_session.user_id
        )
        result: actor.Actor = services.make_actor_of_login(services.session, user, login_session)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def add_provider(self, client: TestClient) -> None:
        with self.make_session() as session:
            services: auth_services.AuthServices = self.bind(session)
            services.oidc_settings.add_provider(
                session, oidc_world.make_provider_settings(), fake_oidc_provider.CLIENT_SECRET
            )
            session.commit()

    # ------------------------------------------------------------------------------------------------------------------
    def finish_login_at_provider(self, client: TestClient, claims: dict[str, object], next_path: str = "/") -> str:
        started: httpx.Response = client.get(f"/auth/oidc/idp/login?next={next_path}")
        assert started.status_code == 303
        callback_url: str = self.fake_provider.approve(started.headers["location"], claims)
        query: str = urlparse(callback_url).query
        finished: httpx.Response = client.get(f"/auth/oidc/idp/callback?{query}")
        assert finished.status_code == 303, finished.text
        assert parse_qs(query)["state"]
        return str(finished.headers["location"])

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy
from barnowl.auth.core import auth_error
from barnowl.auth.core import auth_schema
from barnowl.auth.core import login_session_record
from barnowl.rbac import rbac_schema
from barnowl.rbac import role_record
from barnowl.rbac import user_role_record
from sqlalchemy import orm

from bearpond.server import auth_config
from bearpond.server import auth_services
from bearpond.server import auth_settings_record
from bearpond.server import auth_settings_service
from bearpond.server import auth_tool
from bearpond.server import config
from bearpond.server import server_auth
from bearpond.server.permissions import grant
from bearpond.server.permissions import grant_rule
from bearpond.server.permissions import grant_rule_record

BASE_URL: str = "http://127.0.0.1:8420"
STRONG_PASSWORD: str = "correct horse battery staple"


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def auth_engine() -> Iterator[sqlalchemy.Engine]:
    rbac_schema.get_metadata()
    engine: sqlalchemy.Engine = auth_schema.make_sqlite_engine()
    auth_schema.upgrade(engine)
    yield engine
    engine.dispose()


# ----------------------------------------------------------------------------------------------------------------------
def make_system(engine: sqlalchemy.Engine, tmp_path: Path) -> server_auth.ServerAuth:
    settings: config.AuthSettings = config.AuthSettings(mode="enforced", base_url=BASE_URL)
    server_config: config.ServerConfig = config.ServerConfig(
        db_path=tmp_path / "bearpond.sqlite", object_store_root=tmp_path / "objects", auth=settings
    )
    return server_auth.ServerAuth(server_config, engine)


# ----------------------------------------------------------------------------------------------------------------------
def test_01_the_command_makes_the_first_administrator_and_says_the_link(
    auth_engine: sqlalchemy.Engine, tmp_path: Path
) -> None:
    system: server_auth.ServerAuth = make_system(auth_engine, tmp_path)
    system.start()
    lines: list[str] = []
    tool: auth_tool.AuthTool = auth_tool.AuthTool(system, auth_engine, lines.append)

    exit_code: int = tool.run(["first-administrator"])

    assert exit_code == 0
    assert any(f"{BASE_URL}/invite/" in line for line in lines)


# ----------------------------------------------------------------------------------------------------------------------
def test_02_the_command_makes_an_account_without_roles_and_a_reset_link_for_it(
    auth_engine: sqlalchemy.Engine, tmp_path: Path
) -> None:
    system: server_auth.ServerAuth = make_system(auth_engine, tmp_path)
    system.start()
    lines: list[str] = []
    tool: auth_tool.AuthTool = auth_tool.AuthTool(system, auth_engine, lines.append)

    created: int = tool.run(["create-invite", "alice", "--display-name", "Alice"])
    reset: int = tool.run(["reset-link", "alice"])

    with orm.Session(auth_engine) as session:
        services: auth_services.AuthServices = system.bind(session)
        alice_id: str | None = services.local.find_user_id(session, "alice")
        assert alice_id is not None
        alice_role_names: list[str] = user_role_record.UserRoleRecord.get_role_names_by_user_id(session, alice_id)
    assert created == 0
    assert reset == 0
    assert alice_role_names == []


# ----------------------------------------------------------------------------------------------------------------------
def test_03_the_command_says_what_went_wrong_and_exits_with_one(
    auth_engine: sqlalchemy.Engine, tmp_path: Path
) -> None:
    system: server_auth.ServerAuth = make_system(auth_engine, tmp_path)
    lines: list[str] = []
    tool: auth_tool.AuthTool = auth_tool.AuthTool(system, auth_engine, lines.append)

    exit_code: int = tool.run(["reset-link", "nobody"])

    assert exit_code == 1
    assert lines == ['error: There is no account named "nobody".']


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_second_start_of_the_command_after_the_password_was_chosen_has_nothing_to_do(
    auth_engine: sqlalchemy.Engine, tmp_path: Path
) -> None:
    system: server_auth.ServerAuth = make_system(auth_engine, tmp_path)
    system.start()
    lines: list[str] = []
    tool: auth_tool.AuthTool = auth_tool.AuthTool(system, auth_engine, lines.append)
    assert tool.run(["first-administrator"]) == 0
    link_line: str = next(line.strip() for line in lines if f"{BASE_URL}/invite/" in line)
    token: str = link_line.rsplit("/", 1)[1]
    with system.open_services() as services:
        login_session: login_session_record.LoginSessionRecord = services.local.accept_invite(
            session=services.session, token=token, password=STRONG_PASSWORD
        )
        assert login_session is not None
    lines.clear()

    exit_code: int = tool.run(["first-administrator"])

    assert exit_code == 0
    assert lines == ["There is nothing to do: the service has its accounts."]


# ----------------------------------------------------------------------------------------------------------------------
def test_05_starting_the_system_makes_the_roles_that_the_rules_name(
    auth_engine: sqlalchemy.Engine, tmp_path: Path
) -> None:
    system: server_auth.ServerAuth = make_system(auth_engine, tmp_path)

    system.start()

    with orm.Session(auth_engine) as session:
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all(session)
        role_names: list[str] = [role.role_name for role in roles]
    assert role_names == ["administrators", "viewers", "writers"]


# ----------------------------------------------------------------------------------------------------------------------
def test_06_starting_the_system_warns_on_dangling_permissions_and_guards_lockout(
    auth_engine: sqlalchemy.Engine, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    system: server_auth.ServerAuth = make_system(auth_engine, tmp_path)
    system.current_config.config.rules.append(
        grant_rule.GrantRule(role_name="pilots", grants=[grant.Grant(permission="fly")])
    )

    with caplog.at_level(logging.WARNING, logger="bearpond.server.server_auth"):
        system.start()

    assert 'the rule for the role pilots gives fly, which does nothing: There is no permission "fly".' in caplog.text

    with system.open_services() as services:
        with pytest.raises(auth_error.AuthError) as lockout_err:
            services.settings.replace_rules(
                services.session,
                [grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="read")])],
            )
        assert "lock everyone out" in lockout_err.value.message
        auth_settings_record.AuthSettingsRecord.save_stored_settings(
            services.session, auth_config.StoredAuthSettings(session_duration_minutes=45, is_local_enabled=True)
        )
        grant_rule_record.GrantRuleRecord.replace_all(services.session, ServerAuthRules.default())
        services.settings.load_stored_settings(services.session)
        assert services.config.session_duration_minutes == 45


# ======================================================================================================================
class ServerAuthRules:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def default() -> list[grant_rule.GrantRule]:
        return server_auth.ServerAuth.make_default_rules()

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

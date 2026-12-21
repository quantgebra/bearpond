from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import orm
from barnowl.auth.apikey import api_key_authentication
from barnowl.auth.core import login_session_record
from barnowl.auth.core import user_record
from barnowl.auth.local import local_authentication
from barnowl.rbac import role_record
from barnowl.rbac import role_service
from barnowl.rbac import user_role_record

import conftest
from bearpond.protocol import types
from bearpond.server import auth_services
from bearpond.server import config
from bearpond.server import server as server_module
from bearpond.server import server_auth
from bearpond.server.permissions import grant
from bearpond.server.permissions import grant_rule

STATIC_TOKEN = "s3cret"
STRONG_PASSWORD = "correct horse battery staple"
HIVE_PATH = "year=2024/month=01/part.parquet"
CONTENT = b"fake parquet bytes"


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def enforced_server(repo_root: Path) -> Iterator[server_module.Server]:
    # a server that makes people log in, with two repositories, and the shared token as well; the first administrator
    # is made at startup, as it is for a server that is run for real
    srv: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=repo_root / "bearpond.sqlite",
            object_store_root=repo_root / "objects",
            auth=config.AuthSettings(
                mode="enforced",
                secrets_dir=repo_root / "auth-secrets",
            ),
            static_token=STATIC_TOKEN,
        )
    )
    with orm.Session(srv.engine, expire_on_commit=False) as session:
        srv.create_repository(session, "alpha")
        srv.create_repository(session, "beta")
        session.commit()
    try:
        yield srv
    finally:
        srv.close()


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def enforced_url(enforced_server: server_module.Server) -> Iterator[str]:
    with conftest.running_server(enforced_server) as url:
        yield url


# ----------------------------------------------------------------------------------------------------------------------
def make_administrator_login(srv: server_module.Server) -> login_session_record.LoginSessionRecord:
    login_session: login_session_record.LoginSessionRecord
    with srv.auth.open_services() as services:
        outcome: local_authentication.FirstAdministratorOutcome = services.local.ensure_first_administrator(
            services.session
        )
        if outcome.link is not None:
            login_session = services.local.accept_invite(
                services.session, outcome.link.path.rsplit("/", 1)[1], STRONG_PASSWORD
            )
        else:
            login_session = services.local.login(services.session, "admin", STRONG_PASSWORD, "10.0.0.1")
    return login_session


# ----------------------------------------------------------------------------------------------------------------------
def make_login(
    srv: server_module.Server, username: str, role_names: list[str]
) -> login_session_record.LoginSessionRecord:
    administrator_login: login_session_record.LoginSessionRecord = make_administrator_login(srv)
    login_session: login_session_record.LoginSessionRecord
    with srv.auth.open_services() as services:
        administrator: user_record.UserRecord | None = administrator_login.get_user(services.session)
        assert administrator is not None
        request: local_authentication.InviteRequest = local_authentication.InviteRequest(
            username=username, display_name=username.title()
        )
        user_and_link: local_authentication.UserAndInviteLink = services.local.invite(
            services.session, administrator, request
        )
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
            services.session, role_names
        )
        user_role_record.UserRoleRecord.set_user_roles(services.session, user_and_link.user, roles)
        login_session = services.local.accept_invite(
            services.session, user_and_link.link.path.rsplit("/", 1)[1], STRONG_PASSWORD
        )
    return login_session


# ----------------------------------------------------------------------------------------------------------------------
def make_client(
    srv: server_module.Server, url: str, login_session: login_session_record.LoginSessionRecord
) -> httpx.Client:
    with srv.auth.open_services() as services:
        user: user_record.UserRecord | None = login_session.get_user(services.session)
        assert user is not None
        new_key: api_key_authentication.NewApiKey = services.api_keys.create(
            services.session,
            user,
            user,
            api_key_authentication.ApiKeyRequest(key_name="test-client", expires_in_days=None),
        )
    return httpx.Client(
        base_url=url, headers={"authorization": f"Bearer {new_key.token}"}, timeout=30.0
    )


# ----------------------------------------------------------------------------------------------------------------------
def test_01_a_server_that_enforces_logins_refuses_anonymous_requests_except_the_version(enforced_url: str) -> None:
    with httpx.Client(base_url=enforced_url, timeout=30.0) as anonymous:
        listing: httpx.Response = anonymous.get("/repos")
        manifest: httpx.Response = anonymous.get("/repos/alpha/manifest")
        version: httpx.Response = anonymous.get("/version")

    assert listing.status_code == 401
    assert manifest.status_code == 401
    assert version.status_code == 200


# ----------------------------------------------------------------------------------------------------------------------
def test_02_the_first_administrator_logs_in_with_the_link_and_sees_every_repository(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    login: login_session_record.LoginSessionRecord = make_administrator_login(enforced_server)

    with make_client(enforced_server, enforced_url, login) as browser:
        listing: httpx.Response = browser.get("/repos")

    assert [info["name"] for info in listing.json()] == ["alpha", "beta"]


# ----------------------------------------------------------------------------------------------------------------------
def test_03_only_an_administrator_makes_a_repository(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    administrator_login: login_session_record.LoginSessionRecord = make_administrator_login(enforced_server)
    writer_login: login_session_record.LoginSessionRecord = make_login(enforced_server, "wendy", ["writers"])

    with make_client(enforced_server, enforced_url, administrator_login) as administrator_browser:
        made: httpx.Response = administrator_browser.post("/repos", json={"name": "gamma"})
    with make_client(enforced_server, enforced_url, writer_login) as writer_browser:
        refused: httpx.Response = writer_browser.post("/repos", json={"name": "delta"})

    assert made.status_code == 201
    assert refused.status_code == 403


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_login_cookie_is_not_an_api_credential(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    administrator_login: login_session_record.LoginSessionRecord = make_administrator_login(enforced_server)

    with httpx.Client(
        base_url=enforced_url, cookies={server_auth.SESSION_COOKIE_NAME: administrator_login.token}, timeout=30.0
    ) as browser:
        refused: httpx.Response = browser.post("/repos", json={"name": "gamma"})
        reading: httpx.Response = browser.get("/repos")

    assert refused.status_code == 401
    assert reading.status_code == 401


# ----------------------------------------------------------------------------------------------------------------------
def test_05_a_reader_reads_but_does_not_write_and_a_writer_does_both(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    reader_login: login_session_record.LoginSessionRecord = make_login(enforced_server, "rita", ["viewers"])
    writer_login: login_session_record.LoginSessionRecord = make_login(enforced_server, "wendy", ["writers"])
    begin: dict = {"added": [conftest.file_meta(HIVE_PATH, CONTENT).model_dump()], "removed": []}

    with make_client(enforced_server, enforced_url, reader_login) as reader:
        reader_reads: httpx.Response = reader.get("/repos/alpha/commits")
        reader_writes: httpx.Response = reader.post("/repos/alpha/transactions", json=begin)
    with make_client(enforced_server, enforced_url, writer_login) as writer:
        writer_writes: httpx.Response = writer.post("/repos/alpha/transactions", json=begin)

    assert reader_reads.status_code == 200
    assert reader_writes.status_code == 403
    assert writer_writes.status_code == 200


# ----------------------------------------------------------------------------------------------------------------------
def test_06_a_permission_can_be_limited_to_one_repository_and_the_listing_follows_it(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    with enforced_server.auth.open_services() as services:
        services.roles.create_role(
            services.session, role_service.RoleInput(role_name="alpha-team", description="")
        )
        services.settings.replace_rules(
            services.session,
            [
                *server_auth.ServerAuth.make_default_rules(),
                grant_rule.GrantRule(
                    role_name="alpha-team",
                    grants=[grant.Grant(permission="read", subject="alpha", subject_kind="repository")],
                ),
            ],
        )
    login: login_session_record.LoginSessionRecord = make_login(enforced_server, "alice", ["alpha-team"])

    with make_client(enforced_server, enforced_url, login) as browser:
        listing: httpx.Response = browser.get("/repos")
        alpha: httpx.Response = browser.get("/repos/alpha/commits")
        beta: httpx.Response = browser.get("/repos/beta/commits")

    assert [info["name"] for info in listing.json()] == ["alpha"]
    assert alpha.status_code == 200
    assert beta.status_code == 403


# ----------------------------------------------------------------------------------------------------------------------
def test_07_the_shared_token_still_works_as_an_administrator_and_a_wrong_one_does_not(enforced_url: str) -> None:
    with httpx.Client(base_url=enforced_url, headers={"authorization": f"Bearer {STATIC_TOKEN}"}) as scripts:
        listing: httpx.Response = scripts.get("/repos")
        made: httpx.Response = scripts.post("/repos", json={"name": "gamma"})
    with httpx.Client(base_url=enforced_url, headers={"authorization": "Bearer wrong"}) as impostor:
        refused: httpx.Response = impostor.get("/repos")

    assert listing.status_code == 200
    assert made.status_code == 201
    assert refused.status_code == 401


# ----------------------------------------------------------------------------------------------------------------------
def test_08_a_person_who_is_logged_in_is_the_author_of_what_they_commit(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    login: login_session_record.LoginSessionRecord = make_login(enforced_server, "wendy", ["writers"])
    begin: dict = {
        "added": [conftest.file_meta(HIVE_PATH, CONTENT).model_dump()],
        "removed": [],
        "user": "somebody-else",
    }

    with make_client(enforced_server, enforced_url, login) as browser:
        txn_uuid: str = browser.post("/repos/alpha/transactions", json=begin).json()["txn_uuid"]
        browser.put(f"/repos/alpha/transactions/{txn_uuid}/files/{HIVE_PATH}", content=CONTENT)
        committed: httpx.Response = browser.post(f"/repos/alpha/transactions/{txn_uuid}/commit")
        history_response: httpx.Response = browser.get("/repos/alpha/commits")
        history: types.CommitHistoryPage = types.CommitHistoryPage.model_validate(history_response.json())

    assert committed.status_code == 200
    assert [record.user for record in history.records] == ["wendy"]


# ----------------------------------------------------------------------------------------------------------------------
def test_09_the_login_endpoints_are_part_of_the_server(
    enforced_server: server_module.Server, enforced_url: str
) -> None:
    make_administrator_login(enforced_server)

    with httpx.Client(base_url=enforced_url, timeout=30.0) as browser:
        options: dict = browser.get("/auth/options").json()
        wrong: httpx.Response = browser.post("/auth/login", json={"username": "admin", "password": "not the password"})
        right: httpx.Response = browser.post("/auth/login", json={"username": "admin", "password": STRONG_PASSWORD})
        me: dict = browser.get("/auth/me").json()

    assert options["mode"] == "enforced"
    assert wrong.status_code == 401
    assert right.status_code == 200
    assert me["username"] == "admin"

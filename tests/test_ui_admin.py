import base64
import hashlib
import html
import re
import secrets
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import KeySet, OctKey, RSAKey
from sqlalchemy import orm
from barnowl_auth.apikey import api_key_authentication
from barnowl_auth.core import user_record
from barnowl_auth.local import local_authentication
from barnowl_auth.oidc import oidc_provider_record
from barnowl_auth.oidc import oidc_providers

import conftest
from bearpond_server import config
from bearpond_server import repository
from bearpond_server import server as server_module

STRONG_PASSWORD: str = "correct horse battery staple"
HIVE_PATH: str = "year=2024/month=01/part.parquet"
CONTENT: bytes = b"fake parquet bytes"


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def enforced_server(repo_root: Path) -> Iterator[server_module.Server]:
    # a server that makes people log in, with two repositories, one of which has a file in it
    srv: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=repo_root / "bearpond.sqlite",
            object_store_root=repo_root / "objects",
            auth=config.AuthSettings(mode="enforced", secrets_dir=repo_root / "auth-secrets"),
        )
    )
    with orm.Session(srv.engine, expire_on_commit=False) as session:
        alpha_repo: repository.Repository = srv.create_repository(session, "alpha")
        srv.create_repository(session, "beta")
        session.commit()
        conftest.commit_files(alpha_repo, {HIVE_PATH: CONTENT})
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
@pytest.fixture
def admin(enforced_server: server_module.Server, enforced_url: str) -> Iterator[httpx.Client]:
    # the first administrator, who has chosen a password with the link that the server made and is logged in
    with enforced_server.auth.open_services() as services:
        outcome: local_authentication.FirstAdministratorOutcome = services.local.ensure_first_administrator(
            services.session
        )
    assert outcome.link is not None
    with httpx.Client(base_url=enforced_url, timeout=30.0) as browser:
        accept_invite(browser, outcome.link.path)
        yield browser


# ----------------------------------------------------------------------------------------------------------------------
def accept_invite(browser: httpx.Client, link_url: str) -> httpx.Response:
    # the person that a link was given to chooses a password with it, and is logged in
    invite_path: str = "/invite/" + link_url.rsplit("/", 1)[1]
    response: httpx.Response = browser.post(
        invite_path, data={"password": STRONG_PASSWORD, "password_again": STRONG_PASSWORD}
    )
    assert response.status_code == 303
    return response


# ----------------------------------------------------------------------------------------------------------------------
def find_csrf_token(html: str) -> str:
    match: re.Match[str] | None = re.search(r'name="_csrf" value="([^"]*)"', html)
    assert match is not None
    return match.group(1)


# ----------------------------------------------------------------------------------------------------------------------
def find_link_url(html: str) -> str:
    # the link that the page shows once, after an invitation or a reset
    match: re.Match[str] | None = re.search(r'class="copy-field" value="([^"]*)"', html)
    assert match is not None
    return match.group(1)


# ----------------------------------------------------------------------------------------------------------------------
def find_user_id(html: str, username: str) -> str:
    # the id in the address of a user's dedicated role-editing link
    rows: list[str] = html.split("<tr>")
    user_id: str = ""
    for row in rows:
        if f"<code>{username}</code>" in row:
            match: re.Match[str] | None = re.search(r'href="/admin/users/([^/"]+)/roles"', row)
            assert match is not None
            user_id = match.group(1)
    assert user_id
    return user_id


# ----------------------------------------------------------------------------------------------------------------------
def post_form(
    browser: httpx.Client, page_path: str, action_path: str, data: dict[str, str | list[str]]
) -> httpx.Response:
    # submits a form of a page the way a browser does: with the secret that the page carries
    page: httpx.Response = browser.get(page_path)
    form_data: dict[str, str | list[str]] = {"_csrf": find_csrf_token(page.text)}
    form_data.update(data)
    return browser.post(action_path, data=form_data)


# ----------------------------------------------------------------------------------------------------------------------
def invite(browser: httpx.Client, username: str, group_names: list[str]) -> str:
    # an administrator invites someone on the dedicated invite page; the one-time link url shown on /admin/users is returned
    response: httpx.Response = post_form(
        browser, "/admin/users/invite", "/admin/users/invite", {"username": username, "groups": group_names}
    )
    assert response.status_code == 200
    return find_link_url(response.text)


# ----------------------------------------------------------------------------------------------------------------------
def test_01_only_administrators_see_the_admin_pages(admin: httpx.Client, enforced_url: str) -> None:
    link_url: str = invite(admin, "viv", ["viewers"])

    with httpx.Client(base_url=enforced_url, timeout=30.0) as viewer:
        accept_invite(viewer, link_url)
        viewer_listing: httpx.Response = viewer.get("/repositories")
        viewer_llm_tools: httpx.Response = viewer.get("/llm-tools")
        viewer_auth: httpx.Response = viewer.get("/admin/auth")
        viewer_roles: httpx.Response = viewer.get("/admin/roles")
        viewer_users: httpx.Response = viewer.get("/admin/users")
    admin_listing: httpx.Response = admin.get("/repositories")
    legacy_access: httpx.Response = admin.get("/admin/access")
    legacy_groups: httpx.Response = admin.get("/admin/groups")

    # both viewers and administrators see Data and Integrate, with the user's footer name linking to /account
    assert 'href="/llm-tools"' in viewer_listing.text
    assert 'href="/account/keys"' in viewer_listing.text
    assert 'href="/account"' in viewer_listing.text
    assert viewer_llm_tools.status_code == 200

    # only administrators see Admin -> Authentication, Roles, Users (in that order, below Integrate)
    assert admin_listing.text.index('href="/llm-tools"') < admin_listing.text.index('href="/account/keys"')
    assert admin_listing.text.index('href="/account/keys"') < admin_listing.text.index('href="/admin/auth"')
    assert admin_listing.text.index('href="/admin/auth"') < admin_listing.text.index('href="/admin/roles"')
    assert admin_listing.text.index('href="/admin/roles"') < admin_listing.text.index('href="/admin/users"')
    assert 'href="/admin/auth"' not in viewer_listing.text
    assert 'href="/admin/roles"' not in viewer_listing.text
    assert 'href="/admin/users"' not in viewer_listing.text
    assert viewer_auth.status_code == 403
    assert viewer_roles.status_code == 403
    assert viewer_users.status_code == 403
    assert legacy_access.status_code == 303
    assert legacy_access.headers["location"] == "/admin/auth"
    assert legacy_groups.status_code == 303
    assert legacy_groups.headers["location"] == "/admin/roles"


# ----------------------------------------------------------------------------------------------------------------------
def test_02_an_invitation_link_is_shown_once_and_makes_an_account_in_the_groups_chosen(
    admin: httpx.Client, enforced_url: str
) -> None:
    link_url: str = invite(admin, "wendy", ["writers"])
    users_before: httpx.Response = admin.get("/admin/users")

    with httpx.Client(base_url=enforced_url, timeout=30.0) as writer:
        accept_invite(writer, link_url)
        account: httpx.Response = writer.get("/account")
    users_after: httpx.Response = admin.get("/admin/users")

    assert link_url.startswith("http://127.0.0.1:8000/invite/")
    assert link_url not in users_before.text
    assert "invited" in users_before.text
    assert "writers" in account.text
    assert users_after.text.count("<i class=\"dot dot-green\"></i>active") == 2


# ----------------------------------------------------------------------------------------------------------------------
def test_03_an_administrator_changes_the_groups_of_a_user(admin: httpx.Client, enforced_url: str) -> None:
    link_url: str = invite(admin, "viv", [])
    with httpx.Client(base_url=enforced_url, timeout=30.0) as person:
        accept_invite(person, link_url)
        before: httpx.Response = person.get("/repositories")

        users_inventory: httpx.Response = admin.get("/admin/users")
        user_id: str = find_user_id(users_inventory.text, "viv")
        edit_roles_page: httpx.Response = admin.get(f"/admin/users/{user_id}/roles")
        changed: httpx.Response = post_form(
            admin, f"/admin/users/{user_id}/roles", f"/admin/users/{user_id}/roles", {"groups": ["viewers"]}
        )
        unknown: httpx.Response = post_form(
            admin, f"/admin/users/{user_id}/roles", f"/admin/users/{user_id}/roles", {"groups": ["nonexistent"]}
        )
        after: httpx.Response = person.get("/repositories")

    assert 'href="/admin/users/invite"' in users_inventory.text
    assert 'action="/admin/users/invite"' not in users_inventory.text
    assert edit_roles_page.status_code == 200
    assert "Edit roles:" in edit_roles_page.text
    assert before.status_code == 403
    assert changed.status_code == 303
    assert unknown.status_code == 400
    assert "There is no role named" in unknown.text
    assert after.status_code == 200
    assert ">alpha</a>" in after.text


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_user_who_is_turned_off_is_logged_out_and_cannot_log_in(admin: httpx.Client, enforced_url: str) -> None:
    link_url: str = invite(admin, "viv", ["viewers"])
    with httpx.Client(base_url=enforced_url, timeout=30.0) as person:
        accept_invite(person, link_url)
        user_id: str = find_user_id(admin.get("/admin/users").text, "viv")
        post_form(admin, "/admin/users", f"/admin/users/{user_id}/disable", {})
        while_off: httpx.Response = person.get("/repositories")
        login_while_off: httpx.Response = person.post("/login", data={"username": "viv", "password": STRONG_PASSWORD})
        post_form(admin, "/admin/users", f"/admin/users/{user_id}/enable", {})
        login_after: httpx.Response = person.post("/login", data={"username": "viv", "password": STRONG_PASSWORD})

    assert while_off.status_code == 303
    assert login_while_off.status_code == 401
    assert login_after.status_code == 303


# ----------------------------------------------------------------------------------------------------------------------
def test_05_an_administrator_cannot_turn_their_own_account_off(admin: httpx.Client) -> None:
    users: httpx.Response = admin.get("/admin/users")
    admin_id: str = find_user_id(users.text, "admin")

    refused: httpx.Response = post_form(admin, "/admin/users", f"/admin/users/{admin_id}/disable", {})

    assert f'action="/admin/users/{admin_id}/disable"' not in users.text
    assert refused.status_code == 400
    assert "You cannot disable your own account." in refused.text


# ----------------------------------------------------------------------------------------------------------------------
def test_06_a_new_password_link_lets_the_person_choose_another_password(admin: httpx.Client, enforced_url: str) -> None:
    link_url: str = invite(admin, "viv", ["viewers"])
    with httpx.Client(base_url=enforced_url, timeout=30.0) as person:
        accept_invite(person, link_url)

    user_id: str = find_user_id(admin.get("/admin/users").text, "viv")
    reset: httpx.Response = post_form(admin, "/admin/users", f"/admin/users/{user_id}/reset", {})
    reset_url: str = find_link_url(reset.text)
    with httpx.Client(base_url=enforced_url, timeout=30.0) as person_again:
        reset_page: httpx.Response = person_again.get("/invite/" + reset_url.rsplit("/", 1)[1])

    assert "Choose a new password" in reset_page.text


# ----------------------------------------------------------------------------------------------------------------------
def test_07_groups_are_added_described_and_removed_when_nothing_depends_on_them(admin: httpx.Client) -> None:
    roles_inventory: httpx.Response = admin.get("/admin/roles")
    new_role_page: httpx.Response = admin.get("/admin/roles/new")
    added: httpx.Response = post_form(
        admin, "/admin/roles/new", "/admin/roles", {"group_name": "research", "description": "the quants"}
    )
    duplicate: httpx.Response = post_form(admin, "/admin/roles/new", "/admin/roles", {"group_name": "research"})
    edit_role_page: httpx.Response = admin.get("/admin/roles/research/edit")
    described: httpx.Response = post_form(
        admin, "/admin/roles/research/edit", "/admin/roles/research/describe", {"description": "the quant researchers"}
    )
    listed: httpx.Response = admin.get("/admin/roles")
    edit_after: httpx.Response = admin.get("/admin/roles/research/edit")
    removed: httpx.Response = post_form(admin, "/admin/roles", "/admin/roles/research/delete", {})
    administrators: httpx.Response = post_form(admin, "/admin/roles", "/admin/roles/administrators/delete", {})

    assert 'href="/admin/roles/new"' in roles_inventory.text
    assert 'name="group_name"' not in roles_inventory.text
    assert new_role_page.status_code == 200
    assert added.status_code == 303
    assert duplicate.status_code == 409
    assert 'value="research"' in duplicate.text
    assert edit_role_page.status_code == 200
    assert 'value="the quants"' in edit_role_page.text
    assert described.status_code == 303
    assert "<td>the quant researchers</td>" in listed.text
    assert 'value="the quant researchers"' in edit_after.text
    assert removed.status_code == 303
    assert "the quant researchers" not in admin.get("/admin/roles").text
    assert administrators.status_code == 409


# ----------------------------------------------------------------------------------------------------------------------
def test_08_a_rule_gives_a_group_one_repository(admin: httpx.Client, enforced_url: str) -> None:
    post_form(admin, "/admin/roles/new", "/admin/roles", {"group_name": "research"})
    prefilled_rule_page: httpx.Response = admin.get("/admin/roles/rules/new?repo=alpha")
    added: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new",
        "/admin/roles/rules",
        {"group_name": "research", "permission_name": "read", "repo_name": "alpha"},
    )
    again: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new",
        "/admin/roles/rules",
        {"group_name": "research", "permission_name": "read", "repo_name": "alpha"},
    )
    link_url: str = invite(admin, "rita", ["research"])

    with httpx.Client(base_url=enforced_url, timeout=30.0) as researcher:
        accept_invite(researcher, link_url)
        listing: httpx.Response = researcher.get("/repositories")
        alpha_page: httpx.Response = researcher.get("/repositories/alpha")
        beta_page: httpx.Response = researcher.get("/repositories/beta")

    assert '<option value="alpha" selected>alpha</option>' in prefilled_rule_page.text
    assert added.status_code == 303
    assert again.status_code == 400
    assert "Add permission rule" in again.text
    assert ">alpha</a>" in listing.text
    assert ">beta</a>" not in listing.text
    assert alpha_page.status_code == 200
    assert beta_page.status_code == 403


# ----------------------------------------------------------------------------------------------------------------------
def test_09_a_rule_is_removed_unless_that_would_lock_everyone_out(admin: httpx.Client) -> None:
    roles_page: httpx.Response = admin.get("/admin/roles")
    rows: list[str] = []
    for chunk in roles_page.text.split("<tr>"):
        rows.append(chunk.split("</tr>")[0])
    administrators_indexes: re.Match[str] | None = None
    viewers_indexes: re.Match[str] | None = None
    index_pattern: str = r'name="rule_index" value="(\d+)">\s*<input type="hidden" name="grant_index" value="(\d+)"'
    for row in rows:
        if "administrators" in row and "rule_index" in row:
            administrators_indexes = re.search(index_pattern, row)
        if "</span>viewers</span>" in row and "rule_index" in row:
            viewers_indexes = re.search(index_pattern, row)
    assert administrators_indexes is not None
    assert viewers_indexes is not None

    locked_out: httpx.Response = post_form(
        admin,
        "/admin/roles",
        "/admin/roles/rules/delete",
        {"rule_index": administrators_indexes.group(1), "grant_index": administrators_indexes.group(2)},
    )
    removed: httpx.Response = post_form(
        admin,
        "/admin/roles",
        "/admin/roles/rules/delete",
        {"rule_index": viewers_indexes.group(1), "grant_index": viewers_indexes.group(2)},
    )

    assert locked_out.status_code == 400
    assert "nobody who can administer" in locked_out.text
    assert removed.status_code == 303
    assert 'action="/admin/roles/rules/delete"' in admin.get("/admin/roles").text
    remaining_rules_section: str = admin.get("/admin/roles").text.split('id="permission-rules"', 1)[1]
    assert "</span>viewers</span>" not in remaining_rules_section


# ----------------------------------------------------------------------------------------------------------------------
def test_10_the_login_settings_are_changed_unless_that_would_lock_everyone_out(admin: httpx.Client) -> None:
    longer: httpx.Response = post_form(
        admin,
        "/admin/auth",
        "/admin/auth/settings",
        {"session_duration_minutes": "60", "is_local_enabled": "on"},
    )
    no_local_logins: httpx.Response = post_form(
        admin, "/admin/auth", "/admin/auth/settings", {"session_duration_minutes": "60"}
    )

    assert longer.status_code == 303
    assert 'value="60"' in admin.get("/admin/auth").text
    assert no_local_logins.status_code == 400
    assert "lock everyone out" in no_local_logins.text


# ----------------------------------------------------------------------------------------------------------------------
def test_11_an_oidc_provider_is_added_with_its_secret_changed_and_removed(
    admin: httpx.Client, enforced_server: server_module.Server, repo_root: Path
) -> None:
    provider: dict[str, str | list[str]] = {
        "provider_name": "authentik",
        "label": "Company login",
        "issuer": "https://auth.example.com/application/o/bearpond/",
        "client_id": "bearpond",
        "secret": "s3cret-from-the-provider",
        "scopes_text": "openid profile email",
        "groups_claim": "groups",
        "username_claim": "preferred_username",
        "name_claim": "name",
        "email_claim": "email",
        "logout": "standard",
    }
    bad_issuer: httpx.Response = post_form(
        admin, "/admin/auth/providers/new", "/admin/auth/providers", {**provider, "issuer": "auth.example.com"}
    )
    added: httpx.Response = post_form(admin, "/admin/auth/providers/new", "/admin/auth/providers", provider)
    auth_page: httpx.Response = admin.get("/admin/auth")
    edit_page: httpx.Response = admin.get("/admin/auth/providers/authentik")
    changed: httpx.Response = post_form(
        admin,
        "/admin/auth/providers/authentik",
        "/admin/auth/providers/authentik",
        {**provider, "secret": "", "label": "Staff login"},
    )
    login_page: httpx.Response = admin.get("/login")
    with enforced_server.auth.open_services() as services:
        provider_record: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(services.session, "authentik")
        )
        assert provider_record is not None
        stored_secret: str | None = provider_record.client_secret
    removed: httpx.Response = post_form(admin, "/admin/auth", "/admin/auth/providers/authentik/delete", {})

    assert bad_issuer.status_code == 400
    assert "An issuer is an https or http address." in bad_issuer.text
    assert 'value="Company login"' in bad_issuer.text
    assert added.status_code == 303
    assert "Company login" in auth_page.text
    assert "stored" in auth_page.text
    assert "http://127.0.0.1:8000/auth/oidc/authentik/callback" in edit_page.text
    assert "s3cret-from-the-provider" not in edit_page.text
    assert changed.status_code == 303
    assert stored_secret == "s3cret-from-the-provider"
    assert "Continue with Staff login" in login_page.text
    assert removed.status_code == 303
    assert "authentik" not in admin.get("/admin/auth").text


# ----------------------------------------------------------------------------------------------------------------------
def test_12_an_admin_form_without_the_secret_of_the_page_is_refused(admin: httpx.Client) -> None:
    forged: httpx.Response = admin.post("/admin/roles", data={"_csrf": "forged", "group_name": "sneaky"})

    assert forged.status_code == 403
    assert "sneaky" not in admin.get("/admin/roles").text


# ======================================================================================================================
class InMemoryOidcIdp:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    ISSUER: str = "https://idp.example"
    CLIENT_ID: str = "bearpond-oidc"
    CLIENT_SECRET: str = "oidc-client-secret"

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self) -> None:
        self.key: RSAKey = RSAKey.generate_key(2048, parameters={"kid": "idp-key", "use": "sig"})
        self.transport: httpx.MockTransport = httpx.MockTransport(self._answer)
        self.jwks_override: object | None = None
        self.supported_signing_algorithms: list[str] = ["RS256"]
        self.signing_algorithm: str = "RS256"
        self.id_token_override: str | None = None
        self._issued_by_code: dict[str, dict[str, str]] = {}
        self._claims_by_code: dict[str, dict[str, object]] = {}

    # ------------------------------------------------------------------------------------------------------------------
    def approve(self, authorization_url: str, claims: dict[str, object]) -> str:
        query: dict[str, list[str]] = parse_qs(urlparse(authorization_url).query)
        code: str = secrets.token_urlsafe(16)
        self._issued_by_code[code] = {
            "nonce": query["nonce"][0],
            "challenge": query["code_challenge"][0],
            "redirect_uri": query["redirect_uri"][0],
        }
        self._claims_by_code[code] = claims
        return f"{query['redirect_uri'][0]}?code={code}&state={query['state'][0]}"

    # ------------------------------------------------------------------------------------------------------------------
    def _answer(self, request: httpx.Request) -> httpx.Response:
        path: str = request.url.path
        response: httpx.Response
        if path == "/.well-known/openid-configuration":
            response = httpx.Response(
                200,
                json={
                    "issuer": InMemoryOidcIdp.ISSUER,
                    "authorization_endpoint": f"{InMemoryOidcIdp.ISSUER}/authorize",
                    "token_endpoint": f"{InMemoryOidcIdp.ISSUER}/token",
                    "jwks_uri": f"{InMemoryOidcIdp.ISSUER}/jwks",
                    "end_session_endpoint": f"{InMemoryOidcIdp.ISSUER}/logout",
                    "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                    "id_token_signing_alg_values_supported": list(self.supported_signing_algorithms),
                },
            )
        elif path == "/jwks":
            jwks_payload: object = (
                self.jwks_override if self.jwks_override is not None else KeySet([self.key]).as_dict(private=False)
            )
            response = httpx.Response(200, json=jwks_payload)
        elif path == "/token":
            response = self._answer_token(request)
        else:
            response = httpx.Response(404)
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def _answer_token(self, request: httpx.Request) -> httpx.Response:
        form: dict[str, list[str]] = parse_qs(request.content.decode("utf-8"))
        code: str = form.get("code", [""])[0]
        issued: dict[str, str] | None = self._issued_by_code.pop(code, None)
        expected_basic: str = base64.b64encode(
            f"{InMemoryOidcIdp.CLIENT_ID}:{InMemoryOidcIdp.CLIENT_SECRET}".encode("utf-8")
        ).decode("ascii")
        verifier: str = form.get("code_verifier", [""])[0]
        digest: bytes = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge: str = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        response: httpx.Response
        if issued is None:
            response = httpx.Response(400, json={"error": "invalid_grant"})
        elif request.headers.get("authorization") != f"Basic {expected_basic}":
            response = httpx.Response(401, json={"error": "invalid_client"})
        elif challenge != issued["challenge"] or form["redirect_uri"][0] != issued["redirect_uri"]:
            response = httpx.Response(400, json={"error": "invalid_grant"})
        else:
            id_token: str
            if self.id_token_override is not None:
                id_token = self.id_token_override
            else:
                now_seconds: int = int(time.time())
                claims: dict[str, object] = {
                    "iss": InMemoryOidcIdp.ISSUER,
                    "aud": InMemoryOidcIdp.CLIENT_ID,
                    "exp": now_seconds + 300,
                    "iat": now_seconds,
                    "nonce": issued["nonce"],
                    **self._claims_by_code[code],
                }
                if self.signing_algorithm == "HS256":
                    symmetric_key: OctKey = OctKey.import_key(InMemoryOidcIdp.CLIENT_SECRET.encode("utf-8"))
                    id_token = jwt.encode({"alg": "HS256"}, claims, symmetric_key)
                else:
                    id_token = jwt.encode({"alg": self.signing_algorithm, "kid": "idp-key"}, claims, self.key)
            response = httpx.Response(200, json={"id_token": id_token})
        return response


# ----------------------------------------------------------------------------------------------------------------------
def test_13_oidc_claim_inspection_runs_dry_and_personal_api_keys_inherit_mapped_roles(
    admin: httpx.Client, enforced_server: server_module.Server, enforced_url: str
) -> None:
    idp: InMemoryOidcIdp = InMemoryOidcIdp()
    enforced_server.auth.providers = oidc_providers.OidcProviders(idp.transport)
    alice_claims: dict[str, object] = {
        "sub": "alice-sub-1",
        "preferred_username": "alice",
        "name": "Alice Quant",
        "email": "alice@example.com",
        "groups": ["idp-writers"],
    }

    added_provider: httpx.Response = post_form(
        admin,
        "/admin/auth/providers/new",
        "/admin/auth/providers",
        {
            "provider_name": "idp",
            "label": "Company SSO",
            "issuer": InMemoryOidcIdp.ISSUER,
            "client_id": InMemoryOidcIdp.CLIENT_ID,
            "secret": InMemoryOidcIdp.CLIENT_SECRET,
            "scopes_text": "openid profile email",
            "groups_claim": "groups",
            "username_claim": "preferred_username",
            "name_claim": "name",
            "email_claim": "email",
            "logout": "standard",
        },
    )
    assert added_provider.status_code == 303
    mapped_group: httpx.Response = post_form(
        admin,
        "/admin/roles/mappings/new",
        "/admin/roles/map",
        {"provider_name": "idp", "provider_group_name": "idp-writers", "group_name": "writers"},
    )
    assert mapped_group.status_code == 303
    assert 'href="/auth/oidc/idp/inspect"' in admin.get("/admin/auth").text

    # dry-run claim inspection verifies claims and mapped roles without creating alice or replacing admin's session
    inspect_start: httpx.Response = admin.get("/auth/oidc/idp/inspect")
    assert inspect_start.status_code == 303
    inspect_callback_url: str = idp.approve(inspect_start.headers["location"], alice_claims)
    inspect_query: str = urlparse(inspect_callback_url).query
    inspected_page: httpx.Response = admin.get(f"/auth/oidc/idp/callback?{inspect_query}")
    me_after_inspect: dict[str, object] = admin.get("/auth/me").json()

    failed_start: httpx.Response = admin.get("/auth/oidc/idp/inspect")
    failed_state: str = parse_qs(urlparse(failed_start.headers["location"]).query)["state"][0]
    failed_page: httpx.Response = admin.get(
        f"/auth/oidc/idp/callback?error=access_denied&error_description=Cancelled&state={failed_state}"
    )

    with enforced_server.auth.open_services() as services:
        alice_before_login: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_username(
            services.session, InMemoryOidcIdp.ISSUER, "alice"
        )

    assert inspected_page.status_code == 200
    assert "OIDC claim inspection: Company SSO" in inspected_page.text
    assert "alice-sub-1" in inspected_page.text
    assert "idp-writers" in inspected_page.text
    assert "writers" in inspected_page.text
    assert me_after_inspect["username"] == "admin"
    assert alice_before_login is None
    assert failed_page.status_code == 400
    assert "Provider returned error &#34;access_denied&#34; (Cancelled)." in failed_page.text

    # once alice logs in for real, her personal api keys inherit mapped provider roles (and read-only caps writes)
    with httpx.Client(base_url=enforced_url, timeout=30.0) as alice_browser:
        login_start: httpx.Response = alice_browser.get("/auth/oidc/idp/login")
        assert login_start.status_code == 303
        login_callback_url: str = idp.approve(login_start.headers["location"], alice_claims)
        login_query: str = urlparse(login_callback_url).query
        login_finish: httpx.Response = alice_browser.get(f"/auth/oidc/idp/callback?{login_query}")
        assert login_finish.status_code == 303

    users_html: str = admin.get("/admin/users").text
    assert "Alice Quant" in users_html
    assert 'title="mapped from provider groups">writers</span>' in users_html

    with enforced_server.auth.open_services() as services:
        alice_user: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_username(
            services.session, InMemoryOidcIdp.ISSUER, "alice"
        )
        assert alice_user is not None
        full_key: api_key_authentication.NewApiKey = services.api_keys.create(
            services.session,
            alice_user,
            alice_user,
            api_key_authentication.ApiKeyRequest(key_name="alice-full", expires_in_days=None),
        )
        read_only_key: api_key_authentication.NewApiKey = services.api_keys.create(
            services.session,
            alice_user,
            alice_user,
            api_key_authentication.ApiKeyRequest(
                key_name="alice-readonly", expires_in_days=None, is_read_only=True
            ),
        )

    begin_body: dict[str, object] = {
        "added": [conftest.file_meta("year=2024/month=03/oidc.parquet", CONTENT).model_dump()],
        "removed": [],
    }
    with httpx.Client(base_url=enforced_url, headers={"Authorization": f"Bearer {full_key.token}"}) as full_api:
        full_read: httpx.Response = full_api.get("/repos/alpha/commits")
        full_write: httpx.Response = full_api.post("/repos/alpha/transactions", json=begin_body)
    with httpx.Client(base_url=enforced_url, headers={"Authorization": f"Bearer {read_only_key.token}"}) as ro_api:
        ro_read: httpx.Response = ro_api.get("/repos/alpha/commits")
        ro_write: httpx.Response = ro_api.post("/repos/alpha/transactions", json=begin_body)

    assert full_read.status_code == 200
    assert full_write.status_code == 200
    assert ro_read.status_code == 200
    assert ro_write.status_code == 403


# ----------------------------------------------------------------------------------------------------------------------
def test_14_an_oidc_provider_without_jwks_signing_keys_is_flagged_by_try_it_inspect_and_login(
    admin: httpx.Client, enforced_server: server_module.Server, enforced_url: str
) -> None:
    idp: InMemoryOidcIdp = InMemoryOidcIdp()
    idp.jwks_override = {}
    enforced_server.auth.providers = oidc_providers.OidcProviders(idp.transport)
    alice_claims: dict[str, object] = {
        "sub": "alice-sub-2",
        "preferred_username": "alice",
        "name": "Alice Quant",
    }

    added_provider: httpx.Response = post_form(
        admin,
        "/admin/auth/providers/new",
        "/admin/auth/providers",
        {
            "provider_name": "idp",
            "label": "Authentik SSO",
            "issuer": InMemoryOidcIdp.ISSUER,
            "client_id": InMemoryOidcIdp.CLIENT_ID,
            "secret": InMemoryOidcIdp.CLIENT_SECRET,
            "scopes_text": "openid profile email",
            "groups_claim": "groups",
            "username_claim": "preferred_username",
            "name_claim": "name",
            "email_claim": "email",
            "logout": "standard",
        },
    )
    assert added_provider.status_code == 303

    # clicking "Check discovery" flags the empty {} JWKS document right on the Authentication page
    try_it_empty: httpx.Response = post_form(admin, "/admin/auth", "/admin/auth/providers/idp/check", {})

    # clicking "Inspect claims" renders a clean 400 inspection failure page instead of a 500 error
    inspect_start: httpx.Response = admin.get("/auth/oidc/idp/inspect")
    inspect_callback: str = idp.approve(inspect_start.headers["location"], alice_claims)
    inspect_page: httpx.Response = admin.get(f"/auth/oidc/idp/callback?{urlparse(inspect_callback).query}")

    # attempting a real browser login redirects cleanly back to /login?error=failed instead of a 500 error
    with httpx.Client(base_url=enforced_url, timeout=30.0) as browser:
        login_start: httpx.Response = browser.get("/auth/oidc/idp/login")
        login_callback: str = idp.approve(login_start.headers["location"], alice_claims)
        login_finish: httpx.Response = browser.get(f"/auth/oidc/idp/callback?{urlparse(login_callback).query}")

    # once a signing key is enabled on the provider, "Check discovery" force-refreshes /jwks and succeeds
    idp.jwks_override = None
    try_it_fixed: httpx.Response = post_form(admin, "/admin/auth", "/admin/auth/providers/idp/check", {})

    assert try_it_empty.status_code == 400
    assert "no signing keys" in try_it_empty.text
    assert inspect_page.status_code == 400
    assert "no signing keys" in inspect_page.text
    assert login_finish.status_code == 303
    assert login_finish.headers["location"].startswith("/login?error=failed")
    assert try_it_fixed.status_code == 200
    assert "The provider can be used." in try_it_fixed.text


# ----------------------------------------------------------------------------------------------------------------------
def test_15_hs256_oidc_login_jwe_error_visibility_on_access_page_and_direct_group_to_role_mapping(
    admin: httpx.Client, enforced_server: server_module.Server, enforced_url: str
) -> None:
    idp: InMemoryOidcIdp = InMemoryOidcIdp()
    idp.supported_signing_algorithms = ["RS256", "HS256"]
    idp.jwks_override = {}
    idp.signing_algorithm = "HS256"
    enforced_server.auth.providers = oidc_providers.OidcProviders(idp.transport)
    bob_claims: dict[str, object] = {
        "sub": "bob-sub-1",
        "preferred_username": "bob",
        "name": "Bob Authentik",
        "groups": ["authentik Admins"],
    }

    added_provider: httpx.Response = post_form(
        admin,
        "/admin/auth/providers/new",
        "/admin/auth/providers",
        {
            "provider_name": "authentik",
            "label": "Authentik",
            "issuer": InMemoryOidcIdp.ISSUER,
            "client_id": InMemoryOidcIdp.CLIENT_ID,
            "secret": InMemoryOidcIdp.CLIENT_SECRET,
            "scopes_text": "openid profile email",
            "groups_claim": "groups",
            "username_claim": "preferred_username",
            "name_claim": "name",
            "email_claim": "email",
            "logout": "standard",
        },
    )
    assert added_provider.status_code == 303

    # a 5-part JWE token fails login cleanly and displays an actionable diagnostic right on /admin/auth
    idp.id_token_override = "eyJhbGciOiJSU0EtT0FFUCJ9.key.iv.ciphertext.tag"
    with httpx.Client(base_url=enforced_url, timeout=30.0) as bob_browser:
        jwe_start: httpx.Response = bob_browser.get("/auth/oidc/authentik/login")
        jwe_callback: str = idp.approve(jwe_start.headers["location"], bob_claims)
        jwe_finish: httpx.Response = bob_browser.get(f"/auth/oidc/authentik/callback?{urlparse(jwe_callback).query}")
    auth_with_error: httpx.Response = admin.get("/admin/auth")

    # clearing Encryption Key leaves Authentik's default HS256 + {} JWKS, which logs in and maps via /admin/roles/mappings/new
    idp.id_token_override = None
    prefilled_mapping: httpx.Response = admin.get(
        "/admin/roles/mappings/new?provider=authentik&group=authentik+Admins"
    )
    assert 'value="authentik Admins"' in prefilled_mapping.text
    mapped_on_roles: httpx.Response = post_form(
        admin,
        "/admin/roles/mappings/new",
        "/admin/roles/map",
        {"provider_name": "authentik", "provider_group_name": "authentik Admins", "group_name": "administrators"},
    )
    with httpx.Client(base_url=enforced_url, timeout=30.0) as bob_browser:
        hs_start: httpx.Response = bob_browser.get("/auth/oidc/authentik/login")
        hs_callback: str = idp.approve(hs_start.headers["location"], bob_claims)
        hs_finish: httpx.Response = bob_browser.get(f"/auth/oidc/authentik/callback?{urlparse(hs_callback).query}")
        bob_admin_auth: httpx.Response = bob_browser.get("/admin/auth")
        bob_admin_roles: httpx.Response = bob_browser.get("/admin/roles")

    assert jwe_finish.status_code == 303
    assert "Last OIDC error" in auth_with_error.text
    assert "encrypted (JWE) id token" in auth_with_error.text
    assert mapped_on_roles.status_code == 303
    assert hs_finish.status_code == 303
    assert bob_admin_auth.status_code == 200
    assert "Last OIDC error" not in bob_admin_auth.text
    assert bob_admin_roles.status_code == 200
    assert "authentik Admins" in bob_admin_roles.text


# ----------------------------------------------------------------------------------------------------------------------
def test_16_an_administrator_creates_and_deletes_repositories_in_the_web_ui(
    admin: httpx.Client, enforced_url: str
) -> None:
    # non-administrators neither see the New repository / Settings buttons nor are allowed to visit or submit them
    writer_link: str = invite(admin, "wendy", ["writers"])
    with httpx.Client(base_url=enforced_url, timeout=30.0) as writer:
        accept_invite(writer, writer_link)
        writer_repos_page: httpx.Response = writer.get("/repositories")
        writer_alpha_page: httpx.Response = writer.get("/repositories/alpha")
        writer_new_page: httpx.Response = writer.get("/repositories/new")
        writer_settings_page: httpx.Response = writer.get("/repositories/alpha/settings")
        writer_create_attempt: httpx.Response = post_form(
            writer, "/repositories", "/repositories", {"repo_name": "sneaky"}
        )
        writer_delete_attempt: httpx.Response = post_form(
            writer, "/repositories/alpha", "/repositories/alpha/delete", {"confirm_name": "alpha"}
        )

    assert 'href="/repositories/new"' not in writer_repos_page.text
    assert 'href="/repositories/alpha/settings"' not in writer_alpha_page.text
    assert writer_new_page.status_code == 403
    assert writer_settings_page.status_code == 403
    assert writer_create_attempt.status_code == 403
    assert writer_delete_attempt.status_code == 403

    # /repositories links to /repositories/new, which validates empty, reserved, malformed and duplicate names
    admin_repos_page: httpx.Response = admin.get("/repositories")
    new_repo_page: httpx.Response = admin.get("/repositories/new")
    empty_create: httpx.Response = post_form(admin, "/repositories/new", "/repositories", {"repo_name": "   "})
    reserved_create: httpx.Response = post_form(admin, "/repositories/new", "/repositories", {"repo_name": "new"})
    invalid_create: httpx.Response = post_form(admin, "/repositories/new", "/repositories", {"repo_name": "bad/name"})
    duplicate_create: httpx.Response = post_form(admin, "/repositories/new", "/repositories", {"repo_name": "alpha"})
    created: httpx.Response = post_form(admin, "/repositories/new", "/repositories", {"repo_name": "equities-daily"})

    assert 'href="/repositories/new"' in admin_repos_page.text
    assert "Create a new repository" not in admin_repos_page.text
    assert new_repo_page.status_code == 200
    assert "Create a new repository" in new_repo_page.text
    assert empty_create.status_code == 400
    assert "Enter a repository name." in empty_create.text
    assert reserved_create.status_code == 400
    assert '"new" is reserved and cannot be used as a repository name.' in html.unescape(reserved_create.text)
    assert invalid_create.status_code == 400
    assert "is not a valid repository name." in invalid_create.text
    assert 'value="bad/name"' in invalid_create.text
    assert duplicate_create.status_code == 409
    assert 'There is already a repository named "alpha".' in html.unescape(duplicate_create.text)
    assert created.status_code == 303
    assert created.headers["location"] == "/repositories/equities-daily"

    # /repositories/<name> links to /repositories/<name>/settings, where the confirmation dialog gates deletion
    added_rule: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new",
        "/admin/roles/rules",
        {"group_name": "viewers", "permission_name": "read", "repo_name": "equities-daily"},
    )
    repo_page: httpx.Response = admin.get("/repositories/equities-daily")
    settings_page: httpx.Response = admin.get("/repositories/equities-daily/settings")
    missing_settings_page: httpx.Response = admin.get("/repositories/no-such-repo/settings")
    wrong_confirm: httpx.Response = post_form(
        admin,
        "/repositories/equities-daily/settings",
        "/repositories/equities-daily/delete",
        {"confirm_name": "wrong-name"},
    )
    deleted: httpx.Response = post_form(
        admin,
        "/repositories/equities-daily/settings",
        "/repositories/equities-daily/delete",
        {"confirm_name": "equities-daily"},
    )
    repos_after_delete: httpx.Response = admin.get("/repositories")
    deleted_page: httpx.Response = admin.get("/repositories/equities-daily")
    roles_after_delete: httpx.Response = admin.get("/admin/roles")

    assert added_rule.status_code == 303
    assert 'href="/repositories/equities-daily/settings"' in repo_page.text
    assert "Delete this repository" not in repo_page.text
    assert settings_page.status_code == 200
    assert "equities-daily settings" in settings_page.text
    assert "bearpond clone " in settings_page.text
    assert 'data-dialog-open="delete-repo-dialog"' in settings_page.text
    assert missing_settings_page.status_code == 404
    assert wrong_confirm.status_code == 400
    assert 'Type "equities-daily" to confirm deleting this repository.' in html.unescape(wrong_confirm.text)
    assert '<dialog class="modal" id="delete-repo-dialog" aria-labelledby="delete-repo-title" open>' in wrong_confirm.text
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/repositories"
    assert ">equities-daily</a>" not in repos_after_delete.text
    assert deleted_page.status_code == 404
    assert "/repositories/equities-daily" not in roles_after_delete.text


# ----------------------------------------------------------------------------------------------------------------------
def test_17_an_administrator_renames_a_repository_from_its_settings_page(
    admin: httpx.Client, enforced_url: str
) -> None:
    writer_link: str = invite(admin, "walt", ["writers"])
    with httpx.Client(base_url=enforced_url, timeout=30.0) as writer:
        accept_invite(writer, writer_link)
        writer_rename_attempt: httpx.Response = post_form(
            writer, "/repositories/alpha", "/repositories/alpha/rename", {"new_name": "alpha-hijack"}
        )

    post_form(
        admin,
        "/admin/roles/rules/new",
        "/admin/roles/rules",
        {"group_name": "viewers", "permission_name": "read", "repo_name": "alpha"},
    )
    empty_rename: httpx.Response = post_form(
        admin, "/repositories/alpha/settings", "/repositories/alpha/rename", {"new_name": "   "}
    )
    reserved_rename: httpx.Response = post_form(
        admin, "/repositories/alpha/settings", "/repositories/alpha/rename", {"new_name": "new"}
    )
    invalid_rename: httpx.Response = post_form(
        admin, "/repositories/alpha/settings", "/repositories/alpha/rename", {"new_name": "bad/name"}
    )
    collision_rename: httpx.Response = post_form(
        admin, "/repositories/alpha/settings", "/repositories/alpha/rename", {"new_name": "beta"}
    )
    renamed: httpx.Response = post_form(
        admin, "/repositories/alpha/settings", "/repositories/alpha/rename", {"new_name": "alpha-v2"}
    )
    redirected_settings: httpx.Response = admin.get(renamed.headers["location"])
    old_repo_page: httpx.Response = admin.get("/repositories/alpha")
    new_repo_page: httpx.Response = admin.get("/repositories/alpha-v2")
    roles_after_rename: httpx.Response = admin.get("/admin/roles")

    assert writer_rename_attempt.status_code == 403
    assert empty_rename.status_code == 400
    assert "Enter a repository name." in empty_rename.text
    assert reserved_rename.status_code == 400
    assert '"new" is reserved and cannot be used as a repository name.' in html.unescape(reserved_rename.text)
    assert invalid_rename.status_code == 400
    assert "is not a valid repository name." in invalid_rename.text
    assert collision_rename.status_code == 409
    assert 'There is already a repository named "beta".' in html.unescape(collision_rename.text)
    assert renamed.status_code == 303
    assert renamed.headers["location"] == "/repositories/alpha-v2/settings?renamed_from=alpha"
    assert redirected_settings.status_code == 200
    assert 'Renamed repository "alpha" to "alpha-v2".' in html.unescape(redirected_settings.text)
    assert "bearpond remote " in redirected_settings.text
    assert old_repo_page.status_code == 404
    assert new_repo_page.status_code == 200
    assert "year=2024/" in new_repo_page.text
    assert 'href="/repositories/alpha-v2"' in roles_after_rename.text
    assert 'href="/repositories/alpha"' not in roles_after_rename.text


# ----------------------------------------------------------------------------------------------------------------------
def test_18_an_administrator_invites_email_and_mixed_case_usernames(
    admin: httpx.Client, enforced_url: str
) -> None:
    # inspect the HTML5 pattern on both username forms so email addresses, mixed case, and outer spaces pass browser validation
    invite_form_page: httpx.Response = admin.get("/admin/users/invite")
    service_form_page: httpx.Response = admin.get("/account/keys/service-accounts/new")
    invite_pattern_match: re.Match[str] | None = re.search(
        r'<input[^>]*name="username"[^>]*pattern="([^"]+)"', invite_form_page.text
    )
    service_pattern_match: re.Match[str] | None = re.search(
        r'<input[^>]*name="username"[^>]*pattern="([^"]+)"', service_form_page.text
    )
    assert invite_pattern_match is not None
    assert service_pattern_match is not None
    invite_pattern: re.Pattern[str] = re.compile(rf"^(?:{html.unescape(invite_pattern_match.group(1))})$")
    service_pattern: re.Pattern[str] = re.compile(rf"^(?:{html.unescape(service_pattern_match.group(1))})$")
    for valid_username in [
        "carter.mccullum@example.com",
        "Carter.McCullum@Example.com",
        " carter.mccullum+research@example.com ",
        "Carter",
        "jdoe",
    ]:
        assert invite_pattern.fullmatch(valid_username) is not None
        assert service_pattern.fullmatch(valid_username) is not None
    assert invite_pattern.fullmatch("a") is None
    assert invite_pattern.fullmatch("@example.com") is None

    # invite an email-address user with mixed case and surrounding spaces, then accept the link and log back in
    invited: httpx.Response = post_form(
        admin,
        "/admin/users/invite",
        "/admin/users/invite",
        {
            "username": " Carter.McCullum@Example.com ",
            "display_name": "Carter McCullum",
            "groups": ["writers"],
        },
    )
    assert invited.status_code == 200
    assert "<code>carter.mccullum@example.com</code>" in invited.text
    invite_link: str = find_link_url(invited.text)

    with httpx.Client(base_url=enforced_url, timeout=30.0) as user_browser:
        accept_invite(user_browser, invite_link)
        logged_in_home: httpx.Response = user_browser.get("/repositories")
        assert logged_in_home.status_code == 200
        assert "Carter McCullum" in logged_in_home.text
        post_form(user_browser, "/repositories", "/logout", {})

        relogin: httpx.Response = user_browser.post(
            "/login",
            data={
                "username": "Carter.McCullum@Example.com",
                "password": STRONG_PASSWORD,
                "next": "/repositories",
            },
        )
        assert relogin.status_code == 303
        assert user_browser.get("/repositories").status_code == 200


# ----------------------------------------------------------------------------------------------------------------------
def test_19_adding_a_permission_rule_from_repository_settings_returns_to_repository_settings(
    admin: httpx.Client
) -> None:
    post_form(admin, "/admin/roles/new", "/admin/roles", {"group_name": "alpha-readers"})

    # opening the form from a repository's settings page links Cancel and breadcrumbs back to that settings page
    from_repo_form: httpx.Response = admin.get("/admin/roles/rules/new?repo=alpha")
    assert from_repo_form.status_code == 200
    assert 'name="from_repo" value="alpha"' in from_repo_form.text
    assert 'href="/repositories/alpha/settings">Cancel</a>' in from_repo_form.text
    assert 'href="/repositories/alpha/settings">Settings</a>' in from_repo_form.text

    # submitting from repository settings redirects back to /repositories/alpha/settings with the new rule listed
    added_from_repo: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new?repo=alpha",
        "/admin/roles/rules",
        {
            "group_name": "alpha-readers",
            "permission_name": "read",
            "repo_name": "alpha",
            "from_repo": "alpha",
        },
    )
    assert added_from_repo.status_code == 303
    assert added_from_repo.headers["location"] == "/repositories/alpha/settings"
    settings_after_add: httpx.Response = admin.get("/repositories/alpha/settings")
    assert "alpha-readers" in settings_after_add.text

    # validation errors preserve the repository return target across retries, while Roles-originated rules stay on Roles
    duplicate_from_repo: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new?repo=alpha",
        "/admin/roles/rules",
        {
            "group_name": "alpha-readers",
            "permission_name": "read",
            "repo_name": "alpha",
            "from_repo": "alpha",
        },
    )
    assert duplicate_from_repo.status_code == 400
    assert 'name="from_repo" value="alpha"' in duplicate_from_repo.text
    assert 'href="/repositories/alpha/settings">Cancel</a>' in duplicate_from_repo.text

    added_from_roles: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new",
        "/admin/roles/rules",
        {"group_name": "alpha-readers", "permission_name": "write", "repo_name": "beta"},
    )
    assert added_from_roles.status_code == 303
    assert added_from_roles.headers["location"] == "/admin/roles#permission-rules"


# ----------------------------------------------------------------------------------------------------------------------
def test_20_a_repository_scoped_administrator_manages_only_that_repository_across_ui_and_api(
    admin: httpx.Client, enforced_url: str
) -> None:
    post_form(admin, "/admin/roles/new", "/admin/roles", {"group_name": "alpha-admins"})
    post_form(admin, "/admin/roles/new", "/admin/roles", {"group_name": "alpha-guests"})

    # locate the global administrators grant to verify server-wide lockout protection with scoped admin grants present
    roles_html: str = admin.get("/admin/roles").text
    index_pattern: str = r'name="rule_index" value="(\d+)">\s*<input type="hidden" name="grant_index" value="(\d+)"'
    administrators_indexes: re.Match[str] | None = None
    for chunk in roles_html.split("<tr>"):
        row: str = chunk.split("</tr>")[0]
        if "administrators" in row and "rule_index" in row:
            administrators_indexes = re.search(index_pattern, row)
    assert administrators_indexes is not None

    # grant Administer scoped solely to alpha from alpha's settings page
    scoped_admin_grant: httpx.Response = post_form(
        admin,
        "/admin/roles/rules/new?repo=alpha",
        "/admin/roles/rules",
        {
            "group_name": "alpha-admins",
            "permission_name": "admin",
            "repo_name": "alpha",
            "from_repo": "alpha",
        },
    )
    assert scoped_admin_grant.status_code == 303
    assert scoped_admin_grant.headers["location"] == "/repositories/alpha/settings"

    # a repository-scoped Administer grant on administrators still must not allow removing the global server admin grant
    post_form(
        admin,
        "/admin/roles/rules/new",
        "/admin/roles/rules",
        {"group_name": "administrators", "permission_name": "admin", "repo_name": "alpha"},
    )
    refused_global_admin_delete: httpx.Response = post_form(
        admin,
        "/admin/roles",
        "/admin/roles/rules/delete",
        {"rule_index": administrators_indexes.group(1), "grant_index": administrators_indexes.group(2)},
    )
    assert refused_global_admin_delete.status_code == 400
    assert "nobody who can administer" in refused_global_admin_delete.text

    anna_link: str = invite(admin, "anna", ["alpha-admins"])
    with httpx.Client(base_url=enforced_url, timeout=30.0) as anna:
        accept_invite(anna, anna_link)

        # anna sees and administers alpha, cannot see or administer beta, and has no server-wide admin access
        repos_listing: httpx.Response = anna.get("/repositories")
        alpha_view: httpx.Response = anna.get("/repositories/alpha")
        alpha_settings: httpx.Response = anna.get("/repositories/alpha/settings")
        beta_view: httpx.Response = anna.get("/repositories/beta")
        beta_settings: httpx.Response = anna.get("/repositories/beta/settings")
        assert repos_listing.status_code == 200
        assert ">alpha</a>" in repos_listing.text
        assert ">beta</a>" not in repos_listing.text
        assert alpha_view.status_code == 200
        assert 'href="/repositories/alpha/settings"' in alpha_view.text
        assert 'href="/admin/roles"' not in alpha_view.text
        assert alpha_settings.status_code == 200
        assert 'href="/admin/roles#permission-rules">Manage roles</a>' not in alpha_settings.text
        assert beta_view.status_code == 403
        assert beta_settings.status_code == 403
        assert anna.get("/admin/roles").status_code == 403
        assert anna.get("/admin/users").status_code == 403
        assert anna.get("/admin/auth").status_code == 403
        assert anna.get("/admin/roles/rules/new").status_code == 403
        assert anna.get("/admin/roles/rules/new?repo=beta").status_code == 403

        # anna opens Add rule for alpha, sees only alpha in scope choices, and cannot forge global or beta grants
        anna_rule_form: httpx.Response = anna.get("/admin/roles/rules/new?repo=alpha")
        assert anna_rule_form.status_code == 200
        assert '<option value="">every repository</option>' not in anna_rule_form.text
        assert '<option value="" selected>every repository</option>' not in anna_rule_form.text
        assert '<option value="alpha" selected>alpha</option>' in anna_rule_form.text
        assert '<option value="beta">' not in anna_rule_form.text

        forged_global: httpx.Response = post_form(
            anna,
            "/admin/roles/rules/new?repo=alpha",
            "/admin/roles/rules",
            {"group_name": "alpha-guests", "permission_name": "read", "repo_name": ""},
        )
        forged_beta: httpx.Response = post_form(
            anna,
            "/admin/roles/rules/new?repo=alpha",
            "/admin/roles/rules",
            {"group_name": "alpha-guests", "permission_name": "read", "repo_name": "beta"},
        )
        granted_guest: httpx.Response = post_form(
            anna,
            "/admin/roles/rules/new?repo=alpha",
            "/admin/roles/rules",
            {"group_name": "alpha-guests", "permission_name": "read", "repo_name": "alpha", "from_repo": "alpha"},
        )
        assert forged_global.status_code == 403
        assert forged_beta.status_code == 403
        assert granted_guest.status_code == 303
        assert granted_guest.headers["location"] == "/repositories/alpha/settings"

        # anna removes alpha-guests' scoped grant right from /repositories/alpha/settings, while global delete is refused
        settings_with_guest: str = anna.get("/repositories/alpha/settings").text
        guest_chip_match: re.Match[str] | None = re.search(
            r'name="rule_index" value="(\d+)">\s*'
            r'<input type="hidden" name="grant_index" value="(\d+)">\s*'
            r'<input type="hidden" name="from_repo" value="alpha">\s*'
            r'<span class="chip">Read<button class="chip-remove" title="Remove Read for alpha-guests">',
            settings_with_guest,
        )
        assert guest_chip_match is not None
        forged_delete_global: httpx.Response = post_form(
            anna,
            "/repositories/alpha/settings",
            "/admin/roles/rules/delete",
            {"rule_index": "0", "grant_index": "0", "from_repo": "alpha"},
        )
        removed_guest: httpx.Response = post_form(
            anna,
            "/repositories/alpha/settings",
            "/admin/roles/rules/delete",
            {
                "rule_index": guest_chip_match.group(1),
                "grant_index": guest_chip_match.group(2),
                "from_repo": "alpha",
            },
        )
        assert forged_delete_global.status_code == 403
        assert removed_guest.status_code == 303
        assert removed_guest.headers["location"] == "/repositories/alpha/settings"
        assert "alpha-guests" not in anna.get("/repositories/alpha/settings").text

        # anna renames alpha via Web UI (preserving her scoped admin grant) and via REST API with an API key
        ui_renamed: httpx.Response = post_form(
            anna,
            "/repositories/alpha/settings",
            "/repositories/alpha/rename",
            {"new_name": "alpha-managed"},
        )
        assert ui_renamed.status_code == 303
        assert anna.get("/repositories/alpha-managed/settings").status_code == 200

        created_key_page: httpx.Response = post_form(
            anna, "/account/keys/new", "/account/keys", {"key_name": "anna-cli"}
        )
        token_match: re.Match[str] | None = re.search(r'class="copy-field" value="(bp_[^"]+)"', created_key_page.text)
        assert token_match is not None
        api_headers: dict[str, str] = {"Authorization": f"Bearer {token_match.group(1)}"}

    with httpx.Client(base_url=enforced_url, headers=api_headers, timeout=30.0) as anna_api:
        assert anna_api.post("/repos", json={"name": "gamma"}).status_code == 403
        assert anna_api.patch("/repos/beta", json={"name": "beta-hijack"}).status_code == 403
        assert anna_api.delete("/repos/beta").status_code == 403
        assert anna_api.patch("/repos/alpha-managed", json={"name": "alpha-final"}).status_code == 200
        assert anna_api.delete("/repos/alpha-final").status_code == 204




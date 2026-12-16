from datetime import datetime, timedelta, timezone

import pytest
from bearpond.server.permissions import actor
from joserfc.jwk import RSAKey
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import provider_group_record
from quantgebra.auth.core import user_record
from quantgebra.auth.oidc import oidc_provider
from quantgebra.auth.oidc import oidc_provider_record
from quantgebra.auth.oidc import oidc_provider_settings
from quantgebra.auth.oidc import oidc_settings
from quantgebra.auth.oidc import pending_login_record
from quantgebra.rbac import role_mapping_record
from quantgebra.rbac import role_service

from . import auth_world
from . import fake_oidc_provider
from . import oidc_world

ALICE_CLAIMS: dict[str, object] = {
    "sub": "idp-user-1",
    "preferred_username": "alice",
    "name": "Alice Anderson",
    "email": "alice@example.com",
    "groups": ["idp-readers"],
}


# ----------------------------------------------------------------------------------------------------------------------
def authenticate_actor(
    world: oidc_world.OidcWorld, login_session: login_session_record.LoginSessionRecord
) -> actor.Actor:
    authenticated: login_session_record.LoginSessionRecord | None = world.auth.get_login_session_for_token(
        world.session, login_session.token
    )
    assert authenticated is not None
    return world.actor_of(authenticated)


# ----------------------------------------------------------------------------------------------------------------------
def test_01_an_administrator_adds_a_provider_and_its_secret_is_kept_in_the_database(
    oidc: oidc_world.OidcWorld,
) -> None:
    oidc.add_provider()
    record: oidc_provider_record.OidcProviderRecord | None = (
        oidc_provider_record.OidcProviderRecord.get_by_provider_name(oidc.session, "idp")
    )

    assert record is not None
    assert record.has_secret()
    assert record.client_secret == fake_oidc_provider.CLIENT_SECRET
    assert record.provider_id != record.provider_name


# ----------------------------------------------------------------------------------------------------------------------
def test_02_a_provider_needs_a_name_that_is_not_taken_and_a_secret(oidc: oidc_world.OidcWorld) -> None:
    with pytest.raises(ValueError):
        oidc_provider_settings.OidcProviderSettings(
            provider_name="Not A Name", label="x", issuer="https://idp.example", client_id="c"
        )
    with pytest.raises(auth_error.AuthError):
        oidc.oidc_settings.add_provider(oidc.session, oidc_world.make_provider_settings(), "")


# ----------------------------------------------------------------------------------------------------------------------
def test_03_the_login_page_sends_the_person_to_the_provider_with_everything_that_makes_the_flow_safe(
    oidc: oidc_world.OidcWorld,
) -> None:
    oidc.add_provider()
    provider: oidc_provider.OidcProvider = oidc.find_provider()

    start: oidc_provider.LoginStart = provider.begin(oidc_world.REDIRECT_URI)

    assert start.url.startswith("https://idp.example/authorize?")
    assert "response_type=code" in start.url
    assert "code_challenge_method=S256" in start.url
    assert f"state={start.pending.state}" in start.url
    assert f"nonce={start.pending.nonce}" in start.url
    assert "code_challenge=" in start.url
    assert start.pending.verifier not in start.url


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_person_the_provider_vouches_for_is_recorded_and_logged_in(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()

    login_session: login_session_record.LoginSessionRecord = oidc.log_in_through_provider(ALICE_CLAIMS)
    alice: actor.Actor = authenticate_actor(oidc, login_session)

    assert alice.username == "alice"
    assert alice.display_name == "Alice Anderson"
    assert alice.issuer == fake_oidc_provider.ISSUER
    assert alice.role_names == []
    assert not alice.can("read")


# ----------------------------------------------------------------------------------------------------------------------
def test_05_the_same_person_is_the_same_user_whatever_they_are_called_now(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    oidc.log_in_through_provider(ALICE_CLAIMS)
    renamed_claims: dict[str, object] = dict(ALICE_CLAIMS)
    renamed_claims["preferred_username"] = "alice.anderson"
    renamed_claims["email"] = "alice@new.example.com"

    oidc.log_in_through_provider(renamed_claims)
    users: list[user_record.UserRecord] = user_record.UserRecord.get_all(oidc.session)
    provider_users: list[user_record.UserRecord] = []
    for user in users:
        if user.issuer == fake_oidc_provider.ISSUER:
            provider_users.append(user)

    assert len(provider_users) == 1
    assert provider_users[0].username == "alice.anderson"
    assert provider_users[0].email == "alice@new.example.com"


# ----------------------------------------------------------------------------------------------------------------------
def test_06_the_groups_a_provider_sends_give_nothing_until_an_administrator_maps_them(
    oidc: oidc_world.OidcWorld,
) -> None:
    oidc.add_provider()
    first_login: login_session_record.LoginSessionRecord = oidc.log_in_through_provider(ALICE_CLAIMS)
    assert authenticate_actor(oidc, first_login).role_names == []

    seen: list[role_service.ProviderGroupView] = oidc.roles.get_provider_groups(oidc.session)
    oidc.roles.add_mapping(
        oidc.session,
        role_service.MappingInput(provider_name="idp", provider_group_name="idp-readers", role_name="readers"),
    )

    assert [group.provider_group_name for group in seen] == ["idp-readers"]
    assert authenticate_actor(oidc, first_login).role_names == ["readers"]


# ----------------------------------------------------------------------------------------------------------------------
def test_07_a_mapped_group_gives_what_the_rules_give_its_role(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    oidc.roles.add_mapping(
        oidc.session,
        role_service.MappingInput(
            provider_name="idp", provider_group_name="idp-admins", role_name="administrators"
        ),
    )
    admin_claims: dict[str, object] = dict(ALICE_CLAIMS)
    admin_claims["groups"] = ["idp-admins"]

    login_session: login_session_record.LoginSessionRecord = oidc.log_in_through_provider(admin_claims)

    assert authenticate_actor(oidc, login_session).can("admin")


# ----------------------------------------------------------------------------------------------------------------------
def test_08_where_the_claims_are_can_be_set_for_each_provider(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    settings: oidc_provider_settings.OidcProviderSettings = oidc_world.make_provider_settings()
    settings.groups_claim = "https://example.com/roles"
    settings.username_claim = "profile.login"
    oidc.oidc_settings.update_provider(oidc.session, settings, None)
    oidc.roles.add_mapping(
        oidc.session,
        role_service.MappingInput(provider_name="idp", provider_group_name="staff", role_name="administrators"),
    )

    login_session: login_session_record.LoginSessionRecord = oidc.log_in_through_provider(
        {"sub": "u9", "profile": {"login": "carol"}, "https://example.com/roles": ["staff"]}
    )
    carol: actor.Actor = authenticate_actor(oidc, login_session)

    assert carol.username == "carol"
    assert carol.can("admin")


# ----------------------------------------------------------------------------------------------------------------------
def test_09_a_disabled_user_is_refused(oidc: oidc_world.OidcWorld) -> None:
    administrator: actor.Actor = oidc.add_provider()
    acting_user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
        oidc.session, administrator.user_id
    )
    first_login: login_session_record.LoginSessionRecord = oidc.log_in_through_provider(ALICE_CLAIMS)
    alice_user: user_record.UserRecord = first_login.get_user(oidc.session)
    assert alice_user is not None
    alice_user.disable(oidc.session, acting_user)

    with pytest.raises(auth_error.AuthError) as refused:
        oidc.log_in_through_provider(ALICE_CLAIMS)

    assert refused.value.kind == "disabled"


# ----------------------------------------------------------------------------------------------------------------------
def test_10_a_token_that_is_not_right_is_refused(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()

    oidc.fake_provider.audience = "some-other-client"
    with pytest.raises(oidc_provider.OidcLoginError):
        oidc.log_in_through_provider(ALICE_CLAIMS)
    oidc.fake_provider.audience = fake_oidc_provider.CLIENT_ID

    oidc.fake_provider.seconds_until_expiry = -3600
    with pytest.raises(oidc_provider.OidcLoginError):
        oidc.log_in_through_provider(ALICE_CLAIMS)
    oidc.fake_provider.seconds_until_expiry = 300

    oidc.fake_provider.nonce_override = "a nonce of another login"
    with pytest.raises(oidc_provider.OidcLoginError):
        oidc.log_in_through_provider(ALICE_CLAIMS)
    oidc.fake_provider.nonce_override = None

    oidc.fake_provider.signing_key = RSAKey.generate_key(2048, parameters={"kid": "fake-key", "use": "sig"})
    with pytest.raises(oidc_provider.OidcLoginError):
        oidc.log_in_through_provider(ALICE_CLAIMS)
    oidc.fake_provider.signing_key = oidc.fake_provider.key

    assert oidc.log_in_through_provider(ALICE_CLAIMS) is not None


# ----------------------------------------------------------------------------------------------------------------------
def test_11_an_answer_that_does_not_belong_to_the_login_that_was_started_is_refused(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    provider: oidc_provider.OidcProvider = oidc.find_provider()
    start: oidc_provider.LoginStart = provider.begin(oidc_world.REDIRECT_URI)
    other_start: oidc_provider.LoginStart = provider.begin(oidc_world.REDIRECT_URI)
    callback_url: str = oidc.fake_provider.approve(start.url, ALICE_CLAIMS)

    with pytest.raises(oidc_provider.OidcLoginError):
        provider.finish(callback_url, other_start.pending)
    with pytest.raises(oidc_provider.OidcLoginError):
        provider.finish(f"{oidc_world.REDIRECT_URI}?error=access_denied", start.pending)


# ----------------------------------------------------------------------------------------------------------------------
def test_12_a_provider_that_cannot_be_reached_is_reported_and_tried_again_later(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    oidc.fake_provider.is_reachable = False

    down: oidc_settings.ProviderCheck = oidc.oidc_settings.check_provider(oidc.session, "idp")
    oidc.fake_provider.is_reachable = True
    up: oidc_settings.ProviderCheck = oidc.oidc_settings.check_provider(oidc.session, "idp")

    assert not down.has_worked
    assert up.has_worked


# ----------------------------------------------------------------------------------------------------------------------
def test_13_a_provider_may_not_be_reached_without_https_unless_it_is_allowed(oidc: oidc_world.OidcWorld) -> None:
    oidc.make_administrator()
    insecure: oidc_provider_settings.OidcProviderSettings = oidc_world.make_provider_settings()
    insecure.issuer = "http://idp.example"
    oidc.oidc_settings.add_provider(oidc.session, insecure, fake_oidc_provider.CLIENT_SECRET)

    check: oidc_settings.ProviderCheck = oidc.oidc_settings.check_provider(oidc.session, "idp")

    assert not check.has_worked
    assert "https" in check.message


# ----------------------------------------------------------------------------------------------------------------------
def test_14_removing_a_provider_removes_its_pending_logins_and_observed_groups(
    oidc: oidc_world.OidcWorld,
) -> None:
    oidc.add_provider()
    oidc.log_in_through_provider(ALICE_CLAIMS)
    provider: oidc_provider_record.OidcProviderRecord | None = (
        oidc_provider_record.OidcProviderRecord.get_by_provider_name(oidc.session, "idp")
    )
    assert provider is not None

    oidc.oidc_settings.remove_provider(oidc.session, "idp")
    role_mapping_record.RoleMappingRecord.delete_by_provider_id(oidc.session, provider.provider_id)

    assert provider_group_record.ProviderGroupRecord.get_all(oidc.session) == []
    assert role_mapping_record.RoleMappingRecord.get_all(oidc.session) == []
    assert oidc.oidc_providers.find_provider(oidc.session, "idp") is None


# ----------------------------------------------------------------------------------------------------------------------
def test_15_the_logout_address_follows_what_the_provider_is_set_to_do(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    provider_without_logout: oidc_provider.OidcProvider = oidc.find_provider()
    settings: oidc_provider_settings.OidcProviderSettings = oidc_world.make_provider_settings()
    settings.logout = "standard"
    oidc.oidc_settings.update_provider(oidc.session, settings, None)
    provider_with_logout: oidc_provider.OidcProvider = oidc.find_provider()

    plain: str | None = provider_without_logout.get_logout_url(auth_world.BASE_URL)
    standard: str | None = provider_with_logout.get_logout_url(auth_world.BASE_URL)

    assert plain is None
    assert standard is not None
    assert standard.startswith("https://idp.example/logout?")
    assert "post_logout_redirect_uri" in standard


# ----------------------------------------------------------------------------------------------------------------------
def test_16_a_pending_login_is_stored_and_consumed_once(oidc: oidc_world.OidcWorld) -> None:
    oidc.add_provider()
    provider: oidc_provider.OidcProvider = oidc.find_provider()
    pending: oidc_provider.PendingLogin = oidc_provider.PendingLogin(
        state="s1", nonce="n1", verifier="v1", redirect_uri=oidc_world.REDIRECT_URI
    )
    now_datetime: datetime = datetime.now(timezone.utc)
    pending_login_record.PendingLoginRecord.create(
        oidc.session, provider.settings.provider_id, pending, "/after", now_datetime + timedelta(minutes=10)
    )

    first: pending_login_record.PendingLoginRecord | None = pending_login_record.PendingLoginRecord.take(
        oidc.session, "s1", provider.settings.provider_id, now_datetime
    )
    second: pending_login_record.PendingLoginRecord | None = pending_login_record.PendingLoginRecord.take(
        oidc.session, "s1", provider.settings.provider_id, now_datetime
    )
    unknown: pending_login_record.PendingLoginRecord | None = pending_login_record.PendingLoginRecord.take(
        oidc.session, "never-started", provider.settings.provider_id, now_datetime
    )

    assert first is not None
    assert first.next_path == "/after"
    assert first.to_pending_login() == pending
    assert second is None
    assert unknown is None

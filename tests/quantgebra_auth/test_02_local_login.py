import pytest
from bearpond.server.permissions import actor
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record
from quantgebra.auth.local import local_authentication
from quantgebra.auth.local import login_throttle

from . import auth_world


# ----------------------------------------------------------------------------------------------------------------------
def make_administrator_user(world: auth_world.AuthWorld) -> user_record.UserRecord:
    administrator: actor.Actor = world.make_administrator()
    return user_record.UserRecord.get_by_user_id_or_refuse(world.session, administrator.user_id)


# ----------------------------------------------------------------------------------------------------------------------
def test_01_a_right_password_logs_in_and_the_login_is_recognized(world: auth_world.AuthWorld) -> None:
    world.make_administrator()

    login_session: login_session_record.LoginSessionRecord = world.local.login(
        world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.1"
    )
    authenticated: login_session_record.LoginSessionRecord | None = world.auth.get_login_session_for_token(
        world.session, login_session.token
    )

    assert authenticated is not None
    request_actor: actor.Actor = world.actor_of(authenticated)
    assert request_actor.username == "admin"
    assert request_actor.issuer == "local"
    assert request_actor.role_names == ["administrators"]


# ----------------------------------------------------------------------------------------------------------------------
def test_02_the_user_name_is_not_case_sensitive(world: auth_world.AuthWorld) -> None:
    world.make_administrator()

    login_session: login_session_record.LoginSessionRecord = world.local.login(
        world.session, "  ADMIN ", auth_world.STRONG_PASSWORD, "10.0.0.1"
    )

    assert world.auth.get_login_session_for_token(world.session, login_session.token) is not None


# ----------------------------------------------------------------------------------------------------------------------
def test_03_a_wrong_password_and_an_unknown_user_name_are_refused_in_the_same_words(
    world: auth_world.AuthWorld,
) -> None:
    world.make_administrator()

    with pytest.raises(auth_error.AuthError) as wrong_password:
        world.local.login(world.session, "admin", "not the password at all", "10.0.0.1")
    with pytest.raises(auth_error.AuthError) as unknown_user:
        world.local.login(world.session, "nobody", "not the password at all", "10.0.0.1")

    assert wrong_password.value.kind == "invalid_credentials"
    assert unknown_user.value.message == wrong_password.value.message


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_user_name_is_locked_for_a_while_after_too_many_wrong_passwords(
    world_factory: auth_world.WorldFactory,
) -> None:
    world: auth_world.AuthWorld = world_factory(login_throttle.LoginThrottle(3, 30))
    world.make_administrator()
    for attempt_number in range(3):
        with pytest.raises(auth_error.AuthError):
            world.local.login(world.session, "admin", f"wrong password number {attempt_number}", "10.0.0.1")

    with pytest.raises(auth_error.AuthError) as locked:
        world.local.login(world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.1")

    assert locked.value.kind == "throttled"


# ----------------------------------------------------------------------------------------------------------------------
def test_05_an_address_is_locked_for_a_while_after_too_many_wrong_passwords_for_any_names(
    world_factory: auth_world.WorldFactory,
) -> None:
    world: auth_world.AuthWorld = world_factory(login_throttle.LoginThrottle(5, 4))
    world.make_administrator()
    for attempt_number in range(4):
        with pytest.raises(auth_error.AuthError):
            world.local.login(world.session, f"nobody{attempt_number}", "not the password at all", "10.0.0.9")

    with pytest.raises(auth_error.AuthError) as locked:
        world.local.login(world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.9")

    assert locked.value.kind == "throttled"


# ----------------------------------------------------------------------------------------------------------------------
def test_06_logging_out_ends_the_login(world: auth_world.AuthWorld) -> None:
    world.make_administrator()
    login_session: login_session_record.LoginSessionRecord = world.local.login(
        world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.1"
    )

    world.auth.end_login_session(world.session, login_session.token)

    assert world.auth.get_login_session_for_token(world.session, login_session.token) is None


# ----------------------------------------------------------------------------------------------------------------------
def test_07_a_secret_that_is_not_a_login_is_not_recognized(world: auth_world.AuthWorld) -> None:
    world.make_administrator()

    assert world.auth.get_login_session_for_token(world.session, "not-a-secret") is None


# ----------------------------------------------------------------------------------------------------------------------
def test_08_a_login_that_has_run_out_is_not_recognized(world: auth_world.AuthWorld) -> None:
    world.make_administrator()
    login_session: login_session_record.LoginSessionRecord = world.local.login(
        world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.1"
    )
    login_session.expires_datetime = login_session.created_datetime.replace(year=2000)
    world.session.flush()

    assert world.auth.get_login_session_for_token(world.session, login_session.token) is None


# ----------------------------------------------------------------------------------------------------------------------
def test_09_a_password_that_is_too_short_or_the_user_name_is_refused_when_it_is_chosen(
    world: auth_world.AuthWorld,
) -> None:
    administrator: user_record.UserRecord = make_administrator_user(world)
    request: local_authentication.InviteRequest = local_authentication.InviteRequest(
        username="alice-in-wonderland", display_name="Alice"
    )
    user_and_link: local_authentication.UserAndInviteLink = world.local.invite(world.session, administrator, request)
    token: str = auth_world.token_of(user_and_link.link)

    with pytest.raises(auth_error.AuthError) as too_short:
        world.local.accept_invite(world.session, token, "short")
    with pytest.raises(auth_error.AuthError) as same_as_name:
        world.local.accept_invite(world.session, token, "Alice-In-Wonderland")

    assert too_short.value.kind == "weak_password"
    assert same_as_name.value.kind == "weak_password"
    assert world.local.get_invite_info(world.session, token) is not None


# ----------------------------------------------------------------------------------------------------------------------
def test_10_changing_the_password_needs_the_present_one_and_ends_the_other_logins(world: auth_world.AuthWorld) -> None:
    world.make_administrator()
    first_login: login_session_record.LoginSessionRecord = world.local.login(
        world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.1"
    )
    second_login: login_session_record.LoginSessionRecord = world.local.login(
        world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.2"
    )

    with pytest.raises(auth_error.AuthError) as not_the_present_one:
        world.local.change_password(
            world.session, second_login, "not the present one", "a brand new long password"
        )
    world.local.change_password(
        world.session, second_login, auth_world.STRONG_PASSWORD, "a brand new long password"
    )

    assert not_the_present_one.value.kind == "invalid_credentials"
    assert world.auth.get_login_session_for_token(world.session, first_login.token) is None
    assert world.auth.get_login_session_for_token(world.session, second_login.token) is not None
    assert world.local.login(world.session, "admin", "a brand new long password", "10.0.0.1") is not None


# ----------------------------------------------------------------------------------------------------------------------
def test_11_an_administrator_invites_a_person_and_makes_a_link_to_reset_a_password(world: auth_world.AuthWorld) -> None:
    administrator_actor: actor.Actor = world.make_administrator()
    administrator: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
        world.session, administrator_actor.user_id
    )
    world.make_user(administrator_actor, "alice", [])
    alice_id: str | None = world.local.find_user_id(world.session, "alice")
    assert alice_id is not None

    link: local_authentication.InviteLink = world.local.reset_link(world.session, administrator, alice_id)
    info: local_authentication.InviteInfo | None = world.local.get_invite_info(
        world.session, auth_world.token_of(link)
    )

    assert info is not None
    assert info.purpose == "reset"
    assert info.username == "alice"


# ----------------------------------------------------------------------------------------------------------------------
def test_12_a_user_name_can_be_an_email_address(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator_user(world)
    request: local_authentication.InviteRequest = local_authentication.InviteRequest(
        username="Alice+Research@Example.com", display_name="Alice"
    )

    user_and_link: local_authentication.UserAndInviteLink = world.local.invite(world.session, administrator, request)

    assert user_and_link.user.username == "alice+research@example.com"


# ----------------------------------------------------------------------------------------------------------------------
def test_13_a_user_name_that_is_taken_or_not_a_user_name_is_refused(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator_user(world)
    taken: local_authentication.InviteRequest = local_authentication.InviteRequest(
        username="admin", display_name="Another"
    )
    invalid: local_authentication.InviteRequest = local_authentication.InviteRequest(
        username="Not A Name!", display_name="Invalid"
    )

    with pytest.raises(auth_error.AuthError) as already_there:
        world.local.invite(world.session, administrator, taken)
    with pytest.raises(auth_error.AuthError) as not_a_name:
        world.local.invite(world.session, administrator, invalid)

    assert already_there.value.kind == "invalid_request"
    assert not_a_name.value.kind == "invalid_request"
    assert len(user_record.UserRecord.get_all(world.session)) == 1

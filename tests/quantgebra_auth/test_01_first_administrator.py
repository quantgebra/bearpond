import pytest
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record
from quantgebra.auth.local import local_authentication
from quantgebra.rbac import user_role_record

from . import auth_world


# ----------------------------------------------------------------------------------------------------------------------
def test_01_a_new_service_makes_the_account_admin_and_a_link_to_choose_its_password(
    world: auth_world.AuthWorld,
) -> None:
    outcome: local_authentication.FirstAdministratorOutcome = world.start()

    assert outcome.kind == "link"
    assert outcome.user is not None
    assert outcome.user.username == "admin"
    assert outcome.link is not None
    assert outcome.link.path.startswith("/invite/")
    users: list[user_record.UserRecord] = user_record.UserRecord.get_all(world.session)
    assert [user.username for user in users] == ["admin"]
    assert user_role_record.UserRoleRecord.get_role_names_by_user_id(world.session, users[0].user_id) == [
        "administrators"
    ]


# ----------------------------------------------------------------------------------------------------------------------
def test_02_the_account_cannot_log_in_until_its_owner_has_chosen_a_password(world: auth_world.AuthWorld) -> None:
    world.start()

    with pytest.raises(auth_error.AuthError) as refused:
        world.local.login(world.session, "admin", auth_world.STRONG_PASSWORD, "10.0.0.1")

    assert refused.value.kind == "invalid_credentials"


# ----------------------------------------------------------------------------------------------------------------------
def test_03_following_the_link_chooses_the_password_and_logs_the_owner_in(world: auth_world.AuthWorld) -> None:
    outcome: local_authentication.FirstAdministratorOutcome = world.start()
    assert outcome.link is not None
    token: str = auth_world.token_of(outcome.link)

    info: local_authentication.InviteInfo | None = world.local.get_invite_info(world.session, token)
    login_session: login_session_record.LoginSessionRecord = world.local.accept_invite(
        world.session, token, auth_world.STRONG_PASSWORD
    )
    authenticated: login_session_record.LoginSessionRecord | None = world.auth.get_login_session_for_token(
        world.session, login_session.token
    )

    assert info is not None
    assert info.username == "admin"
    assert info.purpose == "invite"
    assert authenticated is not None
    assert world.actor_of(authenticated).can("admin")


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_link_works_once(world: auth_world.AuthWorld) -> None:
    outcome: local_authentication.FirstAdministratorOutcome = world.start()
    assert outcome.link is not None
    token: str = auth_world.token_of(outcome.link)
    world.local.accept_invite(world.session, token, auth_world.STRONG_PASSWORD)

    info: local_authentication.InviteInfo | None = world.local.get_invite_info(world.session, token)

    assert info is None


# ----------------------------------------------------------------------------------------------------------------------
def test_05_every_start_makes_a_new_link_until_the_first_one_has_been_used(world: auth_world.AuthWorld) -> None:
    first: local_authentication.FirstAdministratorOutcome = world.start()

    second: local_authentication.FirstAdministratorOutcome = world.start()

    assert first.link is not None
    assert second.kind == "link"
    assert second.link is not None
    assert second.link.path != first.link.path
    assert len(user_record.UserRecord.get_all(world.session)) == 1
    assert world.local.get_invite_info(world.session, auth_world.token_of(second.link)) is not None


# ----------------------------------------------------------------------------------------------------------------------
def test_06_once_the_password_is_chosen_a_start_changes_nothing(world: auth_world.AuthWorld) -> None:
    world.make_administrator()

    outcome: local_authentication.FirstAdministratorOutcome = world.start()

    assert outcome.kind == "not_needed"
    assert len(user_record.UserRecord.get_all(world.session)) == 1


# ----------------------------------------------------------------------------------------------------------------------
def test_07_the_core_login_operation_does_not_own_host_enablement_policy(world: auth_world.AuthWorld) -> None:
    world.current_config.config.is_local_enabled = False

    outcome: local_authentication.FirstAdministratorOutcome = world.local.ensure_first_administrator(world.session)

    assert outcome.kind == "link"
    assert outcome.user is not None
    assert outcome.user.username == "admin"

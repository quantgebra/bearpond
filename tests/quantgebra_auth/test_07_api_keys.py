from datetime import datetime, timedelta, timezone

import pytest
from bearpond.server.permissions import actor
from quantgebra.auth.apikey import api_key_authentication
from quantgebra.auth.apikey import api_key_record
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import token_secrets
from quantgebra.auth.core import user_record
from quantgebra.rbac import role_record
from quantgebra.rbac import user_role_record

from . import auth_world


# ----------------------------------------------------------------------------------------------------------------------
def make_key(
    world: auth_world.AuthWorld,
    acting_user: user_record.UserRecord,
    owner: user_record.UserRecord,
    expires_in_days: int | None = None,
) -> api_key_authentication.NewApiKey:
    request: api_key_authentication.ApiKeyRequest = api_key_authentication.ApiKeyRequest(
        key_name="ci-main", expires_in_days=expires_in_days
    )
    return world.services.api_keys.create(world.session, acting_user, owner, request)


# ----------------------------------------------------------------------------------------------------------------------
def make_administrator(world: auth_world.AuthWorld) -> user_record.UserRecord:
    administrator: actor.Actor = world.make_administrator()
    return user_record.UserRecord.get_by_user_id_or_refuse(world.session, administrator.user_id)


# ----------------------------------------------------------------------------------------------------------------------
def make_reader(world: auth_world.AuthWorld, administrator: user_record.UserRecord) -> user_record.UserRecord:
    administrator_actor: actor.Actor = world.services.make_actor_of_user(world.session, administrator)
    login_session: login_session_record.LoginSessionRecord = world.make_user(
        administrator_actor, "rita", ["readers"]
    )
    result: user_record.UserRecord = login_session.get_user(world.session)
    assert result is not None
    return result


# ----------------------------------------------------------------------------------------------------------------------
def test_01_a_key_acts_as_its_user_with_the_roles_that_user_was_given(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    reader: user_record.UserRecord = make_reader(world, administrator)

    new_key: api_key_authentication.NewApiKey = make_key(world, reader, reader)
    key_user: user_record.UserRecord | None = world.services.api_keys.authenticate(world.session, new_key.token)

    assert new_key.token.startswith("key_")
    assert new_key.key.prefix == new_key.token[:9]
    assert key_user is not None
    key_actor: actor.Actor = world.services.make_actor_of_user(world.session, key_user)
    assert key_actor.username == "rita"
    assert key_actor.role_names == ["readers"]
    assert key_actor.can("read")
    assert not key_actor.can("write")


# ----------------------------------------------------------------------------------------------------------------------
def test_02_only_a_hash_of_the_secret_is_kept(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)

    new_key: api_key_authentication.NewApiKey = make_key(world, administrator, administrator)
    stored: api_key_record.ApiKeyRecord | None = api_key_record.ApiKeyRecord.get_by_key_id(
        world.session, new_key.key.key_id
    )

    assert stored is not None
    assert stored.token_hash == token_secrets.hash_token(new_key.token)
    assert new_key.token not in stored.token_hash


# ----------------------------------------------------------------------------------------------------------------------
def test_03_a_secret_that_is_not_a_key_is_not_recognized(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    new_key: api_key_authentication.NewApiKey = make_key(world, administrator, administrator)

    assert world.services.api_keys.authenticate(world.session, new_key.token + "x") is None
    assert world.services.api_keys.authenticate(world.session, "other_" + new_key.token) is None
    assert world.services.api_keys.authenticate(world.session, "") is None


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_revoked_key_stops_working_at_once(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    new_key: api_key_authentication.NewApiKey = make_key(world, administrator, administrator)

    api_key_record.ApiKeyRecord.delete_by_key_id(world.session, new_key.key.key_id)

    assert world.services.api_keys.authenticate(world.session, new_key.token) is None
    assert api_key_record.ApiKeyRecord.get_all_by_user_id(world.session, administrator.user_id) == []


# ----------------------------------------------------------------------------------------------------------------------
def test_05_a_key_that_has_run_out_stops_working(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    new_key: api_key_authentication.NewApiKey = make_key(world, administrator, administrator, 30)
    stored: api_key_record.ApiKeyRecord | None = api_key_record.ApiKeyRecord.get_by_key_id(
        world.session, new_key.key.key_id
    )
    assert stored is not None

    stored.expires_datetime = datetime.now(timezone.utc) - timedelta(seconds=1)
    world.session.flush()

    assert world.services.api_keys.authenticate(world.session, new_key.token) is None
    assert stored.is_expired(datetime.now(timezone.utc))


# ----------------------------------------------------------------------------------------------------------------------
def test_06_a_key_of_a_disabled_user_does_not_work(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    reader: user_record.UserRecord = make_reader(world, administrator)
    new_key: api_key_authentication.NewApiKey = make_key(world, reader, reader)

    reader.disable(world.session, administrator)

    assert world.services.api_keys.authenticate(world.session, new_key.token) is None


# ----------------------------------------------------------------------------------------------------------------------
def test_07_a_key_is_made_for_its_user_or_a_service_account(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    reader: user_record.UserRecord = make_reader(world, administrator)

    with pytest.raises(auth_error.AuthError):
        make_key(world, reader, administrator)
    with pytest.raises(auth_error.AuthError):
        make_key(world, administrator, reader)

    own_key: api_key_authentication.NewApiKey = make_key(world, reader, reader)

    assert own_key.key.user_id == reader.user_id


# ----------------------------------------------------------------------------------------------------------------------
def test_08_a_key_needs_a_name_and_lasts_a_sensible_number_of_days(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)

    for key_name, expires_in_days in [("  ", None), ("x" * 65, None), ("bell\x07", None), ("ok", 0), ("ok", 3651)]:
        request: api_key_authentication.ApiKeyRequest = api_key_authentication.ApiKeyRequest(
            key_name=key_name, expires_in_days=expires_in_days
        )
        with pytest.raises(auth_error.AuthError):
            world.services.api_keys.create(world.session, administrator, administrator, request)


# ----------------------------------------------------------------------------------------------------------------------
def test_09_using_a_key_is_noted_but_not_on_every_request(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    new_key: api_key_authentication.NewApiKey = make_key(world, administrator, administrator)

    world.services.api_keys.authenticate(world.session, new_key.token)
    first_use: datetime | None = new_key.key.last_used_datetime
    world.services.api_keys.authenticate(world.session, new_key.token)
    second_use: datetime | None = new_key.key.last_used_datetime

    assert first_use is not None
    assert second_use == first_use


# ----------------------------------------------------------------------------------------------------------------------
def test_10_a_service_account_cannot_log_in_and_is_reached_with_its_keys(world: auth_world.AuthWorld) -> None:
    administrator: user_record.UserRecord = make_administrator(world)
    request: user_record.ServiceAccountInput = user_record.ServiceAccountInput(
        username="CI", display_name="Nightly ETL"
    )

    account: user_record.UserRecord = user_record.UserRecord.create_service_account(world.session, request)
    roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
        world.session, ["writers"]
    )
    user_role_record.UserRoleRecord.set_user_roles(world.session, account, roles)
    new_key: api_key_authentication.NewApiKey = make_key(world, administrator, account)
    key_user: user_record.UserRecord | None = world.services.api_keys.authenticate(world.session, new_key.token)

    assert account.username == "ci"
    assert account.issuer == "service"
    assert key_user is not None
    key_actor: actor.Actor = world.services.make_actor_of_user(world.session, key_user)
    assert key_actor.can("write")
    with pytest.raises(auth_error.AuthError):
        world.local.login(world.session, "ci", auth_world.STRONG_PASSWORD, "10.0.0.1")
    with pytest.raises(auth_error.AuthError):
        user_record.UserRecord.create_service_account(world.session, request)


# ----------------------------------------------------------------------------------------------------------------------
def test_11_service_account_user_names_are_validated(world: auth_world.AuthWorld) -> None:
    make_administrator(world)

    with pytest.raises(auth_error.AuthError):
        user_record.UserRecord.create_service_account(
            world.session, user_record.ServiceAccountInput(username="not a name!", display_name="")
        )

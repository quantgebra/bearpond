from datetime import datetime, timezone

import pytest
from bearpond.server import auth_config
from bearpond.server import auth_services
from bearpond.server import auth_settings_record
from bearpond.server import auth_settings_service
from bearpond.server.permissions import actor
from bearpond.server.permissions import grant
from bearpond.server.permissions import grant_rule
from bearpond.server.permissions import grant_rule_record
from quantgebra.auth.core import auth_error
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record
from quantgebra.rbac import role_record
from quantgebra.rbac import role_service
from quantgebra.rbac import user_role_record
from sqlalchemy import orm

from . import auth_world


# ----------------------------------------------------------------------------------------------------------------------
def authenticate_actor(
    world: auth_world.AuthWorld, login_session: login_session_record.LoginSessionRecord
) -> actor.Actor:
    authenticated: login_session_record.LoginSessionRecord | None = world.auth.get_login_session_for_token(
        world.session, login_session.token
    )
    assert authenticated is not None
    return world.actor_of(authenticated)


# ----------------------------------------------------------------------------------------------------------------------
def test_01_a_user_in_no_role_may_do_nothing(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()

    login_session: login_session_record.LoginSessionRecord = world.make_user(administrator, "alice", [])
    alice: actor.Actor = authenticate_actor(world, login_session)

    assert alice.role_names == []
    assert not alice.can("read")
    assert not alice.can("write")
    assert not alice.can("admin")


# ----------------------------------------------------------------------------------------------------------------------
def test_02_the_rules_turn_the_roles_a_user_is_in_into_what_they_may_do(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()

    login_session: login_session_record.LoginSessionRecord = world.make_user(administrator, "alice", ["writers"])
    alice: actor.Actor = authenticate_actor(world, login_session)

    assert alice.role_names == ["writers"]
    assert alice.can("write")
    assert not alice.can("admin")


# ----------------------------------------------------------------------------------------------------------------------
def test_03_the_administrator_permission_covers_everything_for_every_subject(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()

    assert administrator.can("admin")
    assert administrator.can("write", "bearpond")
    assert administrator.can("read", "bullpen")


# ----------------------------------------------------------------------------------------------------------------------
def test_04_a_grant_can_be_limited_to_one_subject(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()
    world.roles.create_role(
        world.session, role_service.RoleInput(role_name="bearpond-team", description="")
    )
    rules: list[grant_rule.GrantRule] = [
        grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="admin")]),
        grant_rule.GrantRule(
            role_name="bearpond-team",
            grants=[grant.Grant(permission="write", subject="bearpond", subject_kind="repository")],
        ),
    ]
    world.settings.replace_rules(world.session, rules)
    login_session: login_session_record.LoginSessionRecord = world.make_user(
        administrator, "alice", ["bearpond-team"]
    )

    alice: actor.Actor = authenticate_actor(world, login_session)

    assert alice.can("write", "bearpond")
    assert not alice.can("write", "bullpen")
    assert alice.can("read", "bullpen")


# ----------------------------------------------------------------------------------------------------------------------
def test_05_a_change_of_roles_takes_effect_on_the_next_request(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()
    login_session: login_session_record.LoginSessionRecord = world.make_user(administrator, "alice", [])
    alice_user: user_record.UserRecord = login_session.get_user(world.session)
    assert alice_user is not None
    assert not authenticate_actor(world, login_session).can("write")

    roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
        world.session, ["writers"]
    )
    user_role_record.UserRoleRecord.set_user_roles(world.session, alice_user, roles)

    assert authenticate_actor(world, login_session).can("write")


# ----------------------------------------------------------------------------------------------------------------------
def test_06_role_names_are_validated(world: auth_world.AuthWorld) -> None:
    world.make_administrator()

    with pytest.raises(auth_error.AuthError) as invalid:
        world.roles.create_role(
            world.session, role_service.RoleInput(role_name="not a role!", description="")
        )

    assert invalid.value.kind == "invalid_request"


# ----------------------------------------------------------------------------------------------------------------------
def test_07_a_user_cannot_be_put_in_a_role_that_does_not_exist(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()
    login_session: login_session_record.LoginSessionRecord = world.make_user(administrator, "alice", [])
    alice_user: user_record.UserRecord = login_session.get_user(world.session)
    assert alice_user is not None

    with pytest.raises(auth_error.AuthError) as missing:
        role_record.RoleRecord.get_all_by_role_names_or_refuse(world.session, ["no-such-role"])

    assert missing.value.kind == "invalid_request"


# ----------------------------------------------------------------------------------------------------------------------
def test_08_disabling_a_user_ends_their_logins_and_stops_new_ones(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()
    acting_user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
        world.session, administrator.user_id
    )
    login_session: login_session_record.LoginSessionRecord = world.make_user(administrator, "alice", [])
    alice_user: user_record.UserRecord = login_session.get_user(world.session)
    assert alice_user is not None

    alice_user.disable(world.session, acting_user)

    assert world.auth.get_login_session_for_token(world.session, login_session.token) is None
    with pytest.raises(auth_error.AuthError):
        world.local.login(world.session, "alice", auth_world.STRONG_PASSWORD, "10.0.0.1")


# ----------------------------------------------------------------------------------------------------------------------
def test_09_an_administrator_cannot_disable_their_own_account(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()
    acting_user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
        world.session, administrator.user_id
    )

    with pytest.raises(auth_error.AuthError) as refused:
        acting_user.disable(world.session, acting_user)

    assert refused.value.kind == "invalid_request"


# ----------------------------------------------------------------------------------------------------------------------
def test_10_a_role_that_something_depends_on_cannot_be_removed(world: auth_world.AuthWorld) -> None:
    administrator: actor.Actor = world.make_administrator()
    world.make_user(administrator, "alice", ["writers"])

    with pytest.raises(auth_error.AuthError) as has_members:
        world.roles.remove_role(world.session, "writers")
    with pytest.raises(auth_error.AuthError) as is_administrators:
        world.roles.remove_role(world.session, "administrators")

    assert has_members.value.kind == "conflict"
    assert is_administrators.value.kind == "conflict"


# ----------------------------------------------------------------------------------------------------------------------
def test_11_rules_must_name_roles_and_permissions_that_exist(world: auth_world.AuthWorld) -> None:
    world.make_administrator()
    unknown_role: list[grant_rule.GrantRule] = [
        grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="admin")]),
        grant_rule.GrantRule(role_name="no-such-role", grants=[grant.Grant(permission="write")]),
    ]
    unknown_permission: list[grant_rule.GrantRule] = [
        grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="fly")]),
    ]
    wrong_subject_kind: list[grant_rule.GrantRule] = [
        grant_rule.GrantRule(
            role_name="administrators",
            grants=[grant.Grant(permission="admin", subject="bearpond", subject_kind="repository")],
        )
    ]

    with pytest.raises(auth_error.AuthError) as role_error:
        world.settings.replace_rules(world.session, unknown_role)
    with pytest.raises(auth_error.AuthError) as permission_error:
        world.settings.replace_rules(world.session, unknown_permission)
    with pytest.raises(auth_error.AuthError) as kind_error:
        world.settings.replace_rules(world.session, wrong_subject_kind)

    assert role_error.value.kind == "invalid_request"
    assert permission_error.value.kind == "invalid_request"
    assert kind_error.value.kind == "invalid_request"


# ----------------------------------------------------------------------------------------------------------------------
def test_12_settings_that_would_leave_nobody_able_to_administer_are_refused(world: auth_world.AuthWorld) -> None:
    world.make_administrator()
    no_administrators: list[grant_rule.GrantRule] = [
        grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="write")]),
    ]

    with pytest.raises(auth_error.AuthError) as rules_error:
        world.settings.replace_rules(world.session, no_administrators)
    with pytest.raises(auth_error.AuthError) as local_error:
        world.settings.update_settings(
            world.session, auth_config.StoredAuthSettings(session_duration_minutes=60, is_local_enabled=False)
        )

    assert "lock everyone out" in rules_error.value.message
    assert "lock everyone out" in local_error.value.message
    assert world.current_config.config.is_local_enabled


# ----------------------------------------------------------------------------------------------------------------------
def test_13_settings_an_administrator_changes_are_kept_for_the_next_start(
    world: auth_world.AuthWorld,
) -> None:
    world.make_administrator()
    world.settings.update_settings(
        world.session, auth_config.StoredAuthSettings(session_duration_minutes=30, is_local_enabled=True)
    )
    world.session.commit()

    restarted_config: auth_config.CurrentAuthConfig = auth_config.CurrentAuthConfig(auth_world.make_config())
    with orm.Session(world.engine, expire_on_commit=False) as restarted_session:
        restarted_services: auth_services.AuthServices = auth_services.AuthServices(
            restarted_session, restarted_config, world.throttle, world.providers
        )
        restarted_services.settings.load_stored_settings(restarted_session)
        restarted_minutes: int = restarted_services.config.session_duration_minutes

    assert restarted_minutes == 30
    assert world.config.session_duration_minutes == 480


# ----------------------------------------------------------------------------------------------------------------------
def test_14_a_stored_rule_for_a_permission_that_the_application_no_longer_has_is_reported(
    world: auth_world.AuthWorld,
) -> None:
    role_record.RoleRecord.ensure_exist(
        world.session, ["administrators", "pilots", "readers"], datetime.now(timezone.utc)
    )
    auth_settings_record.AuthSettingsRecord.save_stored_settings(
        world.session, auth_config.StoredAuthSettings(session_duration_minutes=480, is_local_enabled=True)
    )
    grant_rule_record.GrantRuleRecord.replace_all(
        world.session,
        [
            grant_rule.GrantRule(role_name="administrators", grants=[grant.Grant(permission="admin")]),
            grant_rule.GrantRule(role_name="pilots", grants=[grant.Grant(permission="fly")]),
            grant_rule.GrantRule(
                role_name="readers",
                grants=[grant.Grant(permission="admin", subject="alpha", subject_kind="repository")],
            ),
        ],
    )

    world.settings.load_stored_settings(world.session)
    dangling_grants: list[auth_settings_service.DanglingGrant] = world.settings.find_dangling_grants()

    assert [(each.role_name, each.grant.permission) for each in dangling_grants] == [
        ("pilots", "fly"),
        ("readers", "admin"),
    ]
    assert dangling_grants[0].problem == 'There is no permission "fly".'
    assert dangling_grants[1].problem == 'The permission "admin" cannot be limited to a repository.'


# ----------------------------------------------------------------------------------------------------------------------
def test_15_rules_that_agree_with_the_catalog_are_not_reported(world: auth_world.AuthWorld) -> None:
    assert world.settings.find_dangling_grants() == []

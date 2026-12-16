from typing import Generic, NamedTuple, TypeVar

from fastapi import Request
from quantgebra.auth.core import login_session_record
from quantgebra.auth.core import user_record

TActor = TypeVar("TActor")


# ======================================================================================================================
class UserAndActor(NamedTuple, Generic[TActor]):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user: user_record.UserRecord
    actor: TActor


# ======================================================================================================================
class UserLoginSessionAndActor(NamedTuple, Generic[TActor]):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user: user_record.UserRecord
    login_session: login_session_record.LoginSessionRecord
    actor: TActor


# ----------------------------------------------------------------------------------------------------------------------
def get_user_and_actor(request: Request) -> UserAndActor[TActor] | UserLoginSessionAndActor[TActor] | None:
    result: UserAndActor[TActor] | UserLoginSessionAndActor[TActor] | None = getattr(
        request.state, "user_and_actor", None
    )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def get_user_login_session_and_actor(request: Request) -> UserLoginSessionAndActor[TActor] | None:
    result: UserLoginSessionAndActor[TActor] | None = getattr(request.state, "user_login_session_and_actor", None)
    return result


# ----------------------------------------------------------------------------------------------------------------------
def attach_user_and_actor(request: Request, user_and_actor: UserAndActor[TActor] | None) -> None:
    request.state.user_and_actor = user_and_actor


# ----------------------------------------------------------------------------------------------------------------------
def attach_user_login_session_and_actor(
    request: Request, found: UserLoginSessionAndActor[TActor] | None
) -> None:
    request.state.user_login_session_and_actor = found
    request.state.user_and_actor = found

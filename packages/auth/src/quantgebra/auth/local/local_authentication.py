import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import orm

from ..core import auth_error
from ..core import auth_service
from ..core import login_session_record
from ..core import token_secrets
from ..core import user_record
from . import invite_record
from . import local_credential_record
from . import login_throttle
from . import password_hasher

_INVITE_HOURS: int = 7 * 24
_RESET_HOURS: int = 24
_FIRST_ADMINISTRATOR_USERNAME: str = "admin"


# ======================================================================================================================
class InviteLink(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    expires_datetime: datetime


# ======================================================================================================================
class InviteInfo(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    username: str
    display_name: str
    purpose: Literal["invite", "reset"]


# ======================================================================================================================
class InviteRequest(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    username: str
    display_name: str


# ======================================================================================================================
class UserAndInviteLink(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user: user_record.UserRecord
    link: InviteLink


# ======================================================================================================================
class FirstAdministratorOutcome(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    kind: Literal["not_needed", "link"]
    user: user_record.UserRecord | None = None
    link: InviteLink | None = None


# ======================================================================================================================
class LocalAuthentication:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, auth: auth_service.AuthService, throttle: login_throttle.LoginThrottle | None = None) -> None:
        self._auth: auth_service.AuthService = auth
        self._throttle: login_throttle.LoginThrottle = throttle or login_throttle.LoginThrottle()

    # ------------------------------------------------------------------------------------------------------------------
    def has_accounts(self, session: orm.Session) -> bool:
        count: int = user_record.UserRecord.count_active_by_issuer(session, auth_service.AuthService.LOCAL)
        result: bool = count > 0
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def login(
        self, session: orm.Session, username: str, password: str, address: str
    ) -> login_session_record.LoginSessionRecord:
        name: str = username.strip().lower()
        user_key: str = f"user:{name}"
        address_key: str = f"address:{address}"
        seconds_locked: int = max(
            self._throttle.get_seconds_locked(user_key), self._throttle.get_seconds_locked(address_key)
        )
        if seconds_locked > 0:
            minutes_locked: int = (seconds_locked + 59) // 60
            raise auth_error.AuthError("throttled", f"Too many attempts. Try again in {minutes_locked} minute(s).")

        user: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_username(
            session, auth_service.AuthService.LOCAL, name
        )
        credential: local_credential_record.LocalCredentialRecord | None = None
        if user is not None:
            credential = local_credential_record.LocalCredentialRecord.get_by_user_id(session, user.user_id)
        password_hash: str | None = credential.password_hash if credential is not None else None
        does_match: bool = password_hasher.PasswordHasher.is_password_correct(password_hash, password)
        if user is None or not does_match or user.is_disabled:
            self._throttle.record_failure(user_key)
            self._throttle.record_failure(address_key)
            raise auth_error.AuthError("invalid_credentials", "The user name or the password is not right.")

        self._throttle.record_success(user_key)
        result: login_session_record.LoginSessionRecord = self._auth.create_login_session(
            session, user, auth_service.AuthService.LOCAL, []
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def invite(
        self, session: orm.Session, creator: user_record.UserRecord | None, request: InviteRequest
    ) -> UserAndInviteLink:
        username: str = user_record.UserRecord.sanitize_username(request.username)
        existing: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_username(
            session, auth_service.AuthService.LOCAL, username
        )
        if existing is not None:
            raise auth_error.AuthError("invalid_request", f'There is already an account named "{username}".')
        user: user_record.UserRecord = self._save_new_local_user(session, username, request.display_name)
        creator_id: str = creator.user_id if creator is not None else "command"
        result: UserAndInviteLink = UserAndInviteLink(
            user=user, link=self._create_link(session, user, creator_id, "invite")
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def ensure_first_administrator(self, session: orm.Session) -> FirstAdministratorOutcome:
        result: FirstAdministratorOutcome = FirstAdministratorOutcome(kind="not_needed")
        user_count: int = user_record.UserRecord.count_all(session)
        pending_user: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_username(
            session, auth_service.AuthService.LOCAL, _FIRST_ADMINISTRATOR_USERNAME
        )
        has_password: bool = False
        if pending_user is not None:
            has_password = (
                local_credential_record.LocalCredentialRecord.get_by_user_id(session, pending_user.user_id) is not None
            )
        is_waiting: bool = user_count == 1 and pending_user is not None and not has_password
        if user_count == 0:
            request: InviteRequest = InviteRequest(
                username=_FIRST_ADMINISTRATOR_USERNAME, display_name="Administrator"
            )
            user_and_link: UserAndInviteLink = self.invite(session, None, request)
            result = FirstAdministratorOutcome(kind="link", user=user_and_link.user, link=user_and_link.link)
        elif is_waiting and pending_user is not None:
            link: InviteLink = self._create_link(session, pending_user, "command", "reset")
            result = FirstAdministratorOutcome(kind="link", user=pending_user, link=link)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def reset_link(
        self, session: orm.Session, creator: user_record.UserRecord | None, user_id: str
    ) -> InviteLink:
        user: user_record.UserRecord | None = user_record.UserRecord.get_by_user_id(session, user_id)
        if user is None or user.issuer != auth_service.AuthService.LOCAL:
            raise auth_error.AuthError("invalid_request", "Only accounts of this server have passwords to reset.")
        creator_id: str = creator.user_id if creator is not None else "command"
        result: InviteLink = self._create_link(session, user, creator_id, "reset")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_invite_info(self, session: orm.Session, token: str) -> InviteInfo | None:
        opened: OpenInvite | None = self._find_open_invite(session, token)
        result: InviteInfo | None = None
        if opened is not None:
            result = InviteInfo(
                username=opened.user.username, display_name=opened.user.display_name, purpose=opened.invite.purpose
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def accept_invite(
        self, session: orm.Session, token: str, password: str
    ) -> login_session_record.LoginSessionRecord:
        opened: OpenInvite | None = self._find_open_invite(session, token)
        if opened is None:
            raise auth_error.AuthError("invalid_invite", "This link has been used, has expired, or is not right.")
        problem: str | None = password_hasher.PasswordHasher.find_problem_with(password, opened.user.username)
        if problem is not None:
            raise auth_error.AuthError("weak_password", problem)

        now_datetime: datetime = datetime.now(timezone.utc)
        opened.invite.used_datetime = now_datetime
        local_credential_record.LocalCredentialRecord.set_password(
            session,
            opened.user.user_id,
            password_hasher.PasswordHasher.hash_password(password),
            now_datetime,
        )
        opened.invite.save(session)
        login_session_record.LoginSessionRecord.delete_by_user_id_keeping(session, opened.user.user_id, None)
        result: login_session_record.LoginSessionRecord = self._auth.create_login_session(
            session, opened.user, auth_service.AuthService.LOCAL, []
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def change_password(
        self,
        session: orm.Session,
        login_session: login_session_record.LoginSessionRecord,
        current_password: str,
        new_password: str,
    ) -> None:
        user: user_record.UserRecord | None = user_record.UserRecord.get_by_user_id(session, login_session.user_id)
        if user is None or user.issuer != auth_service.AuthService.LOCAL:
            raise auth_error.AuthError("invalid_request", "Only accounts of this server have a password to change.")
        credential: local_credential_record.LocalCredentialRecord | None = (
            local_credential_record.LocalCredentialRecord.get_by_user_id(session, user.user_id)
        )
        current_hash: str | None = credential.password_hash if credential is not None else None
        if not password_hasher.PasswordHasher.is_password_correct(current_hash, current_password):
            raise auth_error.AuthError("invalid_credentials", "The present password is not right.")
        problem: str | None = password_hasher.PasswordHasher.find_problem_with(new_password, user.username)
        if problem is not None:
            raise auth_error.AuthError("weak_password", problem)
        local_credential_record.LocalCredentialRecord.set_password(
            session,
            user.user_id,
            password_hasher.PasswordHasher.hash_password(new_password),
            datetime.now(timezone.utc),
        )
        login_session_record.LoginSessionRecord.delete_by_user_id_keeping(
            session, user.user_id, login_session.token_hash
        )

    # ------------------------------------------------------------------------------------------------------------------
    def find_user_id(self, session: orm.Session, username: str) -> str | None:
        user: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_username(
            session, auth_service.AuthService.LOCAL, username.strip().lower()
        )
        result: str | None = user.user_id if user is not None else None
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def find_user_ids_with_passwords(self, session: orm.Session, user_ids: list[str]) -> set[str]:
        return local_credential_record.LocalCredentialRecord.get_user_ids_with_passwords(session, user_ids)

    # ------------------------------------------------------------------------------------------------------------------
    def _save_new_local_user(
        self, session: orm.Session, username: str, display_name: str
    ) -> user_record.UserRecord:
        user_id: str = uuid.uuid4().hex
        result: user_record.UserRecord = user_record.UserRecord(
            user_id=user_id,
            issuer=auth_service.AuthService.LOCAL,
            subject=user_id,
            username=username,
            display_name=display_name.strip() or username,
            email=None,
            is_disabled=False,
            created_datetime=datetime.now(timezone.utc),
        )
        result.save(session)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _create_link(
        self, session: orm.Session, user: user_record.UserRecord, creator_id: str, purpose: Literal["invite", "reset"]
    ) -> InviteLink:
        token: str = token_secrets.new_token()
        hours: int = _INVITE_HOURS
        if purpose == "reset":
            hours = _RESET_HOURS
        now_datetime: datetime = datetime.now(timezone.utc)
        expires_datetime: datetime = now_datetime + timedelta(hours=hours)
        invite: invite_record.InviteRecord = invite_record.InviteRecord(
            token_hash=token_secrets.hash_token(token),
            user_id=user.user_id,
            purpose=purpose,
            created_by=creator_id,
            created_datetime=now_datetime,
            expires_datetime=expires_datetime,
        )
        invite.save(session)
        result: InviteLink = InviteLink(path=f"/invite/{token}", expires_datetime=expires_datetime)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _find_open_invite(self, session: orm.Session, token: str) -> "OpenInvite | None":
        invite: invite_record.InviteRecord | None = invite_record.InviteRecord.get_by_token_hash(
            session, token_secrets.hash_token(token)
        )
        result: OpenInvite | None = None
        if invite is not None:
            if invite.used_datetime is None:
                if invite.expires_datetime > datetime.now(timezone.utc):
                    user: user_record.UserRecord | None = user_record.UserRecord.get_by_user_id(session, invite.user_id)
                    if user is not None:
                        if not user.is_disabled:
                            result = OpenInvite(invite=invite, user=user)
        return result


# ======================================================================================================================
class OpenInvite(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    invite: invite_record.InviteRecord
    user: user_record.UserRecord

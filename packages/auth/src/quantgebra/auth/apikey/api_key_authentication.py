import re
import uuid
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict
from sqlalchemy import orm

from ..core import auth_error
from ..core import token_secrets
from ..core import user_record
from . import api_key_record

_NAME_LENGTH: int = 64
_MAXIMUM_DAYS: int = 3650
_SHOWN_CHARACTERS: int = 5
_NOTE_USE_MINUTES: int = 5
_CONTROL_CHARACTERS_REGEXP: re.Pattern[str] = re.compile(r"[\x00-\x1f\x7f]")


# ======================================================================================================================
class ApiKeyRequest(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    key_name: str
    expires_in_days: int | None


# ======================================================================================================================
class NewApiKey(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    token: str
    key: api_key_record.ApiKeyRecord


# ======================================================================================================================
class ApiKeyAuthentication:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def check_key_name(key_name: str) -> str:
        result: str = key_name.strip()
        has_control_characters: bool = _CONTROL_CHARACTERS_REGEXP.search(result) is not None
        is_length_right: bool = 1 <= len(result) <= _NAME_LENGTH
        if not is_length_right or has_control_characters:
            raise auth_error.AuthError(
                "invalid_request", f"A key needs a name of 1 to {_NAME_LENGTH} characters, without control characters."
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def compute_expires_datetime(expires_in_days: int | None, now_datetime: datetime) -> datetime | None:
        result: datetime | None = None
        if expires_in_days is not None:
            if isinstance(expires_in_days, int):
                if 1 <= expires_in_days <= _MAXIMUM_DAYS:
                    result = now_datetime + timedelta(days=expires_in_days)
                else:
                    raise auth_error.AuthError(
                        "invalid_request", f"A key lasts 1 to {_MAXIMUM_DAYS} days, or does not expire."
                    )
            else:
                raise auth_error.AuthError(
                    "invalid_request", f"A key lasts 1 to {_MAXIMUM_DAYS} days, or does not expire."
                )
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, prefix: str) -> None:
        self.prefix: str = prefix

    # ------------------------------------------------------------------------------------------------------------------
    def create(
        self,
        session: orm.Session,
        acting_user: user_record.UserRecord,
        owner: user_record.UserRecord,
        request: ApiKeyRequest,
    ) -> NewApiKey:
        is_own: bool = owner.user_id == acting_user.user_id
        is_service_account: bool = owner.issuer == user_record.UserRecord.SERVICE_ISSUER
        if not is_own and not is_service_account:
            raise auth_error.AuthError("forbidden", "A key is made for yourself, or for a service account.")
        if owner.is_disabled:
            raise auth_error.AuthError("invalid_request", "The account is disabled, so a key for it would not work.")

        key_name: str = ApiKeyAuthentication.check_key_name(request.key_name)
        now_datetime: datetime = datetime.now(timezone.utc)
        token: str = self.prefix + token_secrets.new_token()
        key: api_key_record.ApiKeyRecord = api_key_record.ApiKeyRecord(
            key_id=uuid.uuid4().hex,
            token_hash=token_secrets.hash_token(token),
            prefix=token[: len(self.prefix) + _SHOWN_CHARACTERS],
            key_name=key_name,
            user_id=owner.user_id,
            created_by_user_id=acting_user.user_id,
            created_datetime=now_datetime,
            expires_datetime=ApiKeyAuthentication.compute_expires_datetime(request.expires_in_days, now_datetime),
            last_used_datetime=None,
        )
        key.save(session)
        result: NewApiKey = NewApiKey(token=token, key=key)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def authenticate(self, session: orm.Session, token: str) -> user_record.UserRecord | None:
        result: user_record.UserRecord | None = None
        key: api_key_record.ApiKeyRecord | None = None
        now_datetime: datetime = datetime.now(timezone.utc)
        if token.startswith(self.prefix):
            key = api_key_record.ApiKeyRecord.get_by_token_hash(session, token_secrets.hash_token(token))
        if key is not None:
            if not key.is_expired(now_datetime):
                user: user_record.UserRecord | None = user_record.UserRecord.get_by_user_id(session, key.user_id)
                if user is not None:
                    if not user.is_disabled:
                        self._note_use(key, now_datetime)
                        result = user
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _note_use(self, key: api_key_record.ApiKeyRecord, now_datetime: datetime) -> None:
        last_used_datetime: datetime | None = key.last_used_datetime
        wait: timedelta = timedelta(minutes=_NOTE_USE_MINUTES)
        is_first_use: bool = last_used_datetime is None
        has_waited: bool = last_used_datetime is not None and now_datetime - last_used_datetime >= wait
        if is_first_use or has_waited:
            key.last_used_datetime = now_datetime

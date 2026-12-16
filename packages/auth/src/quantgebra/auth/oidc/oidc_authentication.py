import uuid
from datetime import datetime, timezone

from sqlalchemy import orm

from ..core import auth_error
from ..core import auth_service
from ..core import login_session_record
from ..core import provider_group_record
from ..core import user_record
from . import external_identity
from . import oidc_provider_settings


# ======================================================================================================================
class OidcAuthentication:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, auth: auth_service.AuthService) -> None:
        self._auth: auth_service.AuthService = auth

    # ------------------------------------------------------------------------------------------------------------------
    def login(
        self,
        session: orm.Session,
        provider: oidc_provider_settings.OidcProviderSettings,
        identity: external_identity.ExternalIdentity,
    ) -> login_session_record.LoginSessionRecord:
        user: user_record.UserRecord | None = user_record.UserRecord.get_by_issuer_and_subject(
            session, identity.issuer, identity.subject
        )
        if user is None:
            user = user_record.UserRecord(
                user_id=uuid.uuid4().hex,
                issuer=identity.issuer,
                subject=identity.subject,
                username=identity.username,
                display_name=identity.display_name,
                email=identity.email,
                is_disabled=False,
                created_datetime=datetime.now(timezone.utc),
            )
            user.save(session)
        else:
            user.username = identity.username
            user.display_name = identity.display_name
            user.email = identity.email
        if user.is_disabled:
            raise auth_error.AuthError("disabled", "This account has been disabled.")

        provider_group_names: list[str] = provider_group_record.ProviderGroupRecord.sanitize_group_name_lengths(
            identity.provider_group_names
        )
        provider_group_record.ProviderGroupRecord.record_seen(
            session, provider.provider_id, provider_group_names, datetime.now(timezone.utc)
        )
        result: login_session_record.LoginSessionRecord = self._auth.create_login_session(
            session, user, provider.provider_id, provider_group_names
        )
        return result

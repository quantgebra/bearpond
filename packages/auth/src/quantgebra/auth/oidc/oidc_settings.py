from pydantic import BaseModel
from sqlalchemy import orm

from ..core import auth_error
from ..core import auth_service
from . import oidc_provider
from . import oidc_provider_record
from . import oidc_provider_settings
from . import oidc_providers


# ======================================================================================================================
class ProviderCheck(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    has_worked: bool
    message: str


# ======================================================================================================================
class OidcSettings:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, providers: oidc_providers.OidcProviders) -> None:
        self._providers: oidc_providers.OidcProviders = providers

    # ------------------------------------------------------------------------------------------------------------------
    def add_provider(
        self, session: orm.Session, settings: oidc_provider_settings.OidcProviderSettings, secret: str
    ) -> None:
        reserved_names: set[str] = {
            auth_service.AuthService.LOCAL,
            auth_service.AuthService.SERVICE,
            auth_service.AuthService.API_KEY,
        }
        if settings.provider_name in reserved_names:
            raise auth_error.AuthError(
                "invalid_request", f'"{settings.provider_name}" is not a name a provider can have.'
            )
        existing: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(session, settings.provider_name)
        )
        if existing is not None:
            raise auth_error.AuthError(
                "invalid_request", f'There is already a provider named "{settings.provider_name}".'
            )
        if secret.strip() == "":
            raise auth_error.AuthError("invalid_request", "Enter the client secret of the provider.")
        oidc_provider_record.OidcProviderRecord.save_settings(session, settings, secret.strip())
        self._providers.forget_provider(settings.provider_name)

    # ------------------------------------------------------------------------------------------------------------------
    def update_provider(
        self, session: orm.Session, settings: oidc_provider_settings.OidcProviderSettings, secret: str | None
    ) -> None:
        existing: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(session, settings.provider_name)
        )
        if existing is None:
            raise auth_error.AuthError("invalid_request", "There is no such provider.")
        oidc_provider_record.OidcProviderRecord.save_settings(session, settings, secret)
        self._providers.forget_provider(settings.provider_name)

    # ------------------------------------------------------------------------------------------------------------------
    def remove_provider(self, session: orm.Session, provider_name: str) -> None:
        provider: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(session, provider_name)
        )
        if provider is None:
            raise auth_error.AuthError("invalid_request", "There is no such provider.")
        provider.delete(session)
        self._providers.forget_provider(provider_name)

    # ------------------------------------------------------------------------------------------------------------------
    def check_provider(self, session: orm.Session, provider_name: str) -> ProviderCheck:
        provider: oidc_provider.OidcProvider | None = self._providers.find_provider(session, provider_name)
        if provider is None:
            raise auth_error.AuthError("invalid_request", "There is no such provider.")
        result: ProviderCheck = ProviderCheck(has_worked=True, message="The provider can be used.")
        try:
            provider.check()
        except (oidc_provider.OidcLoginError, auth_error.AuthError) as error:
            result = ProviderCheck(has_worked=False, message=str(error))
        return result

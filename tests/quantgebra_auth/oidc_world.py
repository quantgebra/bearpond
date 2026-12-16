from pathlib import Path

import sqlalchemy
from bearpond.server.permissions import actor
from quantgebra.auth.core import login_session_record
from quantgebra.auth.oidc import external_identity
from quantgebra.auth.oidc import oidc_authentication
from quantgebra.auth.oidc import oidc_provider
from quantgebra.auth.oidc import oidc_provider_settings
from quantgebra.auth.oidc import oidc_providers
from quantgebra.auth.oidc import oidc_settings

from . import auth_world
from . import fake_oidc_provider

REDIRECT_URI: str = f"{auth_world.BASE_URL}/auth/oidc/idp/callback"


# ----------------------------------------------------------------------------------------------------------------------
def make_provider_settings() -> oidc_provider_settings.OidcProviderSettings:
    return oidc_provider_settings.OidcProviderSettings(
        provider_name="idp",
        label="Our identity provider",
        issuer=fake_oidc_provider.ISSUER,
        client_id=fake_oidc_provider.CLIENT_ID,
    )


# ======================================================================================================================
class OidcWorld(auth_world.AuthWorld):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, engine: sqlalchemy.Engine, secrets_directory: Path) -> None:
        self.fake_provider: fake_oidc_provider.FakeOidcProvider = fake_oidc_provider.FakeOidcProvider()
        super().__init__(engine, secrets_directory, None, self.fake_provider.transport)
        self.oidc_providers: oidc_providers.OidcProviders = self.services.providers
        self.oidc_settings: oidc_settings.OidcSettings = self.services.oidc_settings
        self.oidc: oidc_authentication.OidcAuthentication = self.services.oidc

    # ------------------------------------------------------------------------------------------------------------------
    def add_provider(self) -> actor.Actor:
        administrator: actor.Actor = self.make_administrator()
        self.oidc_settings.add_provider(
            self.session, make_provider_settings(), fake_oidc_provider.CLIENT_SECRET
        )
        return administrator

    # ------------------------------------------------------------------------------------------------------------------
    def find_provider(self) -> oidc_provider.OidcProvider:
        provider: oidc_provider.OidcProvider | None = self.oidc_providers.find_provider(self.session, "idp")
        assert provider is not None
        return provider

    # ------------------------------------------------------------------------------------------------------------------
    def log_in_through_provider(self, claims: dict[str, object]) -> login_session_record.LoginSessionRecord:
        provider: oidc_provider.OidcProvider = self.find_provider()
        start: oidc_provider.LoginStart = provider.begin(REDIRECT_URI)
        callback_url: str = self.fake_provider.approve(start.url, claims)
        identity: external_identity.ExternalIdentity = provider.finish(callback_url, start.pending)
        result: login_session_record.LoginSessionRecord = self.oidc.login(self.session, provider.settings, identity)
        return result

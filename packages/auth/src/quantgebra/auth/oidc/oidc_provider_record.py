import uuid

import sqlalchemy
from sqlalchemy import orm

from ..core import base
from ..core import provider_group_record
from . import oidc_provider_settings
from . import pending_login_record


# ======================================================================================================================
class OidcProviderRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "oidc_providers"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def from_settings(
        settings: oidc_provider_settings.OidcProviderSettings, client_secret: str | None = None
    ) -> "OidcProviderRecord":
        result: OidcProviderRecord = OidcProviderRecord(
            provider_id=uuid.uuid4().hex,
            provider_name=settings.provider_name,
            client_secret=client_secret,
        )
        result.update_from_settings(settings)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_provider_name(session: orm.Session, provider_name: str) -> "OidcProviderRecord | None":
        statement: sqlalchemy.Select = sqlalchemy.select(OidcProviderRecord).where(
            OidcProviderRecord.provider_name == provider_name
        )
        return session.scalars(statement).first()

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_provider_id(session: orm.Session, provider_id: str) -> "OidcProviderRecord | None":
        return session.get(OidcProviderRecord, provider_id)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all(session: orm.Session) -> "list[OidcProviderRecord]":
        statement: sqlalchemy.Select = sqlalchemy.select(OidcProviderRecord).order_by(OidcProviderRecord.provider_name)
        return list(session.scalars(statement))

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_settings_by_provider_name(
        session: orm.Session, provider_name: str
    ) -> oidc_provider_settings.OidcProviderSettings | None:
        record: OidcProviderRecord | None = OidcProviderRecord.get_by_provider_name(session, provider_name)
        result: oidc_provider_settings.OidcProviderSettings | None = None
        if record is not None:
            result = record.to_settings()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_all_settings(session: orm.Session) -> list[oidc_provider_settings.OidcProviderSettings]:
        result: list[oidc_provider_settings.OidcProviderSettings] = []
        for record in OidcProviderRecord.get_all(session):
            result.append(record.to_settings())
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def save_settings(
        session: orm.Session, settings: oidc_provider_settings.OidcProviderSettings, client_secret: str | None = None
    ) -> OidcProviderRecord:
        record: OidcProviderRecord | None = OidcProviderRecord.get_by_provider_name(session, settings.provider_name)
        if record is None:
            record = OidcProviderRecord.from_settings(settings, client_secret)
            session.add(record)
        else:
            record.update_from_settings(settings)
            if client_secret is not None and client_secret.strip() != "":
                record.client_secret = client_secret.strip()
        session.flush()
        return record

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_id: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    provider_name: orm.Mapped[str] = orm.mapped_column(unique=True)
    label: orm.Mapped[str]
    issuer: orm.Mapped[str]
    client_id: orm.Mapped[str]
    client_secret: orm.Mapped[str | None] = orm.mapped_column(sqlalchemy.Text)
    scopes: orm.Mapped[list[str]] = orm.mapped_column(sqlalchemy.JSON)
    authorize_parameters: orm.Mapped[dict[str, str]] = orm.mapped_column(sqlalchemy.JSON)
    groups_claim: orm.Mapped[str]
    username_claim: orm.Mapped[str]
    name_claim: orm.Mapped[str]
    email_claim: orm.Mapped[str]
    logout: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(16))
    is_insecure_http_allowed: orm.Mapped[bool]

    # ------------------------------------------------------------------------------------------------------------------
    def to_settings(self) -> oidc_provider_settings.OidcProviderSettings:
        result: oidc_provider_settings.OidcProviderSettings = oidc_provider_settings.OidcProviderSettings(
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            label=self.label,
            issuer=self.issuer,
            client_id=self.client_id,
            client_secret=self.client_secret,
            scopes=list(self.scopes),
            authorize_parameters=dict(self.authorize_parameters),
            groups_claim=self.groups_claim,
            username_claim=self.username_claim,
            name_claim=self.name_claim,
            email_claim=self.email_claim,
            logout=self.logout,  # type: ignore[arg-type]
            is_insecure_http_allowed=self.is_insecure_http_allowed,
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def update_from_settings(self, settings: oidc_provider_settings.OidcProviderSettings) -> None:
        self.label = settings.label
        self.issuer = settings.issuer
        self.client_id = settings.client_id
        self.scopes = list(settings.scopes)
        self.authorize_parameters = dict(settings.authorize_parameters)
        self.groups_claim = settings.groups_claim
        self.username_claim = settings.username_claim
        self.name_claim = settings.name_claim
        self.email_claim = settings.email_claim
        self.logout = settings.logout
        self.is_insecure_http_allowed = settings.is_insecure_http_allowed

    # ------------------------------------------------------------------------------------------------------------------
    def has_secret(self) -> bool:
        result: bool = self.client_secret is not None and self.client_secret != ""
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def delete(self, session: orm.Session) -> None:
        pending_login_record.PendingLoginRecord.delete_by_provider_id(session, self.provider_id)
        provider_group_record.ProviderGroupRecord.delete_by_provider_id(session, self.provider_id)
        session.delete(self)

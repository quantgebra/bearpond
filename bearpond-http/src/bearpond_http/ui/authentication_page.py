from collections.abc import Callable
from typing import Literal
from urllib.parse import quote

import pydantic
from barnowl_auth.core import auth_error
from barnowl_auth.core import auth_service
from barnowl_auth.core import user_record
from barnowl_auth.oidc import oidc_provider
from barnowl_auth.oidc import oidc_provider_record
from barnowl_auth.oidc import oidc_provider_settings
from barnowl_auth.oidc import oidc_settings
from barnowl_rbac import role_mapping_record
from barnowl_rbac import role_record
from barnowl_rbac import user_role_record
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_config
from bearpond_server import auth_services
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource

AUTHENTICATION_PATH: str = "/admin/auth"
_LEGACY_ACCESS_PATH: str = "/admin/access"
_LOGOUT_LABELS: dict[str, str] = {
    "none": "No",
    "standard": "Yes, the standard way",
    "auth0": "Yes, the way of Auth0",
}


# ======================================================================================================================
class ProviderView(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    settings: oidc_provider_settings.OidcProviderSettings
    is_secret_present: bool


# ======================================================================================================================
class ProviderRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    label: str
    issuer: str
    client_id: str
    is_secret_present: bool
    edit_href: str
    inspect_href: str
    action_path: str
    last_error_detail: str | None = None
    last_error_at: str | None = None


# ======================================================================================================================
class AuthenticationModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    mode: str
    base_url: str
    session_duration_minutes: int
    is_local_enabled: bool
    local_admin_count: int
    oidc_admin_mapping_count: int
    total_oidc_mapping_count: int
    unmapped_provider_group_count: int
    provider_rows: list[ProviderRow]
    csrf_token: str
    notice_message: str | None
    error_message: str | None


# ======================================================================================================================
class LogoutOption(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    value: str
    label: str
    is_selected: bool


# ======================================================================================================================
class ProviderFormModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    is_new: bool
    action_path: str
    callback_url: str
    provider_name: str
    label: str
    issuer: str
    client_id: str
    scopes_text: str
    authorize_parameters_text: str
    groups_claim: str
    username_claim: str
    name_claim: str
    email_claim: str
    logout: str
    logout_options: list[LogoutOption] = []
    is_insecure_http_allowed: bool
    is_secret_present: bool
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class AuthenticationPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_provider_form(
        settings: oidc_provider_settings.OidcProviderSettings | None,
        is_secret_present: bool,
        csrf_token: str,
        error_message: str | None,
    ) -> ProviderFormModel:
        # build a provider form from stored settings or default claim names for a brand-new provider
        shown: oidc_provider_settings.OidcProviderSettings = settings or oidc_provider_settings.OidcProviderSettings(
            provider_name="new", label="", issuer="https://", client_id=""
        )
        parameter_lines: list[str] = []
        for parameter_name, parameter_value in shown.authorize_parameters.items():
            parameter_lines.append(f"{parameter_name}={parameter_value}")
        action_path: str = (
            f"{AUTHENTICATION_PATH}/providers" if settings is None else make_provider_path(shown.provider_name)
        )
        return ProviderFormModel(
            is_new=settings is None,
            action_path=action_path,
            callback_url="",
            provider_name="" if settings is None else shown.provider_name,
            label=shown.label,
            issuer="" if settings is None else shown.issuer,
            client_id=shown.client_id,
            scopes_text=" ".join(shown.scopes),
            authorize_parameters_text="\n".join(parameter_lines),
            groups_claim=shown.groups_claim,
            username_claim=shown.username_claim,
            name_claim=shown.name_claim,
            email_claim=shown.email_claim,
            logout=shown.logout,
            is_insecure_http_allowed=shown.is_insecure_http_allowed,
            is_secret_present=is_secret_present,
            csrf_token=csrf_token,
            error_message=error_message,
        )

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def parse_provider_form(form: ProviderFormModel) -> oidc_provider_settings.OidcProviderSettings:
        # parse and validate submitted OIDC provider form fields into OidcProviderSettings
        authorize_parameters: dict[str, str] = {}
        for line in form.authorize_parameters_text.splitlines():
            if line.strip():
                if "=" in line:
                    parameter_name: str = line.split("=", 1)[0].strip()
                    authorize_parameters[parameter_name] = line.split("=", 1)[1].strip()
                else:
                    raise auth_error.AuthError("invalid_request", f'"{line.strip()}" is not name=value.')

        logout: Literal["none", "standard", "auth0"] = "none"
        if form.logout == "standard":
            logout = "standard"
        elif form.logout == "auth0":
            logout = "auth0"

        try:
            settings: oidc_provider_settings.OidcProviderSettings = oidc_provider_settings.OidcProviderSettings(
                provider_name=form.provider_name.strip(),
                label=form.label.strip(),
                issuer=form.issuer.strip(),
                client_id=form.client_id.strip(),
                scopes=form.scopes_text.split(),
                authorize_parameters=authorize_parameters,
                groups_claim=form.groups_claim.strip(),
                username_claim=form.username_claim.strip(),
                name_claim=form.name_claim.strip(),
                email_claim=form.email_claim.strip(),
                logout=logout,
                is_insecure_http_allowed=form.is_insecure_http_allowed,
            )
        except pydantic.ValidationError as error:
            messages: list[str] = []
            for problem in error.errors():
                messages.append(str(problem["msg"]).removeprefix("Value error, "))
            raise auth_error.AuthError("invalid_request", "; ".join(messages).capitalize() + ".") from error
        return settings

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(AUTHENTICATION_PATH, self.show_authentication, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(_LEGACY_ACCESS_PATH, self.redirect_legacy_access, methods=["GET"])
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/settings", self.update_settings, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/providers/new",
            self.show_new_provider,
            methods=["GET"],
            response_class=HTMLResponse,
        )
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/providers", self.add_provider, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/providers/{{provider_name}}",
            self.show_provider,
            methods=["GET"],
            response_class=HTMLResponse,
        )
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/providers/{{provider_name}}",
            self.update_provider,
            methods=["POST"],
            response_class=HTMLResponse,
        )
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/providers/{{provider_name}}/check",
            self.check_provider,
            methods=["POST"],
            response_class=HTMLResponse,
        )
        router.add_api_route(
            f"{AUTHENTICATION_PATH}/providers/{{provider_name}}/delete",
            self.remove_provider,
            methods=["POST"],
            response_class=HTMLResponse,
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_authentication(
        self,
        request: Request,
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_authentication(services, found, None, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def redirect_legacy_access(self) -> Response:
        return RedirectResponse(AUTHENTICATION_PATH, status_code=HTTP_303_SEE_OTHER)

    # ------------------------------------------------------------------------------------------------------------------
    def update_settings(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        session_duration_minutes: int = Form(480),
        is_local_enabled: bool = Form(False),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        # update session duration and local sign-in, refusing any change that would leave nobody able to administer
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        settings: auth_config.StoredAuthSettings = auth_config.StoredAuthSettings(
            session_duration_minutes=session_duration_minutes, is_local_enabled=is_local_enabled
        )
        return self._run_then_show_authentication(
            services, found, lambda: services.settings.update_settings(services.session, settings)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_provider(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        form: ProviderFormModel = AuthenticationPage.make_provider_form(None, False, self._get_csrf_token(found), None)
        return self._send_provider_form(services, found, form, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def add_provider(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        provider_name: str = Form(""),
        label: str = Form(""),
        issuer: str = Form(""),
        client_id: str = Form(""),
        secret: str = Form(""),
        scopes_text: str = Form(""),
        authorize_parameters_text: str = Form(""),
        groups_claim: str = Form(""),
        username_claim: str = Form(""),
        name_claim: str = Form(""),
        email_claim: str = Form(""),
        logout: str = Form("none"),
        is_insecure_http_allowed: bool = Form(False),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        form: ProviderFormModel = ProviderFormModel(
            is_new=True,
            action_path=f"{AUTHENTICATION_PATH}/providers",
            callback_url="",
            provider_name=provider_name,
            label=label,
            issuer=issuer,
            client_id=client_id,
            scopes_text=scopes_text,
            authorize_parameters_text=authorize_parameters_text,
            groups_claim=groups_claim,
            username_claim=username_claim,
            name_claim=name_claim,
            email_claim=email_claim,
            logout=logout,
            is_insecure_http_allowed=is_insecure_http_allowed,
            is_secret_present=False,
            csrf_token=csrf_token,
            error_message=None,
        )
        return self._save_provider(services, found, form, secret)

    # ------------------------------------------------------------------------------------------------------------------
    def show_provider(
        self,
        request: Request,
        provider_name: str,
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        view: ProviderView = self._require_provider_view(services, provider_name)
        form: ProviderFormModel = AuthenticationPage.make_provider_form(
            view.settings, view.is_secret_present, self._get_csrf_token(found), None
        )
        return self._send_provider_form(services, found, form, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def update_provider(
        self,
        request: Request,
        provider_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        label: str = Form(""),
        issuer: str = Form(""),
        client_id: str = Form(""),
        secret: str = Form(""),
        scopes_text: str = Form(""),
        authorize_parameters_text: str = Form(""),
        groups_claim: str = Form(""),
        username_claim: str = Form(""),
        name_claim: str = Form(""),
        email_claim: str = Form(""),
        logout: str = Form("none"),
        is_insecure_http_allowed: bool = Form(False),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        # update an existing provider, keeping its stored secret when the secret input is left blank
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        view: ProviderView = self._require_provider_view(services, provider_name)
        form: ProviderFormModel = ProviderFormModel(
            is_new=False,
            action_path=make_provider_path(provider_name),
            callback_url="",
            provider_name=provider_name,
            label=label,
            issuer=issuer,
            client_id=client_id,
            scopes_text=scopes_text,
            authorize_parameters_text=authorize_parameters_text,
            groups_claim=groups_claim,
            username_claim=username_claim,
            name_claim=name_claim,
            email_claim=email_claim,
            logout=logout,
            is_insecure_http_allowed=is_insecure_http_allowed,
            is_secret_present=view.is_secret_present,
            csrf_token=csrf_token,
            error_message=None,
        )
        return self._save_provider(services, found, form, secret)

    # ------------------------------------------------------------------------------------------------------------------
    def check_provider(
        self,
        request: Request,
        provider_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        # verify discovery and signing keys for the provider and report any problem directly on the Authentication page
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        response: Response
        try:
            check: oidc_settings.ProviderCheck = services.oidc_settings.check_provider(services.session, provider_name)
            if check.has_worked:
                response = self._send_authentication(
                    services, found, f"{provider_name}: {check.message}", None, 200
                )
            else:
                error_message: str = f"{provider_name} could not be used: {check.message}"
                response = self._send_authentication(services, found, None, error_message, 400)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_authentication(
                services, found, None, error.message, page_resource.get_status_code(error)
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def remove_provider(
        self,
        request: Request,
        provider_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_authentication(
            services, found, lambda: self._remove_provider(services, provider_name)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def _send_authentication(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        notice_message: str | None,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        config: auth_config.AuthConfig = services.config
        providers: list[ProviderView] = self._list_providers(services)

        # build rows for configured OIDC providers with any recent in-memory login error
        provider_rows: list[ProviderRow] = []
        for provider in providers:
            cached_provider: oidc_provider.OidcProvider | None = services.providers.find_provider(
                services.session, provider.settings.provider_name
            )
            last_failure: oidc_provider.OidcFailure | None = (
                cached_provider.get_last_failure() if cached_provider is not None else None
            )
            provider_row: ProviderRow = ProviderRow(
                provider_name=provider.settings.provider_name,
                label=provider.settings.label,
                issuer=provider.settings.issuer,
                client_id=provider.settings.client_id,
                is_secret_present=provider.is_secret_present,
                edit_href=make_provider_path(provider.settings.provider_name),
                inspect_href=f"/auth/oidc/{quote(provider.settings.provider_name)}/inspect",
                action_path=make_provider_path(provider.settings.provider_name),
                last_error_detail=last_failure.detail if last_failure is not None else None,
                last_error_at=last_failure.occurred_datetime.isoformat() if last_failure is not None else None,
            )
            provider_rows.append(provider_row)

        # count active local administrators and OIDC role mappings so lockout safeguards are transparent
        admin_role_names: set[str] = set()
        for rule in config.rules:
            for each_grant in rule.grants:
                if each_grant.permission == config.catalog.admin_name and each_grant.subject is None:
                    admin_role_names.add(rule.role_name)
        local_admin_count: int = self._count_local_administrators(services, admin_role_names)

        oidc_admin_mapping_count: int = 0
        total_oidc_mapping_count: int = 0
        for role_view in services.roles.get_roles(services.session):
            mapping_count: int = len(role_view.mapped_from)
            total_oidc_mapping_count += mapping_count
            if role_view.role_name in admin_role_names:
                oidc_admin_mapping_count += mapping_count

        unmapped_provider_group_count: int = 0
        for observed_group in services.roles.get_provider_groups(services.session):
            if not observed_group.mapped_to_role_names:
                unmapped_provider_group_count += 1

        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "Authentication",
            "admin-auth",
            [page_renderer.Crumb(label="Admin"), page_renderer.Crumb(label="Authentication")],
        )
        model: AuthenticationModel = AuthenticationModel(
            mode=config.mode,
            base_url=config.base_url,
            session_duration_minutes=config.session_duration_minutes,
            is_local_enabled=config.is_local_enabled,
            local_admin_count=local_admin_count,
            oidc_admin_mapping_count=oidc_admin_mapping_count,
            total_oidc_mapping_count=total_oidc_mapping_count,
            unmapped_provider_group_count=unmapped_provider_group_count,
            provider_rows=provider_rows,
            csrf_token=self._get_csrf_token(found),
            notice_message=notice_message,
            error_message=error_message,
        )
        return self._send("authentication", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _list_providers(self, services: auth_services.AuthServices) -> list[ProviderView]:
        result: list[ProviderView] = []
        records: list[oidc_provider_record.OidcProviderRecord] = oidc_provider_record.OidcProviderRecord.get_all(
            services.session
        )
        for record in records:
            result.append(ProviderView(settings=record.to_settings(), is_secret_present=record.has_secret()))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _count_local_administrators(self, services: auth_services.AuthServices, admin_role_names: set[str]) -> int:
        users: list[user_record.UserRecord] = user_record.UserRecord.get_all(services.session)
        user_ids: list[str] = [user.user_id for user in users]
        user_ids_with_passwords: set[str] = services.local.find_user_ids_with_passwords(services.session, user_ids)
        role_names_by_user: dict[str, list[str]] = user_role_record.UserRoleRecord.get_role_names_by_user_ids(
            services.session, user_ids
        )
        count: int = 0
        for user in users:
            is_active_local: bool = (
                user.issuer == auth_service.AuthService.LOCAL
                and not user.is_disabled
                and user.user_id in user_ids_with_passwords
            )
            if is_active_local:
                user_roles: list[str] = role_names_by_user.get(user.user_id, [])
                has_admin_role: bool = False
                for user_role_name in user_roles:
                    if user_role_name in admin_role_names:
                        has_admin_role = True
                if has_admin_role:
                    count += 1
        return count

    # ------------------------------------------------------------------------------------------------------------------
    def _get_csrf_token(self, found: token_auth_gate.RequestAuth) -> str:
        return found.session.csrf_token if found.session is not None else ""

    # ------------------------------------------------------------------------------------------------------------------
    def _run_then_show_authentication(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        action: Callable[[], None],
    ) -> Response:
        response: Response
        try:
            action()
            response = RedirectResponse(AUTHENTICATION_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_authentication(
                services, found, None, error.message, page_resource.get_status_code(error)
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def _send_provider_form(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        form: ProviderFormModel,
        status_code: int,
    ) -> HTMLResponse:
        base_url: str = services.config.base_url.rstrip("/")
        shown_name: str = form.provider_name if form.provider_name else "<name>"
        logout_options: list[LogoutOption] = []
        for logout_value, logout_label in _LOGOUT_LABELS.items():
            option: LogoutOption = LogoutOption(
                value=logout_value, label=logout_label, is_selected=logout_value == form.logout
            )
            logout_options.append(option)
        shown_form: ProviderFormModel = form.model_copy(
            update={"callback_url": f"{base_url}/auth/oidc/{shown_name}/callback", "logout_options": logout_options}
        )
        title: str = "Add a provider" if form.is_new else form.provider_name
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Admin"),
            page_renderer.Crumb(label="Authentication", href=AUTHENTICATION_PATH),
            page_renderer.Crumb(label=title),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, title, "admin-auth", crumbs)
        return self._send("provider", head, shown_form, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _save_provider(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        form: ProviderFormModel,
        secret: str,
    ) -> Response:
        response: Response
        try:
            settings: oidc_provider_settings.OidcProviderSettings = AuthenticationPage.parse_provider_form(form)
            if form.is_new:
                services.oidc_settings.add_provider(services.session, settings, secret)
            else:
                services.oidc_settings.update_provider(services.session, settings, secret)
            response = RedirectResponse(AUTHENTICATION_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            refused_form: ProviderFormModel = form.model_copy(update={"error_message": error.message})
            response = self._send_provider_form(services, found, refused_form, page_resource.get_status_code(error))
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def _require_provider_view(
        self, services: auth_services.AuthServices, provider_name: str
    ) -> ProviderView:
        result: ProviderView | None = None
        for view in self._list_providers(services):
            if view.settings.provider_name == provider_name:
                result = view
        if result is None:
            raise page_resource.PageRefusedError(404, f"There is no provider named {provider_name}.")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _remove_provider(self, services: auth_services.AuthServices, provider_name: str) -> None:
        provider: oidc_provider_record.OidcProviderRecord | None = (
            oidc_provider_record.OidcProviderRecord.get_by_provider_name(services.session, provider_name)
        )
        if provider is None:
            raise auth_error.AuthError("invalid_request", "There is no such provider.")
        administrators_role: role_record.RoleRecord | None = role_record.RoleRecord.get_by_role_name(
            services.session, services.config.administrators_role_name
        )
        remaining_administrator_mappings: int = 0
        if administrators_role is not None:
            mappings: list[role_mapping_record.RoleMappingRecord] = role_mapping_record.RoleMappingRecord.get_all(
                services.session
            )
            for mapping in mappings:
                if mapping.role_id == administrators_role.role_id:
                    if mapping.provider_id != provider.provider_id:
                        remaining_administrator_mappings += 1
        if not services.config.can_have_administrator(remaining_administrator_mappings > 0):
            raise auth_error.AuthError(
                "invalid_request", "Removing this provider would lock everyone out: nobody else could administer."
            )
        services.oidc_settings.remove_provider(services.session, provider_name)


# ----------------------------------------------------------------------------------------------------------------------
def make_provider_path(provider_name: str) -> str:
    return f"{AUTHENTICATION_PATH}/providers/{quote(provider_name)}"

from datetime import datetime, timezone
from urllib.parse import quote

from barnowl_auth.apikey import api_key_authentication
from barnowl_auth.apikey import api_key_record
from barnowl_auth.core import auth_error
from barnowl_auth.core import auth_service
from barnowl_auth.core import user_record
from barnowl_rbac import role_record
from barnowl_rbac import user_role_record
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_services
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource
from . import users_page

KEYS_PATH: str = "/account/keys"
NEW_KEY_PATH: str = "/account/keys/new"
SERVICE_ACCOUNTS_PATH: str = "/account/keys/service-accounts"
NEW_SERVICE_ACCOUNT_PATH: str = "/account/keys/service-accounts/new"


# ======================================================================================================================
class KeyRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    key_id: str
    prefix: str
    key_name: str
    owner_display_name: str
    owner_username: str
    is_owner_service_account: bool
    created_at: str
    expires_at: str | None
    last_used_at: str | None
    is_expired: bool
    is_read_only: bool


# ======================================================================================================================
class OwnerOption(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user_id: str
    label: str
    is_selected: bool


# ======================================================================================================================
class NewKeyBox(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    key_name: str
    token: str
    is_read_only: bool


# ======================================================================================================================
class ApiKeysModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    is_unavailable: bool
    is_administrator: bool
    own_rows: list[KeyRow]
    all_rows: list[KeyRow]
    new_key: NewKeyBox | None
    base_url: str
    csrf_token: str
    notice_message: str | None
    error_message: str | None


# ======================================================================================================================
class NewApiKeyModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    is_administrator: bool
    key_name: str
    expires_in_days_text: str
    owner_options: list[OwnerOption]
    is_read_only: bool
    csrf_token: str
    notice_message: str | None
    error_message: str | None


# ======================================================================================================================
class NewServiceAccountModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    username: str
    display_name: str
    group_options: list[users_page.GroupOption]
    from_section: str
    cancel_href: str
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class ApiKeysPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_key_rows(
        keys: list[api_key_record.ApiKeyRecord], owners_by_id: dict[str, user_record.UserRecord]
    ) -> list[KeyRow]:
        result: list[KeyRow] = []
        now_datetime: datetime = datetime.now(timezone.utc)
        for key in keys:
            owner: user_record.UserRecord | None = owners_by_id.get(key.user_id)
            key_row: KeyRow = KeyRow(
                key_id=key.key_id,
                prefix=key.prefix,
                key_name=key.key_name,
                owner_display_name=owner.display_name if owner is not None else "unknown user",
                owner_username=owner.username if owner is not None else "",
                is_owner_service_account=(
                    owner is not None and owner.issuer == auth_service.AuthService.SERVICE
                ),
                created_at=key.created_datetime.isoformat(),
                expires_at=key.expires_datetime.isoformat() if key.expires_datetime is not None else None,
                last_used_at=key.last_used_datetime.isoformat() if key.last_used_datetime is not None else None,
                is_expired=key.is_expired(now_datetime),
                is_read_only=key.is_read_only,
            )
            result.append(key_row)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def parse_days(expires_in_days_text: str) -> int | None:
        stripped_text: str = expires_in_days_text.strip()
        result: int | None = None
        if stripped_text:
            if stripped_text.isdigit():
                result = int(stripped_text)
            else:
                raise auth_error.AuthError("invalid_request", "The days until the key stops working must be a number.")
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(KEYS_PATH, self.show_keys, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(NEW_KEY_PATH, self.show_new_key, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(KEYS_PATH, self.create_key, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            NEW_SERVICE_ACCOUNT_PATH, self.show_new_service_account, methods=["GET"], response_class=HTMLResponse
        )
        router.add_api_route(
            SERVICE_ACCOUNTS_PATH, self.create_service_account, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{KEYS_PATH}/{{key_id}}/revoke", self.revoke_key, methods=["POST"], response_class=HTMLResponse
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_keys(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        return self._send_keys(services, found, None, None, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_key(
        self,
        request: Request,
        user_id: str = Query(""),
        service_account: str = Query(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        response: Response
        if services.config.mode == "none":
            response = RedirectResponse(KEYS_PATH, status_code=HTTP_303_SEE_OTHER)
        else:
            notice_message: str | None = None
            cleaned_account: str = service_account.strip()
            if cleaned_account:
                notice_message = f"The service account {cleaned_account} was made. Now create an API key for it."
            selected_owner_id: str = user_id.strip() or found.actor.user_id
            response = self._send_new_key_form(
                services, found, "", "", selected_owner_id, False, notice_message, None, 200
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def create_key(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        key_name: str = Form(""),
        expires_in_days_text: str = Form("", alias="expires_in_days"),
        user_id: str = Form(""),
        is_read_only: bool = Form(False),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_viewer(request, services, csrf_token)
        selected_owner_id: str = user_id.strip() or found.actor.user_id
        response: Response
        try:
            if found.user is None:
                raise auth_error.AuthError("invalid_request", "Making a key needs a user who is logged in.")
            owner: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
                services.session, selected_owner_id
            )
            key_request: api_key_authentication.ApiKeyRequest = api_key_authentication.ApiKeyRequest(
                key_name=key_name,
                expires_in_days=ApiKeysPage.parse_days(expires_in_days_text),
                is_read_only=is_read_only,
            )
            new_key: api_key_authentication.NewApiKey = services.api_keys.create(
                services.session, found.user, owner, key_request
            )
            new_key_box: NewKeyBox = NewKeyBox(
                key_name=new_key.key.key_name, token=new_key.token, is_read_only=new_key.key.is_read_only
            )
            response = self._send_keys(services, found, new_key_box, None, None, 200)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_new_key_form(
                services,
                found,
                key_name,
                expires_in_days_text,
                selected_owner_id,
                is_read_only,
                None,
                error.message,
                page_resource.get_status_code(error),
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def revoke_key(
        self,
        request: Request,
        key_id: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_viewer(request, services, csrf_token)
        response: Response
        try:
            key: api_key_record.ApiKeyRecord | None = api_key_record.ApiKeyRecord.get_by_key_id(services.session, key_id)
            if key is None:
                raise auth_error.AuthError("invalid_request", "There is no such key.")
            if key.user_id != found.actor.user_id:
                if not found.actor.can(services.config.catalog.admin_name):
                    raise auth_error.AuthError("forbidden", "Only administrators may revoke another user's key.")
            api_key_record.ApiKeyRecord.delete_by_key_id(services.session, key.key_id)
            response = RedirectResponse(KEYS_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_keys(
                services, found, None, None, error.message, page_resource.get_status_code(error)
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_service_account(
        self,
        request: Request,
        from_section: str = Query("", alias="from"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_new_service_account_form(services, found, "", "", [], from_section, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def create_service_account(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        username: str = Form(""),
        display_name: str = Form(""),
        group_names: list[str] = Form([], alias="groups"),
        from_section: str = Form("", alias="from_section"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        cleaned_groups: list[str] = role_record.RoleRecord.sanitize_role_names(group_names)
        response: Response
        try:
            account_request: user_record.ServiceAccountInput = user_record.ServiceAccountInput(
                username=username, display_name=display_name
            )
            account: user_record.UserRecord = user_record.UserRecord.create_service_account(
                services.session, account_request
            )
            roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
                services.session, cleaned_groups
            )
            user_role_record.UserRoleRecord.set_user_roles(services.session, account, roles)
            next_href: str = (
                f"{NEW_KEY_PATH}?user_id={quote(account.user_id)}&service_account={quote(account.username)}"
            )
            response = RedirectResponse(next_href, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_new_service_account_form(
                services,
                found,
                username,
                display_name,
                cleaned_groups,
                from_section,
                error.message,
                page_resource.get_status_code(error),
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def _send_keys(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        new_key: NewKeyBox | None,
        notice_message: str | None,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        is_unavailable: bool = services.config.mode == "none"
        is_administrator: bool = found.actor.can(services.config.catalog.admin_name) and not is_unavailable
        own_rows: list[KeyRow] = []
        all_rows: list[KeyRow] = []
        if not is_unavailable:
            own_keys: list[api_key_record.ApiKeyRecord] = api_key_record.ApiKeyRecord.get_all_by_user_id(
                services.session, found.actor.user_id
            )
            own_rows = ApiKeysPage.make_key_rows(own_keys, self._get_owners(services, own_keys))
        if is_administrator:
            all_keys: list[api_key_record.ApiKeyRecord] = api_key_record.ApiKeyRecord.get_all(services.session)
            all_rows = ApiKeysPage.make_key_rows(all_keys, self._get_owners(services, all_keys))

        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "API keys",
            "account-keys",
            [page_renderer.Crumb(label="Integrate"), page_renderer.Crumb(label="API keys")],
        )
        model: ApiKeysModel = ApiKeysModel(
            is_unavailable=is_unavailable,
            is_administrator=is_administrator,
            own_rows=own_rows,
            all_rows=all_rows,
            new_key=new_key,
            base_url=services.config.base_url.rstrip("/"),
            csrf_token=head.user.csrf_token if head.user is not None else "",
            notice_message=notice_message,
            error_message=error_message,
        )
        return self._send("api_keys", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _get_owners(
        self, services: auth_services.AuthServices, keys: list[api_key_record.ApiKeyRecord]
    ) -> dict[str, user_record.UserRecord]:
        user_ids: list[str] = [key.user_id for key in keys]
        result: dict[str, user_record.UserRecord] = user_record.UserRecord.get_all_by_user_ids(
            services.session, user_ids
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _send_new_key_form(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        key_name: str,
        expires_in_days_text: str,
        selected_user_id: str,
        is_read_only: bool,
        notice_message: str | None,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        is_administrator: bool = found.actor.can(services.config.catalog.admin_name)
        owner_options: list[OwnerOption] = []
        if is_administrator:
            owner_options = self._make_owner_options(services, found, selected_user_id)
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Integrate"),
            page_renderer.Crumb(label="API keys", href=KEYS_PATH),
            page_renderer.Crumb(label="Create API key"),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, "Create API key", "account-keys", crumbs)
        model: NewApiKeyModel = NewApiKeyModel(
            is_administrator=is_administrator,
            key_name=key_name,
            expires_in_days_text=expires_in_days_text,
            owner_options=owner_options,
            is_read_only=is_read_only,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            notice_message=notice_message,
            error_message=error_message,
        )
        return self._send("new_api_key", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _make_owner_options(
        self, services: auth_services.AuthServices, found: token_auth_gate.RequestAuth, selected_user_id: str
    ) -> list[OwnerOption]:
        result: list[OwnerOption] = []
        for user in user_record.UserRecord.get_all(services.session):
            is_own: bool = user.user_id == found.actor.user_id
            is_service_account: bool = user.issuer == auth_service.AuthService.SERVICE
            if not user.is_disabled:
                if is_own or is_service_account:
                    owner_option: OwnerOption = OwnerOption(
                        user_id=user.user_id,
                        label=self._make_owner_label(user),
                        is_selected=user.user_id == selected_user_id,
                    )
                    result.append(owner_option)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _make_owner_label(self, user: user_record.UserRecord) -> str:
        suffix: str = ", service account" if user.issuer == auth_service.AuthService.SERVICE else ""
        result: str = f"{user.display_name} ({user.username}){suffix}"
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _send_new_service_account_form(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        username: str,
        display_name: str,
        selected_groups: list[str],
        from_section: str,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        is_from_users: bool = from_section == "users"
        section: str = "admin-users" if is_from_users else "account-keys"
        cancel_href: str = "/admin/users" if is_from_users else KEYS_PATH
        crumbs: list[page_renderer.Crumb]
        if is_from_users:
            crumbs = [
                page_renderer.Crumb(label="Admin"),
                page_renderer.Crumb(label="Users", href="/admin/users"),
                page_renderer.Crumb(label="Create service account"),
            ]
        else:
            crumbs = [
                page_renderer.Crumb(label="Integrate"),
                page_renderer.Crumb(label="API keys", href=KEYS_PATH),
                page_renderer.Crumb(label="Create service account"),
            ]
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all(services.session)
        head: page_renderer.PageHead = self._make_head(services, found, "Create service account", section, crumbs)
        model: NewServiceAccountModel = NewServiceAccountModel(
            username=username,
            display_name=display_name,
            group_options=users_page.UsersPage.make_group_options(roles, selected_groups),
            from_section=from_section,
            cancel_href=cancel_href,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("new_service_account", head, model, status_code)

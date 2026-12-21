from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from barnowl_auth.apikey import api_key_authentication
from barnowl_auth.apikey import api_key_record
from barnowl_auth.core import auth_error
from barnowl_auth.core import auth_service
from barnowl_auth.core import user_record
from barnowl_rbac import role_record
from barnowl_rbac import user_role_record
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_services
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource
from . import users_page

_KEYS_PATH: str = "/account/keys"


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
    owner_options: list[OwnerOption]
    group_options: list[users_page.GroupOption]
    new_key: NewKeyBox | None
    base_url: str
    csrf_token: str
    notice_message: str | None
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
            result.append(
                KeyRow(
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
            )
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
                raise auth_error.AuthError("invalid_request", "The days until the key stops working are a number.")
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(_KEYS_PATH, self.show_keys, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(_KEYS_PATH, self.create_key, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{_KEYS_PATH}/{{key_id}}/revoke", self.revoke_key, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{_KEYS_PATH}/service-accounts", self.create_service_account, methods=["POST"], response_class=HTMLResponse
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_keys(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        return self._send_keys(services, found, None, None, None, None, 200)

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
        response: Response
        try:
            if found.user is None:
                raise auth_error.AuthError("invalid_request", "Making a key needs a user who is logged in.")
            owner: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(
                services.session, user_id or found.user.user_id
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
            response = self._send_keys(services, found, new_key_box, None, None, None, 200)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_keys(
                services, found, None, None, error.message, None, page_resource.get_status_code(error)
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
            response = RedirectResponse(_KEYS_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_keys(
                services, found, None, None, error.message, None, page_resource.get_status_code(error)
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def create_service_account(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        username: str = Form(""),
        display_name: str = Form(""),
        group_names: list[str] = Form([], alias="groups"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        response: Response
        try:
            account_request: user_record.ServiceAccountInput = user_record.ServiceAccountInput(
                username=username, display_name=display_name
            )
            account: user_record.UserRecord = user_record.UserRecord.create_service_account(
                services.session, account_request
            )
            roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
                services.session, role_record.RoleRecord.sanitize_role_names(group_names)
            )
            user_role_record.UserRoleRecord.set_user_roles(services.session, account, roles)
            notice_message: str = f"The service account {account.username} was made. Now make a key for it."
            response = self._send_keys(services, found, None, notice_message, None, account.user_id, 200)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_keys(
                services, found, None, None, error.message, None, page_resource.get_status_code(error)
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
        selected_user_id: str | None,
        status_code: int,
    ) -> HTMLResponse:
        is_unavailable: bool = services.config.mode == "none"
        is_administrator: bool = found.actor.can(services.config.catalog.admin_name) and not is_unavailable
        own_rows: list[KeyRow] = []
        all_rows: list[KeyRow] = []
        owner_options: list[OwnerOption] = []
        group_options: list[users_page.GroupOption] = []
        if not is_unavailable:
            own_keys: list[api_key_record.ApiKeyRecord] = api_key_record.ApiKeyRecord.get_all_by_user_id(
                services.session, found.actor.user_id
            )
            own_rows = ApiKeysPage.make_key_rows(own_keys, self._get_owners(services, own_keys))
        if is_administrator:
            all_keys: list[api_key_record.ApiKeyRecord] = api_key_record.ApiKeyRecord.get_all(services.session)
            all_rows = ApiKeysPage.make_key_rows(all_keys, self._get_owners(services, all_keys))
            owner_options = self._make_owner_options(services, found, selected_user_id or found.actor.user_id)
            roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all(services.session)
            group_options = users_page.UsersPage.make_group_options(roles, [])

        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "API keys",
            "account-keys",
            [page_renderer.Crumb(label="Account", href="/account"), page_renderer.Crumb(label="API keys")],
        )
        model: ApiKeysModel = ApiKeysModel(
            is_unavailable=is_unavailable,
            is_administrator=is_administrator,
            own_rows=own_rows,
            all_rows=all_rows,
            owner_options=owner_options,
            group_options=group_options,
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
    def _make_owner_options(
        self, services: auth_services.AuthServices, found: token_auth_gate.RequestAuth, selected_user_id: str
    ) -> list[OwnerOption]:
        result: list[OwnerOption] = []
        for user in user_record.UserRecord.get_all(services.session):
            is_own: bool = user.user_id == found.actor.user_id
            is_service_account: bool = user.issuer == auth_service.AuthService.SERVICE
            if not user.is_disabled:
                if is_own or is_service_account:
                    result.append(
                        OwnerOption(
                            user_id=user.user_id,
                            label=self._make_owner_label(user),
                            is_selected=user.user_id == selected_user_id,
                        )
                    )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _make_owner_label(self, user: user_record.UserRecord) -> str:
        suffix: str = ", service account" if user.issuer == auth_service.AuthService.SERVICE else ""
        result: str = f"{user.display_name} ({user.username}){suffix}"
        return result

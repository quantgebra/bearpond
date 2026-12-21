from collections.abc import Callable

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from barnowl_auth.core import auth_error
from barnowl_auth.core import auth_service
from barnowl_auth.core import user_record
from barnowl_auth.local import local_authentication
from barnowl_rbac import role_mapping_record
from barnowl_rbac import role_record
from barnowl_rbac import user_role_record
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_services
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource

_USERS_PATH: str = "/admin/users"


# ======================================================================================================================
class GroupOption(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    group_name: str
    is_selected: bool


# ======================================================================================================================
class UserRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    user_id: str
    username: str
    display_name: str
    initials: str
    issuer_text: str
    is_local: bool
    is_service_account: bool
    is_waiting_for_password: bool
    is_disabled: bool
    is_self: bool
    group_names: list[str]
    mapped_group_names: list[str]
    group_options: list[GroupOption]
    last_login_at: str | None


# ======================================================================================================================
class LinkBox(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    url: str
    expires_at: str
    recipient_text: str


# ======================================================================================================================
class UsersModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    rows: list[UserRow]
    group_options: list[GroupOption]
    csrf_token: str
    link: LinkBox | None
    error_message: str | None


# ======================================================================================================================
class UsersPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_group_options(roles: list[role_record.RoleRecord], selected_names: list[str]) -> list[GroupOption]:
        result: list[GroupOption] = []
        for role in roles:
            result.append(GroupOption(group_name=role.role_name, is_selected=role.role_name in selected_names))
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_link_box(
        link: local_authentication.InviteLink, recipient_text: str, base_url: str = ""
    ) -> LinkBox:
        result: LinkBox = LinkBox(
            url=f"{base_url.rstrip('/')}{link.path}",
            expires_at=link.expires_datetime.isoformat(),
            recipient_text=recipient_text,
        )
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(_USERS_PATH, self.show_users, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(f"{_USERS_PATH}/invite", self.invite_user, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{_USERS_PATH}/{{user_id}}/groups", self.set_user_groups, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{_USERS_PATH}/{{user_id}}/disable", self.disable_user, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{_USERS_PATH}/{{user_id}}/enable", self.enable_user, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{_USERS_PATH}/{{user_id}}/reset", self.make_reset_link, methods=["POST"], response_class=HTMLResponse
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_users(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_users(services, found, None, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def invite_user(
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
            invite_request: local_authentication.InviteRequest = local_authentication.InviteRequest(
                username=username, display_name=display_name
            )
            user_and_link: local_authentication.UserAndInviteLink = services.local.invite(
                services.session, found.user, invite_request
            )
            roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
                services.session, role_record.RoleRecord.sanitize_role_names(group_names)
            )
            user_role_record.UserRoleRecord.set_user_roles(services.session, user_and_link.user, roles)
            link_box: LinkBox = UsersPage.make_link_box(
                user_and_link.link, username.strip().lower(), services.config.base_url
            )
            response = self._send_users(services, found, link_box, None, 200)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_users(services, found, None, error.message, page_resource.get_status_code(error))
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def set_user_groups(
        self,
        request: Request,
        user_id: str,
        csrf_token: str = Form("", alias="_csrf"),
        group_names: list[str] = Form([], alias="groups"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_users(
            services, found, lambda: self._set_user_roles(services, user_id, group_names)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def disable_user(
        self,
        request: Request,
        user_id: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_users(services, found, lambda: self._disable_user(services, found, user_id))

    # ------------------------------------------------------------------------------------------------------------------
    def enable_user(
        self,
        request: Request,
        user_id: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_users(services, found, lambda: self._enable_user(services, user_id))

    # ------------------------------------------------------------------------------------------------------------------
    def make_reset_link(
        self,
        request: Request,
        user_id: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        response: Response
        try:
            link: local_authentication.InviteLink = services.local.reset_link(services.session, found.user, user_id)
            link_box: LinkBox = UsersPage.make_link_box(link, "the person", services.config.base_url)
            response = self._send_users(services, found, link_box, None, 200)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_users(services, found, None, error.message, page_resource.get_status_code(error))
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def _set_user_roles(
        self, services: auth_services.AuthServices, user_id: str, role_names: list[str]
    ) -> None:
        user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(services.session, user_id)
        cleaned_names: list[str] = role_record.RoleRecord.sanitize_role_names(role_names)
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
            services.session, cleaned_names
        )
        user_role_record.UserRoleRecord.set_user_roles(services.session, user, roles)

    # ------------------------------------------------------------------------------------------------------------------
    def _disable_user(
        self, services: auth_services.AuthServices, found: token_auth_gate.RequestAuth, user_id: str
    ) -> None:
        user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(services.session, user_id)
        if found.user is None:
            raise auth_error.AuthError("invalid_request", "Disabling a user needs an administrator who is logged in.")
        user.disable(services.session, found.user)

    # ------------------------------------------------------------------------------------------------------------------
    def _enable_user(self, services: auth_services.AuthServices, user_id: str) -> None:
        user: user_record.UserRecord = user_record.UserRecord.get_by_user_id_or_refuse(services.session, user_id)
        user.enable()

    # ------------------------------------------------------------------------------------------------------------------
    def _send_users(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        link: LinkBox | None,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        users: list[user_record.UserRecord] = user_record.UserRecord.get_all(services.session)
        user_ids: list[str] = [user.user_id for user in users]
        user_ids_with_passwords: set[str] = services.local.find_user_ids_with_passwords(services.session, user_ids)
        role_names_by_user: dict[str, list[str]] = user_role_record.UserRoleRecord.get_role_names_by_user_ids(
            services.session, user_ids
        )
        roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all(services.session)

        rows: list[UserRow] = []
        issuer_texts: dict[str, str] = {
            auth_service.AuthService.LOCAL: "this server",
            auth_service.AuthService.SERVICE: "API keys only",
        }
        for user in users:
            is_local: bool = user.issuer == auth_service.AuthService.LOCAL
            role_names: list[str] = role_names_by_user.get(user.user_id, [])
            mapped_role_names: list[str] = []
            if user.provider_id is not None and user.provider_group_names:
                all_mapped_names: list[str] = role_mapping_record.RoleMappingRecord.get_mapped_role_names(
                    services.session, user.provider_id, user.provider_group_names
                )
                for mapped_name in all_mapped_names:
                    if mapped_name not in role_names:
                        mapped_role_names.append(mapped_name)
            rows.append(
                UserRow(
                    user_id=user.user_id,
                    username=user.username,
                    display_name=user.display_name,
                    initials=page_resource.PageResource.compute_initials(user.display_name),
                    issuer_text=issuer_texts.get(user.issuer, user.issuer),
                    is_local=is_local,
                    is_service_account=user.issuer == auth_service.AuthService.SERVICE,
                    is_waiting_for_password=is_local and user.user_id not in user_ids_with_passwords,
                    is_disabled=user.is_disabled,
                    is_self=user.user_id == found.actor.user_id,
                    group_names=role_names,
                    mapped_group_names=mapped_role_names,
                    group_options=UsersPage.make_group_options(roles, role_names),
                    last_login_at=(
                        user.last_login_datetime.isoformat() if user.last_login_datetime is not None else None
                    ),
                )
            )

        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "Users",
            "admin-users",
            [page_renderer.Crumb(label="Admin"), page_renderer.Crumb(label="Users")],
        )
        model: UsersModel = UsersModel(
            rows=rows,
            group_options=UsersPage.make_group_options(roles, []),
            csrf_token=head.user.csrf_token if head.user is not None else "",
            link=link,
            error_message=error_message,
        )
        return self._send("users", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _run_then_show_users(
        self, services: auth_services.AuthServices, found: token_auth_gate.RequestAuth, action: Callable[[], None]
    ) -> Response:
        response: Response
        try:
            action()
            response = RedirectResponse(_USERS_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_users(services, found, None, error.message, page_resource.get_status_code(error))
        return response

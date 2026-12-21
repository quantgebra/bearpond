from collections.abc import Callable

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from barnowl_auth.core import auth_error
from barnowl_auth.oidc import oidc_provider_record
from barnowl_rbac import role_service
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_services
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource

_GROUPS_PATH: str = "/admin/groups"


# ======================================================================================================================
class MappingRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    provider_group_name: str
    group_name: str


# ======================================================================================================================
class GroupRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    group_name: str
    description: str
    member_count: int
    rule_count: int
    mapped_from: list[MappingRow]
    is_removable: bool


# ======================================================================================================================
class ProviderGroupRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    provider_name: str
    provider_group_name: str
    seen_at: str
    mapped_to_text: str


# ======================================================================================================================
class GroupsModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    rows: list[GroupRow]
    provider_group_rows: list[ProviderGroupRow]
    provider_names: list[str]
    group_names: list[str]
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class GroupsPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(_GROUPS_PATH, self.show_groups, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(_GROUPS_PATH, self.create_group, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{_GROUPS_PATH}/{{group_name}}/describe", self.describe_group, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{_GROUPS_PATH}/{{group_name}}/delete", self.delete_group, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(f"{_GROUPS_PATH}/map", self.add_mapping, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(f"{_GROUPS_PATH}/unmap", self.remove_mapping, methods=["POST"], response_class=HTMLResponse)

    # ------------------------------------------------------------------------------------------------------------------
    def show_groups(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_groups(services, found, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def create_group(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        group_name: str = Form(""),
        description: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        role_input: role_service.RoleInput = role_service.RoleInput(
            role_name=group_name.strip(), description=description
        )
        return self._run_then_show_groups(
            services, found, lambda: services.roles.create_role(services.session, role_input)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def describe_group(
        self,
        request: Request,
        group_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        description: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_groups(
            services,
            found,
            lambda: services.roles.change_description(services.session, group_name, description),
        )

    # ------------------------------------------------------------------------------------------------------------------
    def delete_group(
        self,
        request: Request,
        group_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_groups(
            services, found, lambda: services.roles.remove_role(services.session, group_name)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def add_mapping(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        provider_name: str = Form(""),
        provider_group_name: str = Form(""),
        group_name: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        mapping: role_service.MappingInput = role_service.MappingInput(
            provider_name=provider_name, provider_group_name=provider_group_name.strip(), role_name=group_name
        )
        return self._run_then_show_groups(
            services, found, lambda: services.roles.add_mapping(services.session, mapping)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def remove_mapping(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        provider_name: str = Form(""),
        provider_group_name: str = Form(""),
        group_name: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        mapping: role_service.MappingInput = role_service.MappingInput(
            provider_name=provider_name, provider_group_name=provider_group_name, role_name=group_name
        )
        return self._run_then_show_groups(
            services, found, lambda: services.roles.remove_mapping(services.session, mapping)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def _send_groups(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        roles: list[role_service.RoleView] = services.roles.get_roles(services.session)
        provider_groups: list[role_service.ProviderGroupView] = services.roles.get_provider_groups(services.session)
        providers: list[oidc_provider_record.OidcProviderRecord] = oidc_provider_record.OidcProviderRecord.get_all(
            services.session
        )

        rows: list[GroupRow] = []
        role_names: list[str] = []
        for role in roles:
            mapped_from: list[MappingRow] = []
            for mapping in role.mapped_from:
                mapped_from.append(
                    MappingRow(
                        provider_name=mapping.provider_name,
                        provider_group_name=mapping.provider_group_name,
                        group_name=role.role_name,
                    )
                )
            is_removable: bool = (
                role.member_count == 0
                and role.rule_count == 0
                and not role.mapped_from
                and not role.is_generated
                and role.role_name != services.config.administrators_role_name
            )
            rows.append(
                GroupRow(
                    group_name=role.role_name,
                    description=role.description,
                    member_count=role.member_count,
                    rule_count=role.rule_count,
                    mapped_from=mapped_from,
                    is_removable=is_removable,
                )
            )
            role_names.append(role.role_name)

        provider_group_rows: list[ProviderGroupRow] = []
        for provider_group in provider_groups:
            provider_group_rows.append(
                ProviderGroupRow(
                    provider_name=provider_group.provider_name,
                    provider_group_name=provider_group.provider_group_name,
                    seen_at=provider_group.last_seen_datetime.isoformat(),
                    mapped_to_text=", ".join(provider_group.mapped_to_role_names),
                )
            )

        provider_names: list[str] = [provider.provider_name for provider in providers]
        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "Roles",
            "admin-groups",
            [page_renderer.Crumb(label="Admin"), page_renderer.Crumb(label="Roles")],
        )
        model: GroupsModel = GroupsModel(
            rows=rows,
            provider_group_rows=provider_group_rows,
            provider_names=provider_names,
            group_names=role_names,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("groups", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _run_then_show_groups(
        self, services: auth_services.AuthServices, found: token_auth_gate.RequestAuth, action: Callable[[], None]
    ) -> Response:
        response: Response
        try:
            action()
            response = RedirectResponse(_GROUPS_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_groups(services, found, error.message, page_resource.get_status_code(error))
        return response

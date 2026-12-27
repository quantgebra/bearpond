from collections.abc import Callable

from barnowl_auth.core import auth_error
from barnowl_auth.oidc import oidc_provider_record
from barnowl_rbac import role_service
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_config
from bearpond_server import auth_services
from bearpond_server import server_auth
from bearpond_server.permissions import grant
from bearpond_server.permissions import grant_rule
from bearpond_server.permissions import permission_definition
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource

ROLES_PATH: str = "/admin/roles"
_LEGACY_GROUPS_PATH: str = "/admin/groups"
_RESERVED_ROLE_NAMES: set[str] = {"rules", "map", "unmap"}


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
class RoleRow(BaseModel):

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
class RuleRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    group_name: str
    permission_label: str
    permission_name: str
    repo_name: str | None
    rule_index: int
    grant_index: int


# ======================================================================================================================
class PermissionOption(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    label: str
    description: str
    is_per_repository: bool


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
class RolesModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    rows: list[RoleRow]
    rule_rows: list[RuleRow]
    dangling_texts: list[str]
    permission_options: list[PermissionOption]
    repo_names: list[str]
    provider_group_rows: list[ProviderGroupRow]
    unmapped_provider_group_count: int
    provider_names: list[str]
    group_names: list[str]
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class RolesPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(ROLES_PATH, self.show_roles, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(_LEGACY_GROUPS_PATH, self.redirect_legacy_groups, methods=["GET"])
        router.add_api_route(ROLES_PATH, self.create_role, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(f"{ROLES_PATH}/rules", self.add_grant, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{ROLES_PATH}/rules/delete", self.remove_grant, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(f"{ROLES_PATH}/map", self.add_mapping, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(f"{ROLES_PATH}/unmap", self.remove_mapping, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{ROLES_PATH}/{{group_name}}/describe", self.describe_role, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(
            f"{ROLES_PATH}/{{group_name}}/delete", self.delete_role, methods=["POST"], response_class=HTMLResponse
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_roles(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_roles(request, services, found, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def redirect_legacy_groups(self) -> Response:
        return RedirectResponse(ROLES_PATH, status_code=HTTP_303_SEE_OTHER)

    # ------------------------------------------------------------------------------------------------------------------
    def create_role(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        group_name: str = Form(""),
        description: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        cleaned_name: str = group_name.strip()

        def create() -> None:
            if cleaned_name.lower() in _RESERVED_ROLE_NAMES:
                raise auth_error.AuthError(
                    "invalid_request", f'"{cleaned_name}" is reserved and cannot be used as a role name.'
                )
            role_input: role_service.RoleInput = role_service.RoleInput(
                role_name=cleaned_name, description=description
            )
            services.roles.create_role(services.session, role_input)

        return self._run_then_show_roles(request, services, found, create)

    # ------------------------------------------------------------------------------------------------------------------
    def describe_role(
        self,
        request: Request,
        group_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        description: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_roles(
            request,
            services,
            found,
            lambda: services.roles.change_description(services.session, group_name, description),
        )

    # ------------------------------------------------------------------------------------------------------------------
    def delete_role(
        self,
        request: Request,
        group_name: str,
        csrf_token: str = Form("", alias="_csrf"),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        return self._run_then_show_roles(
            request, services, found, lambda: services.roles.remove_role(services.session, group_name)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def add_grant(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        group_name: str = Form(""),
        permission_name: str = Form(""),
        repo_name: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        # grant a role a global or single-repository permission, creating or extending the role's GrantRule
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)
        new_grant: grant.Grant = grant.Grant(permission=permission_name)
        if repo_name:
            new_grant = grant.Grant(
                permission=permission_name, subject=repo_name, subject_kind=server_auth.SUBJECT_KIND_REPOSITORY
            )

        def add() -> None:
            rules: list[grant_rule.GrantRule] = []
            is_added: bool = False
            for rule in services.config.rules:
                grants: list[grant.Grant] = list(rule.grants)
                if rule.role_name == group_name:
                    if new_grant in grants:
                        raise auth_error.AuthError("invalid_request", f"The role {group_name} has that already.")
                    else:
                        grants.append(new_grant)
                        is_added = True
                rules.append(grant_rule.GrantRule(role_name=rule.role_name, grants=grants))
            if not is_added:
                rules.append(grant_rule.GrantRule(role_name=group_name, grants=[new_grant]))
            services.settings.replace_rules(services.session, rules)

        return self._run_then_show_roles(request, services, found, add)

    # ------------------------------------------------------------------------------------------------------------------
    def remove_grant(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        rule_index: int = Form(-1),
        grant_index: int = Form(-1),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        # remove one grant from a role, refusing any removal that would leave nobody able to administer
        found: token_auth_gate.RequestAuth = self._require_form_administrator(request, services, csrf_token)

        def remove() -> None:
            rules: list[grant_rule.GrantRule] = []
            for each_rule_index, rule in enumerate(services.config.rules):
                grants: list[grant.Grant] = []
                for each_grant_index, each_grant in enumerate(rule.grants):
                    if each_rule_index != rule_index or each_grant_index != grant_index:
                        grants.append(each_grant)
                if grants:
                    rules.append(grant_rule.GrantRule(role_name=rule.role_name, grants=grants))
            services.settings.replace_rules(services.session, rules)

        return self._run_then_show_roles(request, services, found, remove)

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
        return self._run_then_show_roles(
            request, services, found, lambda: services.roles.add_mapping(services.session, mapping)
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
        return self._run_then_show_roles(
            request, services, found, lambda: services.roles.remove_mapping(services.session, mapping)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def _send_roles(
        self,
        request: Request,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        config: auth_config.AuthConfig = services.config
        roles: list[role_service.RoleView] = services.roles.get_roles(services.session)
        provider_groups: list[role_service.ProviderGroupView] = services.roles.get_provider_groups(services.session)
        providers: list[oidc_provider_record.OidcProviderRecord] = oidc_provider_record.OidcProviderRecord.get_all(
            services.session
        )

        # build role rows with member counts, rule counts and mapped OIDC group chips
        rows: list[RoleRow] = []
        role_names: list[str] = []
        for role in roles:
            mapped_from: list[MappingRow] = []
            for mapping in role.mapped_from:
                mapping_row: MappingRow = MappingRow(
                    provider_name=mapping.provider_name,
                    provider_group_name=mapping.provider_group_name,
                    group_name=role.role_name,
                )
                mapped_from.append(mapping_row)
            is_removable: bool = (
                role.member_count == 0
                and role.rule_count == 0
                and not role.mapped_from
                and not role.is_generated
                and role.role_name != config.administrators_role_name
            )
            role_row: RoleRow = RoleRow(
                group_name=role.role_name,
                description=role.description,
                member_count=role.member_count,
                rule_count=role.rule_count,
                mapped_from=mapped_from,
                is_removable=is_removable,
            )
            rows.append(role_row)
            role_names.append(role.role_name)

        # build permission rule rows and grant-addition options
        rule_rows: list[RuleRow] = []
        for rule_index, rule in enumerate(config.rules):
            for grant_index, each_grant in enumerate(rule.grants):
                definition: permission_definition.PermissionDefinition | None = config.catalog.find_definition(
                    each_grant.permission
                )
                rule_row: RuleRow = RuleRow(
                    group_name=rule.role_name,
                    permission_label=definition.label if definition is not None else each_grant.permission,
                    permission_name=each_grant.permission,
                    repo_name=each_grant.subject,
                    rule_index=rule_index,
                    grant_index=grant_index,
                )
                rule_rows.append(rule_row)

        dangling_texts: list[str] = []
        for dangling in services.settings.find_dangling_grants():
            dangling_texts.append(f"{dangling.role_name}: {dangling.problem}")

        permission_options: list[PermissionOption] = []
        for definition in config.catalog.definitions:
            if definition.name != config.catalog.baseline_name:
                permission_option: PermissionOption = PermissionOption(
                    name=definition.name,
                    label=definition.label,
                    description=definition.description,
                    is_per_repository=server_auth.SUBJECT_KIND_REPOSITORY in definition.subject_kinds,
                )
                permission_options.append(permission_option)

        # build observed OIDC provider group rows and count any that have not been mapped yet
        provider_group_rows: list[ProviderGroupRow] = []
        unmapped_provider_group_count: int = 0
        for provider_group in provider_groups:
            if not provider_group.mapped_to_role_names:
                unmapped_provider_group_count += 1
            provider_group_row: ProviderGroupRow = ProviderGroupRow(
                provider_name=provider_group.provider_name,
                provider_group_name=provider_group.provider_group_name,
                seen_at=provider_group.last_seen_datetime.isoformat(),
                mapped_to_text=", ".join(provider_group.mapped_to_role_names),
            )
            provider_group_rows.append(provider_group_row)

        provider_names: list[str] = [provider.provider_name for provider in providers]
        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "Roles",
            "admin-roles",
            [page_renderer.Crumb(label="Admin"), page_renderer.Crumb(label="Roles")],
        )
        model: RolesModel = RolesModel(
            rows=rows,
            rule_rows=rule_rows,
            dangling_texts=dangling_texts,
            permission_options=permission_options,
            repo_names=dependencies.get_server(request).list_repositories(services.session),
            provider_group_rows=provider_group_rows,
            unmapped_provider_group_count=unmapped_provider_group_count,
            provider_names=provider_names,
            group_names=role_names,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("roles", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _run_then_show_roles(
        self,
        request: Request,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        action: Callable[[], None],
    ) -> Response:
        response: Response
        try:
            action()
            response = RedirectResponse(ROLES_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_roles(
                request, services, found, error.message, page_resource.get_status_code(error)
            )
        return response

from collections.abc import Callable
from urllib.parse import quote

from barnowl_auth.core import auth_error
from barnowl_auth.oidc import oidc_provider_record
from barnowl_rbac import role_service
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from starlette.status import HTTP_303_SEE_OTHER

from bearpond_server import auth_config
from bearpond_server import auth_services
from bearpond_server import server_auth
from bearpond_server.permissions import actor
from bearpond_server.permissions import grant
from bearpond_server.permissions import grant_rule
from bearpond_server.permissions import permission_definition
from .. import token_auth_gate
from ..api import dependencies
from . import page_renderer
from . import page_resource

ROLES_PATH: str = "/admin/roles"
NEW_ROLE_PATH: str = "/admin/roles/new"
NEW_RULE_PATH: str = "/admin/roles/rules/new"
NEW_MAPPING_PATH: str = "/admin/roles/mappings/new"
_LEGACY_GROUPS_PATH: str = "/admin/groups"
_RESERVED_ROLE_NAMES: set[str] = {"new", "rules", "mappings", "map", "unmap"}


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
    edit_href: str
    delete_action_path: str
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
    is_selected: bool = False


# ======================================================================================================================
class SelectChoice(BaseModel):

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
    map_href: str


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
    provider_group_rows: list[ProviderGroupRow]
    unmapped_provider_group_count: int
    has_providers: bool
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class NewRoleModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    group_name: str
    description: str
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class EditRoleModel(BaseModel):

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
    action_path: str
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class NewRuleModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    role_choices: list[SelectChoice]
    permission_options: list[PermissionOption]
    repo_choices: list[SelectChoice]
    is_server_administrator: bool
    from_repo: str
    cancel_href: str
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class NewMappingModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    has_providers: bool
    provider_choices: list[SelectChoice]
    provider_group_name: str
    seen_group_names: list[str]
    role_choices: list[SelectChoice]
    csrf_token: str
    error_message: str | None


# ======================================================================================================================
class RolesPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_select_choices(values: list[str], selected_value: str) -> list[SelectChoice]:
        choices: list[SelectChoice] = []
        for each_value in values:
            choice: SelectChoice = SelectChoice(
                value=each_value, label=each_value, is_selected=each_value == selected_value
            )
            choices.append(choice)
        return choices

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(ROLES_PATH, self.show_roles, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(_LEGACY_GROUPS_PATH, self.redirect_legacy_groups, methods=["GET"])
        router.add_api_route(NEW_ROLE_PATH, self.show_new_role, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(ROLES_PATH, self.create_role, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(NEW_RULE_PATH, self.show_new_rule, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(f"{ROLES_PATH}/rules", self.add_grant, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{ROLES_PATH}/rules/delete", self.remove_grant, methods=["POST"], response_class=HTMLResponse
        )
        router.add_api_route(NEW_MAPPING_PATH, self.show_new_mapping, methods=["GET"], response_class=HTMLResponse)
        router.add_api_route(f"{ROLES_PATH}/map", self.add_mapping, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(f"{ROLES_PATH}/unmap", self.remove_mapping, methods=["POST"], response_class=HTMLResponse)
        router.add_api_route(
            f"{ROLES_PATH}/{{group_name}}/edit", self.show_edit_role, methods=["GET"], response_class=HTMLResponse
        )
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
        return self._send_roles(services, found, None, 200)

    # ------------------------------------------------------------------------------------------------------------------
    def redirect_legacy_groups(self) -> Response:
        return RedirectResponse(ROLES_PATH, status_code=HTTP_303_SEE_OTHER)

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_role(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_new_role_form(services, found, "", "", None, 200)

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
        response: Response
        try:
            if cleaned_name.lower() in _RESERVED_ROLE_NAMES:
                raise auth_error.AuthError(
                    "invalid_request", f'"{cleaned_name}" is reserved and cannot be used as a role name.'
                )
            role_input: role_service.RoleInput = role_service.RoleInput(
                role_name=cleaned_name, description=description
            )
            services.roles.create_role(services.session, role_input)
            response = RedirectResponse(ROLES_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_new_role_form(
                services, found, cleaned_name, description, error.message, page_resource.get_status_code(error)
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_rule(
        self,
        request: Request,
        role: str = Query(""),
        repo: str = Query(""),
        from_repo: str = Query(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        cleaned_repo: str = repo.strip()
        existing_repos: list[str] = dependencies.get_server(request).list_repositories(services.session)
        is_server_admin: bool = found.actor.can(services.config.catalog.admin_name)
        if not is_server_admin:
            if cleaned_repo not in existing_repos or not found.actor.can(
                services.config.catalog.admin_name, cleaned_repo
            ):
                raise page_resource.PageRefusedError(403, "Only administrators may see this page.")
        origin_repo: str = from_repo.strip() or cleaned_repo
        return self._send_new_rule_form(
            request, services, found, role.strip(), "", cleaned_repo, origin_repo, None, 200
        )

    # ------------------------------------------------------------------------------------------------------------------
    def add_grant(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        group_name: str = Form(""),
        permission_name: str = Form(""),
        repo_name: str = Form(""),
        from_repo: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_viewer(request, services, csrf_token)
        existing_repos: list[str] = dependencies.get_server(request).list_repositories(services.session)
        is_server_admin: bool = found.actor.can(services.config.catalog.admin_name)
        cleaned_repo_name: str = repo_name.strip()
        if not is_server_admin:
            if cleaned_repo_name not in existing_repos or not found.actor.can(
                services.config.catalog.admin_name, cleaned_repo_name
            ):
                raise page_resource.PageRefusedError(403, "Only administrators may do this.")

        cleaned_origin_repo: str = from_repo.strip()
        verified_origin_repo: str = ""
        if cleaned_origin_repo in existing_repos:
            if found.actor.can(services.config.catalog.admin_name, cleaned_origin_repo):
                verified_origin_repo = cleaned_origin_repo
        if not verified_origin_repo:
            if not is_server_admin:
                verified_origin_repo = cleaned_repo_name

        new_grant: grant.Grant = grant.Grant(permission=permission_name)
        if cleaned_repo_name:
            new_grant = grant.Grant(
                permission=permission_name,
                subject=cleaned_repo_name,
                subject_kind=server_auth.SUBJECT_KIND_REPOSITORY,
            )

        response: Response
        try:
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
            redirect_target: str = f"{ROLES_PATH}#permission-rules"
            if verified_origin_repo:
                redirect_target = f"/repositories/{quote(verified_origin_repo)}/settings"
            response = RedirectResponse(redirect_target, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_new_rule_form(
                request,
                services,
                found,
                group_name,
                permission_name,
                cleaned_repo_name,
                verified_origin_repo,
                error.message,
                page_resource.get_status_code(error),
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def remove_grant(
        self,
        request: Request,
        csrf_token: str = Form("", alias="_csrf"),
        rule_index: int = Form(-1),
        grant_index: int = Form(-1),
        from_repo: str = Form(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_form_viewer(request, services, csrf_token)
        existing_repos: list[str] = dependencies.get_server(request).list_repositories(services.session)
        is_server_admin: bool = found.actor.can(services.config.catalog.admin_name)
        target_grant: grant.Grant | None = self._find_grant_at(services.config.rules, rule_index, grant_index)
        if not is_server_admin:
            is_allowed_repo_grant: bool = (
                target_grant is not None
                and target_grant.subject_kind == server_auth.SUBJECT_KIND_REPOSITORY
                and target_grant.subject is not None
                and found.actor.can(services.config.catalog.admin_name, target_grant.subject)
            )
            if not is_allowed_repo_grant:
                raise page_resource.PageRefusedError(403, "Only administrators may do this.")

        cleaned_origin_repo: str = from_repo.strip()
        verified_origin_repo: str = cleaned_origin_repo if cleaned_origin_repo in existing_repos else ""
        if not verified_origin_repo:
            if not is_server_admin and target_grant is not None and target_grant.subject in existing_repos:
                verified_origin_repo = target_grant.subject or ""

        response: Response
        try:
            rules: list[grant_rule.GrantRule] = []
            for each_rule_index, rule in enumerate(services.config.rules):
                grants: list[grant.Grant] = []
                for each_grant_index, each_grant in enumerate(rule.grants):
                    if each_rule_index != rule_index or each_grant_index != grant_index:
                        grants.append(each_grant)
                if grants:
                    rules.append(grant_rule.GrantRule(role_name=rule.role_name, grants=grants))
            services.settings.replace_rules(services.session, rules)

            redirect_target: str = ROLES_PATH
            if verified_origin_repo:
                updated_actor: actor.Actor = (
                    services.make_actor_of_user(services.session, found.user)
                    if found.user is not None
                    else found.actor
                )
                if updated_actor.can(services.config.catalog.admin_name, verified_origin_repo):
                    redirect_target = f"/repositories/{quote(verified_origin_repo)}/settings"
                elif updated_actor.can(server_auth.PERMISSION_READ, verified_origin_repo):
                    redirect_target = f"/repositories/{quote(verified_origin_repo)}"
                else:
                    redirect_target = "/repositories"
            response = RedirectResponse(redirect_target, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            if is_server_admin:
                response = self._send_roles(
                    services, found, error.message, page_resource.get_status_code(error)
                )
            else:
                raise page_resource.PageRefusedError(page_resource.get_status_code(error), error.message) from error
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def show_new_mapping(
        self,
        request: Request,
        provider: str = Query(""),
        group: str = Query(""),
        role: str = Query(""),
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        return self._send_new_mapping_form(
            services, found, provider.strip(), group.strip(), role.strip(), None, 200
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
        cleaned_group: str = provider_group_name.strip()
        response: Response
        try:
            mapping: role_service.MappingInput = role_service.MappingInput(
                provider_name=provider_name, provider_group_name=cleaned_group, role_name=group_name
            )
            services.roles.add_mapping(services.session, mapping)
            response = RedirectResponse(ROLES_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_new_mapping_form(
                services,
                found,
                provider_name,
                cleaned_group,
                group_name,
                error.message,
                page_resource.get_status_code(error),
            )
        return response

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
            services, found, lambda: services.roles.remove_mapping(services.session, mapping)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def show_edit_role(
        self,
        request: Request,
        group_name: str,
        services: auth_services.AuthServices = Depends(dependencies.get_auth_services),
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_administrator(request, services)
        role_view: role_service.RoleView = self._require_role_view(services, group_name)
        return self._send_edit_role_form(services, found, role_view, role_view.description, None, 200)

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
        role_view: role_service.RoleView = self._require_role_view(services, group_name)
        response: Response
        try:
            services.roles.change_description(services.session, group_name, description)
            response = RedirectResponse(ROLES_PATH, status_code=HTTP_303_SEE_OTHER)
        except auth_error.AuthError as error:
            services.session.rollback()
            response = self._send_edit_role_form(
                services,
                found,
                role_view,
                description,
                error.message,
                page_resource.get_status_code(error),
            )
        return response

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
            services, found, lambda: services.roles.remove_role(services.session, group_name)
        )

    # ------------------------------------------------------------------------------------------------------------------
    def _send_roles(
        self,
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

        # build role rows with member counts, rule counts, mapped OIDC group chips and dedicated edit links
        rows: list[RoleRow] = []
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
            quoted_name: str = quote(role.role_name)
            role_row: RoleRow = RoleRow(
                group_name=role.role_name,
                description=role.description,
                member_count=role.member_count,
                rule_count=role.rule_count,
                mapped_from=mapped_from,
                edit_href=f"{ROLES_PATH}/{quoted_name}/edit",
                delete_action_path=f"{ROLES_PATH}/{quoted_name}/delete",
                is_removable=is_removable,
            )
            rows.append(role_row)

        # build permission rule rows and dangling grant alerts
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

        # build observed OIDC provider group rows with pre-filled mapping links
        provider_group_rows: list[ProviderGroupRow] = []
        unmapped_provider_group_count: int = 0
        for provider_group in provider_groups:
            if not provider_group.mapped_to_role_names:
                unmapped_provider_group_count += 1
            map_href: str = (
                f"{NEW_MAPPING_PATH}?provider={quote(provider_group.provider_name)}"
                f"&group={quote(provider_group.provider_group_name)}"
            )
            provider_group_row: ProviderGroupRow = ProviderGroupRow(
                provider_name=provider_group.provider_name,
                provider_group_name=provider_group.provider_group_name,
                seen_at=provider_group.last_seen_datetime.isoformat(),
                mapped_to_text=", ".join(provider_group.mapped_to_role_names),
                map_href=map_href,
            )
            provider_group_rows.append(provider_group_row)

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
            provider_group_rows=provider_group_rows,
            unmapped_provider_group_count=unmapped_provider_group_count,
            has_providers=len(providers) > 0,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("roles", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _send_new_role_form(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        group_name: str,
        description: str,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Admin"),
            page_renderer.Crumb(label="Roles", href=ROLES_PATH),
            page_renderer.Crumb(label="Create role"),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, "Create role", "admin-roles", crumbs)
        model: NewRoleModel = NewRoleModel(
            group_name=group_name,
            description=description,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("new_role", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _send_new_rule_form(
        self,
        request: Request,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        selected_role: str,
        selected_permission: str,
        selected_repo: str,
        origin_repo: str,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        config: auth_config.AuthConfig = services.config
        role_names: list[str] = [role.role_name for role in services.roles.get_roles(services.session)]
        role_choices: list[SelectChoice] = RolesPage.make_select_choices(role_names, selected_role)

        permission_options: list[PermissionOption] = []
        for definition in config.catalog.definitions:
            if definition.name != config.catalog.baseline_name:
                permission_option: PermissionOption = PermissionOption(
                    name=definition.name,
                    label=definition.label,
                    description=definition.description,
                    is_per_repository=server_auth.SUBJECT_KIND_REPOSITORY in definition.subject_kinds,
                    is_selected=definition.name == selected_permission,
                )
                permission_options.append(permission_option)

        existing_repos: list[str] = dependencies.get_server(request).list_repositories(services.session)
        is_server_admin: bool = found.actor.can(config.catalog.admin_name)
        repo_choices: list[SelectChoice] = []
        if is_server_admin:
            repo_choices.append(SelectChoice(value="", label="every repository", is_selected=selected_repo == ""))
        for repo_name in existing_repos:
            if is_server_admin or found.actor.can(config.catalog.admin_name, repo_name):
                repo_choices.append(
                    SelectChoice(value=repo_name, label=repo_name, is_selected=repo_name == selected_repo)
                )

        # keep the caller's starting context when the form was opened from a repository's settings page
        verified_origin_repo: str = ""
        if origin_repo in existing_repos:
            if found.actor.can(config.catalog.admin_name, origin_repo):
                verified_origin_repo = origin_repo
        cancel_href: str = f"{ROLES_PATH}#permission-rules"
        section: str = "admin-roles"
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Admin"),
            page_renderer.Crumb(label="Roles", href=ROLES_PATH),
            page_renderer.Crumb(label="Add permission rule"),
        ]
        if verified_origin_repo:
            quoted_origin: str = quote(verified_origin_repo)
            cancel_href = f"/repositories/{quoted_origin}/settings"
            section = "repositories"
            crumbs = [
                page_renderer.Crumb(label="Repositories", href="/repositories"),
                page_renderer.Crumb(label=verified_origin_repo, href=f"/repositories/{quoted_origin}"),
                page_renderer.Crumb(label="Settings", href=cancel_href),
                page_renderer.Crumb(label="Add permission rule"),
            ]

        head: page_renderer.PageHead = self._make_head(services, found, "Add permission rule", section, crumbs)
        model: NewRuleModel = NewRuleModel(
            role_choices=role_choices,
            permission_options=permission_options,
            repo_choices=repo_choices,
            is_server_administrator=is_server_admin,
            from_repo=verified_origin_repo,
            cancel_href=cancel_href,
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("new_permission_rule", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _find_grant_at(
        self, rules: list[grant_rule.GrantRule], rule_index: int, grant_index: int
    ) -> grant.Grant | None:
        result: grant.Grant | None = None
        if 0 <= rule_index < len(rules):
            rule: grant_rule.GrantRule = rules[rule_index]
            if 0 <= grant_index < len(rule.grants):
                result = rule.grants[grant_index]
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _run_then_show_roles(
        self,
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
                services, found, error.message, page_resource.get_status_code(error)
            )
        return response

    # ------------------------------------------------------------------------------------------------------------------
    def _send_new_mapping_form(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        selected_provider: str,
        provider_group_name: str,
        selected_role: str,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        providers: list[oidc_provider_record.OidcProviderRecord] = oidc_provider_record.OidcProviderRecord.get_all(
            services.session
        )
        provider_names: list[str] = [provider.provider_name for provider in providers]
        role_names: list[str] = [role.role_name for role in services.roles.get_roles(services.session)]
        seen_names_set: set[str] = set()
        for observed in services.roles.get_provider_groups(services.session):
            seen_names_set.add(observed.provider_group_name)

        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Admin"),
            page_renderer.Crumb(label="Roles", href=ROLES_PATH),
            page_renderer.Crumb(label="Map OIDC group"),
        ]
        head: page_renderer.PageHead = self._make_head(services, found, "Map OIDC group", "admin-roles", crumbs)
        model: NewMappingModel = NewMappingModel(
            has_providers=len(provider_names) > 0,
            provider_choices=RolesPage.make_select_choices(provider_names, selected_provider),
            provider_group_name=provider_group_name,
            seen_group_names=sorted(seen_names_set),
            role_choices=RolesPage.make_select_choices(role_names, selected_role),
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("new_role_mapping", head, model, status_code)

    # ------------------------------------------------------------------------------------------------------------------
    def _require_role_view(self, services: auth_services.AuthServices, group_name: str) -> role_service.RoleView:
        found_role: role_service.RoleView | None = None
        for role in services.roles.get_roles(services.session):
            if role.role_name == group_name:
                found_role = role
        if found_role is None:
            raise page_resource.PageRefusedError(404, f"There is no role named {group_name}.")
        return found_role

    # ------------------------------------------------------------------------------------------------------------------
    def _send_edit_role_form(
        self,
        services: auth_services.AuthServices,
        found: token_auth_gate.RequestAuth,
        role_view: role_service.RoleView,
        description: str,
        error_message: str | None,
        status_code: int,
    ) -> HTMLResponse:
        crumbs: list[page_renderer.Crumb] = [
            page_renderer.Crumb(label="Admin"),
            page_renderer.Crumb(label="Roles", href=ROLES_PATH),
            page_renderer.Crumb(label=f"Edit {role_view.role_name}"),
        ]
        head: page_renderer.PageHead = self._make_head(
            services, found, f"Edit role: {role_view.role_name}", "admin-roles", crumbs
        )
        model: EditRoleModel = EditRoleModel(
            group_name=role_view.role_name,
            description=description,
            member_count=role_view.member_count,
            rule_count=role_view.rule_count,
            action_path=f"{ROLES_PATH}/{quote(role_view.role_name)}/describe",
            csrf_token=head.user.csrf_token if head.user is not None else "",
            error_message=error_message,
        )
        return self._send("edit_role", head, model, status_code)

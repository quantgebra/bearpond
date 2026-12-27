import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from bearpond_server import auth_services
from .. import token_auth_gate
from ..api import dependencies
from ..api import mcp
from ..api import skills
from . import page_renderer
from . import page_resource

LLM_TOOLS_PATH: str = "/llm-tools"


# ======================================================================================================================
class McpToolRow(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    arguments_text: str
    permission_label: str
    description: str


# ======================================================================================================================
class LlmToolsModel(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    base_url: str
    mcp_url: str
    is_enforced: bool
    is_api_keys_available: bool
    skill_count: int
    tool_count: int
    server_skill_name: str
    server_skill_zip_href: str
    server_skill_md_href: str
    server_skill_curl_snippet: str
    client_skill_install_snippet: str
    mcp_json_snippet: str
    claude_cli_snippet: str
    tool_rows: list[McpToolRow]


# ======================================================================================================================
class LlmToolsPage(page_resource.PageResource):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_mcp_json_snippet(mcp_url: str, is_enforced: bool) -> str:
        server_entry: dict[str, object] = {"url": mcp_url}
        if is_enforced:
            server_entry["headers"] = {"Authorization": "Bearer bp_..."}
        config_payload: dict[str, object] = {"mcpServers": {"bearpond": server_entry}}
        return json.dumps(config_payload, indent=2)

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_claude_cli_snippet(mcp_url: str, is_enforced: bool) -> str:
        result: str = f"claude mcp add --transport http bearpond {mcp_url}"
        if is_enforced:
            result = f'{result} \\\n  --header "Authorization: Bearer bp_..."'
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def make_server_skill_curl_snippet(base_url: str, is_enforced: bool) -> str:
        skill_name: str = skills.SERVER_SKILL_NAME
        skill_url: str = f"{base_url}/skills/{skill_name}/SKILL.md"
        result: str
        if is_enforced:
            result = (
                f"mkdir -p ~/.agents/skills/{skill_name}\n"
                f'curl -fsSL -H "Authorization: Bearer $BEARPOND_TOKEN" \\\n'
                f"  {skill_url} \\\n"
                f"  -o ~/.agents/skills/{skill_name}/SKILL.md"
            )
        else:
            result = (
                f"mkdir -p ~/.agents/skills/{skill_name}\n"
                f"curl -fsSL {skill_url} \\\n"
                f"  -o ~/.agents/skills/{skill_name}/SKILL.md"
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def format_tool_arguments(input_schema: dict[str, object]) -> str:
        raw_properties: object = input_schema.get("properties")
        raw_required: object = input_schema.get("required")
        required_names: set[str] = set()
        if isinstance(raw_required, list):
            for item in raw_required:
                if isinstance(item, str):
                    required_names.add(item)
        labels: list[str] = []
        if isinstance(raw_properties, dict):
            for prop_name in raw_properties:
                if isinstance(prop_name, str):
                    if prop_name in required_names:
                        labels.append(prop_name)
                    else:
                        labels.append(f"{prop_name}?")
        result: str = ", ".join(labels) if labels else "none"
        return result

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def add_routes(self, router: APIRouter) -> None:
        router.add_api_route(LLM_TOOLS_PATH, self.show_llm_tools, methods=["GET"], response_class=HTMLResponse)

    # ------------------------------------------------------------------------------------------------------------------
    def show_llm_tools(
        self, request: Request, services: auth_services.AuthServices = Depends(dependencies.get_auth_services)
    ) -> Response:
        found: token_auth_gate.RequestAuth = self._require_viewer(request, services)
        base_url: str = services.config.base_url.rstrip("/")
        mcp_url: str = f"{base_url}/mcp"
        is_enforced: bool = services.config.mode == "enforced"

        # summarize every read-only MCP tool directly from the live MCP router definitions so the page never drifts
        tool_rows: list[McpToolRow] = []
        for definition in mcp.TOOL_DEFINITIONS:
            tool_row: McpToolRow = McpToolRow(
                name=definition.name,
                arguments_text=LlmToolsPage.format_tool_arguments(definition.inputSchema),
                permission_label="Read",
                description=definition.description,
            )
            tool_rows.append(tool_row)

        skill_name: str = skills.SERVER_SKILL_NAME
        head: page_renderer.PageHead = self._make_head(
            services,
            found,
            "LLM tools",
            "llm-tools",
            [page_renderer.Crumb(label="Integrate"), page_renderer.Crumb(label="LLM tools")],
        )
        model: LlmToolsModel = LlmToolsModel(
            base_url=base_url,
            mcp_url=mcp_url,
            is_enforced=is_enforced,
            is_api_keys_available=services.config.mode != "none",
            skill_count=2,
            tool_count=len(tool_rows),
            server_skill_name=skill_name,
            server_skill_zip_href=f"/skills/{skill_name}.zip",
            server_skill_md_href=f"/skills/{skill_name}/SKILL.md",
            server_skill_curl_snippet=LlmToolsPage.make_server_skill_curl_snippet(base_url, is_enforced),
            client_skill_install_snippet=(
                "bearpond skill install\n"
                "# or install into your user-level skills directory:\n"
                "bearpond skill install --dir ~/.agents/skills"
            ),
            mcp_json_snippet=LlmToolsPage.make_mcp_json_snippet(mcp_url, is_enforced),
            claude_cli_snippet=LlmToolsPage.make_claude_cli_snippet(mcp_url, is_enforced),
            tool_rows=tool_rows,
        )
        return self._send("llm_tools", head, model, 200)

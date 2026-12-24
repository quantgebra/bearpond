import importlib.metadata
import json
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import orm
from starlette.status import HTTP_200_OK, HTTP_202_ACCEPTED, HTTP_400_BAD_REQUEST

from bearpond_protocol import types
from bearpond_server import commit_record
from bearpond_server import object_record
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from .. import token_auth_gate
from . import dependencies

router: APIRouter = APIRouter(prefix="/mcp", tags=["mcp"])

JSONRPC_VERSION: str = "2.0"
DEFAULT_MCP_PROTOCOL_VERSION: str = "2025-06-18"
SUPPORTED_MCP_PROTOCOL_VERSIONS: set[str] = {"2024-11-05", "2025-03-26", "2025-06-18"}

JSONRPC_PARSE_ERROR: int = -32700
JSONRPC_INVALID_REQUEST: int = -32600
JSONRPC_METHOD_NOT_FOUND: int = -32601
JSONRPC_INVALID_PARAMS: int = -32602

MCP_INSTRUCTIONS: str = (
    "Read-only discovery, directory browser, and commit history for BearPond repositories. "
    "Use the bearpond CLI for local mirrors and writes (clone, pull, add, rm, commit, revert, repo-create)."
)


# ======================================================================================================================
class McpToolError(Exception):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    pass


# ======================================================================================================================
class JsonRpcErrorDetail(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    code: int
    message: str


# ======================================================================================================================
class JsonRpcResponse(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    jsonrpc: str = JSONRPC_VERSION
    id: str | int | None
    result: dict[str, object] | None = None
    error: JsonRpcErrorDetail | None = None


# ======================================================================================================================
class McpServerInfo(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    version: str


# ======================================================================================================================
class McpToolsCapability(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    listChanged: bool = False


# ======================================================================================================================
class McpCapabilities(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    tools: McpToolsCapability


# ======================================================================================================================
class McpInitializeResult(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    protocolVersion: str
    capabilities: McpCapabilities
    serverInfo: McpServerInfo
    instructions: str


# ======================================================================================================================
class McpToolDefinition(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    name: str
    description: str
    inputSchema: dict[str, object]


# ======================================================================================================================
class McpTextContent(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    type: Literal["text"] = "text"
    text: str


# ======================================================================================================================
class McpCallToolResult(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    content: list[McpTextContent]
    structuredContent: dict[str, object] | None = None
    isError: bool = False


# ======================================================================================================================
class ListRepositoriesResult(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repositories: list[types.RepositorySummary]


# ======================================================================================================================
class CommitSummaryPage(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: str
    commits: list[types.CommitSummary]
    next_cursor: int | None


# ======================================================================================================================
class EmptyArgs(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(extra="forbid")

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================


# ======================================================================================================================
class RepoSummaryArgs(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(extra="forbid")

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: str


# ======================================================================================================================
class BrowseRepositoryArgs(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(extra="forbid")

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: str
    path: str = ""
    limit: int = 200
    cursor: str | None = None


# ======================================================================================================================
class ListCommitsArgs(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(extra="forbid")

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: str
    limit: int = 20
    before_seq: int | None = None


# ======================================================================================================================
class GetCommitArgs(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    model_config = ConfigDict(extra="forbid")

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    repo_name: str
    seq: int
    max_files: int = 500


# ======================================================================================================================
class McpCommitDetail(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    commit_hash: str
    parent_commit_hash: str | None
    txn_uuid: types.TxnUuid
    seq: int
    committed_at: str
    created_at: str | None = None
    added: list[types.FileMetadata]
    removed: list[types.FileMetadata]
    updated: list[types.UpdatedFileMetadata]
    files_added_count: int
    files_removed_count: int
    files_updated_count: int
    files_truncated: bool = False
    user: str | None
    reason: str | None


TOOL_DEFINITIONS: list[McpToolDefinition] = [
    McpToolDefinition(
        name="list_repositories",
        description=(
            "List all BearPond repositories that the authenticated token may read, including each repository's "
            "current manifest seq, live file count, total byte size, and latest commit summary."
        ),
        inputSchema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="get_repository_summary",
        description=(
            "Get a repository's current manifest seq, live file count, total byte size, and latest commit summary "
            "without downloading its full file manifest."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Name of the repository"},
            },
            "required": ["repo_name"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="browse_repository",
        description=(
            "Browse immediate subdirectories and files under a directory prefix in a repository "
            "(S3-style prefix + '/' delimiter, keyset-paginated by cursor). Omit path or pass '' for the root."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Name of the repository"},
                "path": {
                    "type": "string",
                    "description": "Directory prefix inside the repository, e.g. 'year=2026/month=12'",
                    "default": "",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of files to return (1..1000)",
                    "minimum": 1,
                    "maximum": 1000,
                    "default": 200,
                },
                "cursor": {
                    "type": ["string", "null"],
                    "description": "next_cursor from a previous page of files",
                },
            },
            "required": ["repo_name"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="list_commits",
        description=(
            "List a repository's commit history newest-first, keyset-paginated by seq. "
            "Pass next_cursor as before_seq to retrieve older commits."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Name of the repository"},
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of commits to return (1..100)",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                },
                "before_seq": {
                    "type": ["integer", "null"],
                    "description": "Return commits with seq strictly less than before_seq",
                },
            },
            "required": ["repo_name"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="get_commit",
        description=(
            "Get the full record of one commit by seq, including commit hash, parent commit hash, author, "
            "timestamp, commit message, and the added, removed, and updated file lists."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "repo_name": {"type": "string", "description": "Name of the repository"},
                "seq": {"type": "integer", "minimum": 1, "description": "Manifest version (seq) of the commit"},
                "max_files": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5000,
                    "default": 500,
                    "description": "Maximum number of file entries returned per added/removed/updated list",
                },
            },
            "required": ["repo_name", "seq"],
            "additionalProperties": False,
        },
    ),
]


# ----------------------------------------------------------------------------------------------------------------------
async def _read_request_bytes(request: Request) -> bytes:
    return await request.body()


# ----------------------------------------------------------------------------------------------------------------------
@router.post("")
def handle_mcp_post(
    raw_body: bytes = Depends(_read_request_bytes),
    request_auth: token_auth_gate.RequestAuth = Depends(dependencies.require_user),
    session: orm.Session = Depends(dependencies.get_session, scope="function"),
    server: server_module.Server = Depends(dependencies.get_server),
) -> Response:
    # stateless MCP Streamable HTTP endpoint: notifications answer 202 Accepted, requests answer JSON-RPC 2.0
    response: Response
    parsed_payload: object = None
    has_parse_error: bool = False
    try:
        parsed_payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        has_parse_error = True

    if has_parse_error:
        parse_err: JsonRpcResponse = _make_error_response(None, JSONRPC_PARSE_ERROR, "invalid JSON payload")
        response = JSONResponse(
            status_code=HTTP_400_BAD_REQUEST, content=parse_err.model_dump(exclude_none=True)
        )
    elif isinstance(parsed_payload, list):
        response = _handle_batch(parsed_payload, request_auth, session, server)
    elif isinstance(parsed_payload, dict):
        single_reply: JsonRpcResponse | None = _dispatch_message(parsed_payload, request_auth, session, server)
        if single_reply is None:
            response = Response(status_code=HTTP_202_ACCEPTED)
        else:
            status_code: int = (
                HTTP_400_BAD_REQUEST
                if single_reply.error is not None and single_reply.error.code == JSONRPC_INVALID_REQUEST
                else HTTP_200_OK
            )
            response = JSONResponse(status_code=status_code, content=_dump_jsonrpc_response(single_reply))
    else:
        invalid_err: JsonRpcResponse = _make_error_response(
            None, JSONRPC_INVALID_REQUEST, "JSON-RPC payload must be an object or non-empty array"
        )
        response = JSONResponse(status_code=HTTP_400_BAD_REQUEST, content=_dump_jsonrpc_response(invalid_err))
    return response


# ----------------------------------------------------------------------------------------------------------------------
def _handle_batch(
    messages: list[object],
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> Response:
    response: Response
    if not messages:
        empty_err: JsonRpcResponse = _make_error_response(None, JSONRPC_INVALID_REQUEST, "empty JSON-RPC batch")
        response = JSONResponse(status_code=HTTP_400_BAD_REQUEST, content=_dump_jsonrpc_response(empty_err))
    else:
        replies: list[dict[str, object]] = []
        for message in messages:
            if isinstance(message, dict):
                reply: JsonRpcResponse | None = _dispatch_message(message, request_auth, session, server)
                if reply is not None:
                    replies.append(_dump_jsonrpc_response(reply))
            else:
                bad_item: JsonRpcResponse = _make_error_response(
                    None, JSONRPC_INVALID_REQUEST, "batch entry must be a JSON object"
                )
                replies.append(_dump_jsonrpc_response(bad_item))
        if replies:
            response = JSONResponse(status_code=HTTP_200_OK, content=replies)
        else:
            response = Response(status_code=HTTP_202_ACCEPTED)
    return response


# ----------------------------------------------------------------------------------------------------------------------
def _dispatch_message(
    message: dict[str, object],
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> JsonRpcResponse | None:
    # notifications carry no "id" and produce no JSON-RPC response object
    has_id: bool = "id" in message
    raw_id: object = message.get("id")
    request_id: str | int | None = raw_id if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool) else None
    jsonrpc_field: object = message.get("jsonrpc")
    method_field: object = message.get("method")
    params_field: object = message.get("params")

    reply: JsonRpcResponse | None = None
    if jsonrpc_field != JSONRPC_VERSION:
        reply = _make_error_response(request_id, JSONRPC_INVALID_REQUEST, "jsonrpc must be '2.0'")
    elif not has_id:
        # either a client notification (e.g. notifications/initialized) or a client response — acknowledged with 202
        reply = None
    elif raw_id is not None and request_id is None:
        reply = _make_error_response(None, JSONRPC_INVALID_REQUEST, "request id must be a string, integer, or null")
    elif not isinstance(method_field, str) or not method_field:
        reply = _make_error_response(request_id, JSONRPC_INVALID_REQUEST, "request method must be a non-empty string")
    elif params_field is not None and not isinstance(params_field, dict):
        reply = _make_error_response(request_id, JSONRPC_INVALID_PARAMS, "params must be an object when provided")
    else:
        params: dict[str, object] = params_field if isinstance(params_field, dict) else {}
        reply = _dispatch_method(request_id, method_field, params, request_auth, session, server)
    return reply


# ----------------------------------------------------------------------------------------------------------------------
def _dispatch_method(
    request_id: str | int | None,
    method: str,
    params: dict[str, object],
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> JsonRpcResponse:
    reply: JsonRpcResponse
    if method == "initialize":
        negotiated_version: str = _negotiate_protocol_version(params.get("protocolVersion"))
        init_result: McpInitializeResult = McpInitializeResult(
            protocolVersion=negotiated_version,
            capabilities=McpCapabilities(tools=McpToolsCapability(listChanged=False)),
            serverInfo=McpServerInfo(
                name="bearpond-server",
                version=importlib.metadata.version("bearpond-server"),
            ),
            instructions=MCP_INSTRUCTIONS,
        )
        reply = JsonRpcResponse(id=request_id, result=init_result.model_dump())
    elif method == "ping":
        reply = JsonRpcResponse(id=request_id, result={})
    elif method == "tools/list":
        serialized_tools: list[dict[str, object]] = []
        for tool in TOOL_DEFINITIONS:
            serialized_tools.append(tool.model_dump())
        reply = JsonRpcResponse(id=request_id, result={"tools": serialized_tools})
    elif method == "tools/call":
        reply = _handle_tool_call(request_id, params, request_auth, session, server)
    else:
        reply = _make_error_response(request_id, JSONRPC_METHOD_NOT_FOUND, f"method not found: {method}")
    return reply


# ----------------------------------------------------------------------------------------------------------------------
def _negotiate_protocol_version(requested_version: object) -> str:
    result: str = DEFAULT_MCP_PROTOCOL_VERSION
    if isinstance(requested_version, str) and requested_version in SUPPORTED_MCP_PROTOCOL_VERSIONS:
        result = requested_version
    return result


# ----------------------------------------------------------------------------------------------------------------------
def _handle_tool_call(
    request_id: str | int | None,
    params: dict[str, object],
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> JsonRpcResponse:
    tool_name: object = params.get("name")
    raw_arguments: object = params.get("arguments")
    reply: JsonRpcResponse
    if not isinstance(tool_name, str) or not tool_name:
        reply = _make_error_response(request_id, JSONRPC_INVALID_PARAMS, "tools/call requires a string 'name'")
    elif raw_arguments is not None and not isinstance(raw_arguments, dict):
        reply = _make_error_response(request_id, JSONRPC_INVALID_PARAMS, "tool 'arguments' must be an object")
    else:
        arguments: dict[str, object] = raw_arguments if isinstance(raw_arguments, dict) else {}
        known_names: set[str] = {tool.name for tool in TOOL_DEFINITIONS}
        if tool_name not in known_names:
            reply = _make_error_response(request_id, JSONRPC_INVALID_PARAMS, f"unknown tool: {tool_name}")
        else:
            tool_result: McpCallToolResult = _execute_tool(tool_name, arguments, request_auth, session, server)
            reply = JsonRpcResponse(id=request_id, result=tool_result.model_dump(exclude_none=True))
    return reply


# ----------------------------------------------------------------------------------------------------------------------
def _execute_tool(
    tool_name: str,
    arguments: dict[str, object],
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> McpCallToolResult:
    result: McpCallToolResult
    try:
        payload_model: BaseModel
        if tool_name == "list_repositories":
            EmptyArgs.model_validate(arguments)
            payload_model = _tool_list_repositories(request_auth, session, server)
        elif tool_name == "get_repository_summary":
            summary_args: RepoSummaryArgs = RepoSummaryArgs.model_validate(arguments)
            payload_model = _tool_get_repository_summary(summary_args, request_auth, session, server)
        elif tool_name == "browse_repository":
            browse_args: BrowseRepositoryArgs = BrowseRepositoryArgs.model_validate(arguments)
            payload_model = _tool_browse_repository(browse_args, request_auth, session, server)
        elif tool_name == "list_commits":
            commits_args: ListCommitsArgs = ListCommitsArgs.model_validate(arguments)
            payload_model = _tool_list_commits(commits_args, request_auth, session, server)
        else:
            commit_args: GetCommitArgs = GetCommitArgs.model_validate(arguments)
            payload_model = _tool_get_commit(commit_args, request_auth, session, server)
        result = McpCallToolResult(
            content=[McpTextContent(text=payload_model.model_dump_json(indent=2))],
            structuredContent=payload_model.model_dump(),
            isError=False,
        )
    except (McpToolError, ValidationError, repository.RepositoryError) as error:
        result = McpCallToolResult(
            content=[McpTextContent(text=str(error))],
            isError=True,
        )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def _require_readable_repository(
    repo_name: str,
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> repository.Repository:
    # check read permission before existence so a caller cannot probe names of repositories they may not read
    if not request_auth.actor.can(server_auth.PERMISSION_READ, repo_name):
        raise McpToolError(f"forbidden: token may not read repository '{repo_name}'")
    return server.get_repository(session, repo_name)


# ----------------------------------------------------------------------------------------------------------------------
def _tool_list_repositories(
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> ListRepositoriesResult:
    summaries: list[types.RepositorySummary] = []
    for repo_name in server.list_repositories(session):
        if request_auth.actor.can(server_auth.PERMISSION_READ, repo_name):
            summary: types.RepositorySummary = server.get_repository_summary(session, repo_name)
            summaries.append(summary)
    return ListRepositoriesResult(repositories=summaries)


# ----------------------------------------------------------------------------------------------------------------------
def _tool_get_repository_summary(
    args: RepoSummaryArgs,
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> types.RepositorySummary:
    repo: repository.Repository = _require_readable_repository(args.repo_name, request_auth, session, server)
    return server.get_repository_summary(repo.session, repo.name)


# ----------------------------------------------------------------------------------------------------------------------
def _tool_browse_repository(
    args: BrowseRepositoryArgs,
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> types.DirectoryListing:
    if args.limit < 1 or args.limit > 1000:
        raise McpToolError("limit must be between 1 and 1000")
    repo: repository.Repository = _require_readable_repository(args.repo_name, request_auth, session, server)
    trimmed_path: str = args.path.strip("/")
    result: types.DirectoryListing
    exact_file: types.FileMetadata | None = None
    if trimmed_path:
        exact_file = object_record.ObjectRecord.get_file_by_path(repo.session, repo.name, trimmed_path)
    if exact_file is not None:
        file_name: str = trimmed_path.rsplit("/", 1)[-1]
        result = types.DirectoryListing(
            path=trimmed_path,
            files=[types.ListedFile(name=file_name, size=exact_file.size)],
            directories=[],
            next_cursor=None,
        )
    else:
        prefix: str = f"{trimmed_path}/" if trimmed_path else ""
        page: object_record.DirectoryPage = object_record.ObjectRecord.get_directory_page(
            repo.session, repo.name, prefix, args.limit, args.cursor
        )
        if trimmed_path and not page.files and not page.directories and args.cursor is None:
            raise McpToolError(f"path not found in {repo.name}: {trimmed_path}")
        listed_files: list[types.ListedFile] = []
        for each_file in page.files:
            listed_file: types.ListedFile = types.ListedFile(
                name=each_file.path[len(prefix) :], size=each_file.size
            )
            listed_files.append(listed_file)
        result = types.DirectoryListing(
            path=trimmed_path,
            files=listed_files,
            directories=[d[len(prefix) :] for d in page.directories],
            next_cursor=page.next_cursor,
        )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def _tool_list_commits(
    args: ListCommitsArgs,
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> CommitSummaryPage:
    if args.limit < 1 or args.limit > 100:
        raise McpToolError("limit must be between 1 and 100")
    repo: repository.Repository = _require_readable_repository(args.repo_name, request_auth, session, server)
    page: types.CommitSummaryHistoryPage = commit_record.CommitRecord.get_commit_summary_page(
        repo.session, repo.name, args.limit, args.before_seq
    )
    return CommitSummaryPage(repo_name=repo.name, commits=page.records, next_cursor=page.next_cursor)


# ----------------------------------------------------------------------------------------------------------------------
def _tool_get_commit(
    args: GetCommitArgs,
    request_auth: token_auth_gate.RequestAuth,
    session: orm.Session,
    server: server_module.Server,
) -> McpCommitDetail:
    if args.seq < 1:
        raise McpToolError("seq must be >= 1")
    if args.max_files < 1 or args.max_files > 5000:
        raise McpToolError("max_files must be between 1 and 5000")
    repo: repository.Repository = _require_readable_repository(args.repo_name, request_auth, session, server)
    commit: types.CommitRecord | None = commit_record.CommitRecord.get_commit_by_seq(
        repo.session, repo.name, args.seq
    )
    if commit is None:
        raise McpToolError(f"no commit at seq {args.seq} in {repo.name}")
    is_truncated: bool = (
        len(commit.added) > args.max_files
        or len(commit.removed) > args.max_files
        or len(commit.updated) > args.max_files
    )
    return McpCommitDetail(
        commit_hash=commit.commit_hash,
        parent_commit_hash=commit.parent_commit_hash,
        txn_uuid=commit.txn_uuid,
        seq=commit.seq,
        committed_at=commit.committed_at,
        created_at=commit.created_at,
        added=commit.added[: args.max_files],
        removed=commit.removed[: args.max_files],
        updated=commit.updated[: args.max_files],
        files_added_count=len(commit.added),
        files_removed_count=len(commit.removed),
        files_updated_count=len(commit.updated),
        files_truncated=is_truncated,
        user=commit.user,
        reason=commit.reason,
    )


# ----------------------------------------------------------------------------------------------------------------------
def _make_error_response(request_id: str | int | None, code: int, message: str) -> JsonRpcResponse:
    return JsonRpcResponse(id=request_id, error=JsonRpcErrorDetail(code=code, message=message))


# ----------------------------------------------------------------------------------------------------------------------
def _dump_jsonrpc_response(reply: JsonRpcResponse) -> dict[str, object]:
    # JSON-RPC 2.0 always includes "id" (even when null on parse/invalid-request errors), and includes either
    # "result" or "error", never both
    payload: dict[str, object] = {"jsonrpc": reply.jsonrpc, "id": reply.id}
    if reply.error is not None:
        payload["error"] = reply.error.model_dump()
    else:
        payload["result"] = reply.result if reply.result is not None else {}
    return payload

import argparse
import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from barnowl_auth.apikey import api_key_authentication
from barnowl_auth.core import user_record
from barnowl_auth.local import local_authentication
from barnowl_rbac import role_record
from barnowl_rbac import user_role_record
from sqlalchemy import orm

import conftest
from bearpond_client import bearpond_client
from bearpond_client import cli
from bearpond_client import server_client
from bearpond_server import config
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from bearpond_server.permissions import grant
from bearpond_server.permissions import grant_rule

STRONG_PASSWORD: str = "correct horse battery staple"
PATH_JAN: str = "year=2026/month=01/bars.parquet"
PATH_FEB: str = "year=2026/month=02/bars.parquet"
ROOT_README: str = "README.md"
BYTES_JAN: bytes = b"january parquet payload"
BYTES_FEB: bytes = b"february parquet payload"
BYTES_README: bytes = b"dataset notes"


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def enforced_mcp_server(repo_root: Path) -> Iterator[server_module.Server]:
    # a server with auth.mode="enforced" and two repositories ("alpha" with data, "beta" empty)
    srv: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=repo_root / "bearpond.sqlite",
            object_store_root=repo_root / "objects",
            auth=config.AuthSettings(mode="enforced", secrets_dir=repo_root / "auth-secrets"),
        )
    )
    with orm.Session(srv.engine, expire_on_commit=False) as session:
        alpha_repo: repository.Repository = srv.create_repository(session, "alpha")
        beta_repo: repository.Repository = srv.create_repository(session, "beta")
        session.commit()
        conftest.commit_files(alpha_repo, {PATH_JAN: BYTES_JAN})
        conftest.commit_files(beta_repo, {PATH_FEB: BYTES_FEB})
    try:
        yield srv
    finally:
        srv.close()


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def enforced_mcp_url(enforced_mcp_server: server_module.Server) -> Iterator[str]:
    with conftest.running_server(enforced_mcp_server) as url:
        yield url


# ----------------------------------------------------------------------------------------------------------------------
def make_scoped_api_key(srv: server_module.Server, role_name: str, allowed_repo: str) -> str:
    # creates a service account in a role that may only read one repository, and returns a fresh bp_... API key
    token: str = ""
    with srv.auth.open_services() as services:
        admin_outcome: local_authentication.FirstAdministratorOutcome = services.local.ensure_first_administrator(
            services.session
        )
        assert admin_outcome.user is not None
        admin_user: user_record.UserRecord = admin_outcome.user
        role_record.RoleRecord.ensure_exist(services.session, [role_name], admin_user.created_datetime)
        custom_rules: list[grant_rule.GrantRule] = list(services.config.rules)
        custom_rules.append(
            grant_rule.GrantRule(
                role_name=role_name,
                grants=[
                    grant.Grant(
                        permission=server_auth.PERMISSION_READ,
                        subject=allowed_repo,
                        subject_kind=server_auth.SUBJECT_KIND_REPOSITORY,
                    )
                ],
            )
        )
        services.settings.replace_rules(services.session, custom_rules)
        service_user: user_record.UserRecord = user_record.UserRecord.create_service_account(
            services.session,
            user_record.ServiceAccountInput(username=f"svc-{role_name}", display_name="Scoped MCP Reader"),
        )
        assigned_roles: list[role_record.RoleRecord] = role_record.RoleRecord.get_all_by_role_names_or_refuse(
            services.session, [role_name]
        )
        user_role_record.UserRoleRecord.set_user_roles(services.session, service_user, assigned_roles)
        created_key: api_key_authentication.NewApiKey = services.api_keys.create(
            services.session,
            admin_user,
            service_user,
            api_key_authentication.ApiKeyRequest(key_name="mcp-reader", expires_in_days=30),
        )
        token = created_key.token
    return token


# ----------------------------------------------------------------------------------------------------------------------
def call_mcp(
    http: httpx.Client, method: str, params: dict[str, object] | None = None, request_id: int = 1
) -> dict[str, object]:
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        payload["params"] = params
    response: httpx.Response = http.post("/mcp", json=payload)
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


# ----------------------------------------------------------------------------------------------------------------------
def test_01_mcp_handshake_notifications_and_stateless_http_methods(live_server: str) -> None:
    with httpx.Client(base_url=live_server, timeout=30.0) as http:
        init_body: dict[str, object] = call_mcp(
            http,
            "initialize",
            {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}},
        )
        notify_response: httpx.Response = http.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        ping_body: dict[str, object] = call_mcp(http, "ping")
        get_response: httpx.Response = http.get("/mcp")
        delete_response: httpx.Response = http.delete("/mcp")

    init_result: object = init_body.get("result")
    assert isinstance(init_result, dict)
    assert init_result["protocolVersion"] == "2025-03-26"
    assert "tools" in init_result["capabilities"]  # type: ignore[operator]
    assert notify_response.status_code == 202
    assert notify_response.content == b""
    assert ping_body["result"] == {}
    assert get_response.status_code == 405
    assert delete_response.status_code == 405


# ----------------------------------------------------------------------------------------------------------------------
def test_02_mcp_exposes_only_read_only_tools_and_browses_lake_state(
    live_server: str, repo: repository.Repository
) -> None:
    conftest.commit_files(repo, {ROOT_README: BYTES_README, PATH_JAN: BYTES_JAN})
    conftest.commit_files(repo, {PATH_FEB: BYTES_FEB})

    with httpx.Client(base_url=live_server, timeout=30.0) as http:
        tools_body: dict[str, object] = call_mcp(http, "tools/list")
        repos_body: dict[str, object] = call_mcp(
            http, "tools/call", {"name": "list_repositories", "arguments": {}}
        )
        summary_body: dict[str, object] = call_mcp(
            http, "tools/call", {"name": "get_repository_summary", "arguments": {"repo_name": conftest.REPO_NAME}}
        )
        root_browse: dict[str, object] = call_mcp(
            http, "tools/call", {"name": "browse_repository", "arguments": {"repo_name": conftest.REPO_NAME}}
        )
        year_browse: dict[str, object] = call_mcp(
            http,
            "tools/call",
            {"name": "browse_repository", "arguments": {"repo_name": conftest.REPO_NAME, "path": "year=2026"}},
        )
        commits_body: dict[str, object] = call_mcp(
            http,
            "tools/call",
            {"name": "list_commits", "arguments": {"repo_name": conftest.REPO_NAME, "limit": 1}},
        )
        commit_detail: dict[str, object] = call_mcp(
            http,
            "tools/call",
            {"name": "get_commit", "arguments": {"repo_name": conftest.REPO_NAME, "seq": 2}},
        )

    tool_list: list[dict[str, object]] = tools_body["result"]["tools"]  # type: ignore[index]
    tool_names: list[str] = [str(tool["name"]) for tool in tool_list]
    assert tool_names == [
        "list_repositories",
        "get_repository_summary",
        "browse_repository",
        "list_commits",
        "get_commit",
    ]

    listed_repos: list[dict[str, object]] = repos_body["result"]["structuredContent"]["repositories"]  # type: ignore[index]
    assert len(listed_repos) == 1
    assert listed_repos[0]["name"] == conftest.REPO_NAME
    assert listed_repos[0]["seq"] == 2
    assert listed_repos[0]["file_count"] == 3
    assert listed_repos[0]["byte_count"] == len(BYTES_README) + len(BYTES_JAN) + len(BYTES_FEB)

    summary_data: dict[str, object] = summary_body["result"]["structuredContent"]  # type: ignore[index]
    assert summary_data["seq"] == 2
    assert summary_data["latest_commit"]["seq"] == 2  # type: ignore[index]

    root_data: dict[str, object] = root_browse["result"]["structuredContent"]  # type: ignore[index]
    assert root_data["directories"] == ["year=2026"]
    assert root_data["files"] == [{"name": ROOT_README, "size": len(BYTES_README)}]

    year_data: dict[str, object] = year_browse["result"]["structuredContent"]  # type: ignore[index]
    assert year_data["directories"] == ["month=01", "month=02"]
    assert year_data["files"] == []

    commits_data: dict[str, object] = commits_body["result"]["structuredContent"]  # type: ignore[index]
    assert [c["seq"] for c in commits_data["commits"]] == [2]  # type: ignore[index]
    assert commits_data["next_cursor"] == 2

    commit_data: dict[str, object] = commit_detail["result"]["structuredContent"]  # type: ignore[index]
    assert commit_data["seq"] == 2
    assert [f["path"] for f in commit_data["added"]] == [PATH_FEB]  # type: ignore[index]


# ----------------------------------------------------------------------------------------------------------------------
def test_03_mcp_enforces_bearer_authentication_and_per_repository_read_grants(
    enforced_mcp_server: server_module.Server, enforced_mcp_url: str
) -> None:
    alpha_only_key: str = make_scoped_api_key(enforced_mcp_server, "alpha-readers", "alpha")

    with httpx.Client(base_url=enforced_mcp_url, timeout=30.0) as anonymous:
        unauth: httpx.Response = anonymous.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        bad_key: httpx.Response = anonymous.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": "Bearer bp_invalid"},
        )

    with httpx.Client(
        base_url=enforced_mcp_url,
        headers={"Authorization": f"Bearer {alpha_only_key}"},
        timeout=30.0,
    ) as reader:
        visible: dict[str, object] = call_mcp(reader, "tools/call", {"name": "list_repositories", "arguments": {}})
        allowed: dict[str, object] = call_mcp(
            reader, "tools/call", {"name": "get_repository_summary", "arguments": {"repo_name": "alpha"}}
        )
        forbidden: dict[str, object] = call_mcp(
            reader, "tools/call", {"name": "get_repository_summary", "arguments": {"repo_name": "beta"}}
        )
        probed_missing: dict[str, object] = call_mcp(
            reader, "tools/call", {"name": "get_repository_summary", "arguments": {"repo_name": "secret-repo"}}
        )

    assert unauth.status_code == 401
    assert bad_key.status_code == 401
    visible_repos: list[dict[str, object]] = visible["result"]["structuredContent"]["repositories"]  # type: ignore[index]
    assert [r["name"] for r in visible_repos] == ["alpha"]
    assert allowed["result"]["isError"] is False  # type: ignore[index]
    assert forbidden["result"]["isError"] is True  # type: ignore[index]
    assert "forbidden" in forbidden["result"]["content"][0]["text"]  # type: ignore[index]
    # unauthorized repos and non-existent repos look identical so private names cannot be probed
    assert probed_missing["result"]["isError"] is True  # type: ignore[index]
    assert "forbidden" in probed_missing["result"]["content"][0]["text"]  # type: ignore[index]


# ----------------------------------------------------------------------------------------------------------------------
def test_04_mcp_handles_jsonrpc_and_tool_errors_cleanly(live_server: str) -> None:
    with httpx.Client(base_url=live_server, timeout=30.0) as http:
        malformed: httpx.Response = http.post(
            "/mcp", content=b"{not-json", headers={"content-type": "application/json"}
        )
        unknown_method: dict[str, object] = call_mcp(http, "resources/list")
        unknown_tool: dict[str, object] = call_mcp(
            http, "tools/call", {"name": "delete_everything", "arguments": {}}
        )
        missing_repo: dict[str, object] = call_mcp(
            http, "tools/call", {"name": "get_repository_summary", "arguments": {"repo_name": "no-such-repo"}}
        )

    assert malformed.status_code == 400
    assert malformed.json()["error"]["code"] == -32700
    assert unknown_method["error"]["code"] == -32601  # type: ignore[index]
    assert unknown_tool["error"]["code"] == -32602  # type: ignore[index]
    assert missing_repo["result"]["isError"] is True  # type: ignore[index]


# ----------------------------------------------------------------------------------------------------------------------
def test_05_server_skill_is_downloadable_as_markdown_and_zip_and_linked_in_ui(
    enforced_mcp_server: server_module.Server, enforced_mcp_url: str
) -> None:
    with enforced_mcp_server.auth.open_services() as services:
        outcome: local_authentication.FirstAdministratorOutcome = services.local.ensure_first_administrator(
            services.session
        )
    assert outcome.link is not None
    alpha_only_key: str = make_scoped_api_key(enforced_mcp_server, "skill-readers", "alpha")

    with httpx.Client(base_url=enforced_mcp_url, timeout=30.0) as anonymous:
        api_refused: httpx.Response = anonymous.get("/skills/bearpond-server/SKILL.md")
        browser_redirect: httpx.Response = anonymous.get(
            "/skills/bearpond-server.zip", headers={"Accept": "text/html"}
        )

    with httpx.Client(
        base_url=enforced_mcp_url, headers={"Authorization": f"Bearer {alpha_only_key}"}, timeout=30.0
    ) as api_caller:
        md_response: httpx.Response = api_caller.get("/skills/bearpond-server/SKILL.md")

    with httpx.Client(base_url=enforced_mcp_url, timeout=30.0) as browser:
        invite_path: str = "/invite/" + outcome.link.path.rsplit("/", 1)[1]
        logged_in: httpx.Response = browser.post(
            invite_path, data={"password": STRONG_PASSWORD, "password_again": STRONG_PASSWORD}
        )
        assert logged_in.status_code == 303
        repos_page: httpx.Response = browser.get("/repositories")
        llm_tools_page: httpx.Response = browser.get("/llm-tools")
        keys_page: httpx.Response = browser.get("/account/keys")
        zip_response: httpx.Response = browser.get("/skills/bearpond-server.zip")

    assert api_refused.status_code == 401
    assert browser_redirect.status_code == 303
    assert browser_redirect.headers["location"].startswith("/login?next=")

    assert md_response.status_code == 200
    assert "name: bearpond-server" in md_response.text
    assert 'filename="SKILL.md"' in md_response.headers["content-disposition"]

    assert 'href="/llm-tools"' in repos_page.text
    assert llm_tools_page.status_code == 200
    assert "/skills/bearpond-server.zip" in llm_tools_page.text
    assert "/skills/bearpond-server/SKILL.md" in llm_tools_page.text
    assert "bearpond skill install" in llm_tools_page.text
    assert "mcpServers" in llm_tools_page.text
    assert "list_repositories" in llm_tools_page.text
    assert "browse_repository" in llm_tools_page.text
    assert "/skills/bearpond-server.zip" in keys_page.text
    assert "/mcp" in keys_page.text
    assert zip_response.status_code == 200
    assert zip_response.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(zip_response.content)) as archive:
        assert archive.namelist() == ["bearpond-server/SKILL.md"]
        archived_skill: str = archive.read("bearpond-server/SKILL.md").decode("utf-8")
        assert archived_skill == md_response.text


# ----------------------------------------------------------------------------------------------------------------------
def test_06_client_cli_discovers_browses_and_summarizes_remotely_and_inside_workspace(
    live_server: str,
    repo: repository.Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conftest.commit_files(repo, {ROOT_README: BYTES_README, PATH_JAN: BYTES_JAN})

    # remote discovery before any workspace has been cloned
    monkeypatch.chdir(tmp_path)
    cli.cmd_repo_list(argparse.Namespace(server=live_server, token=None))
    list_out: str = capsys.readouterr().out
    assert f"Repositories on {live_server} (1):" in list_out
    assert f"  {conftest.REPO_NAME}" in list_out

    repo_url: str = f"{live_server}/{conftest.REPO_NAME}"
    cli.cmd_repo_info(argparse.Namespace(url=repo_url, token=None))
    info_out: str = capsys.readouterr().out
    assert "manifest-00000001" in info_out
    assert "files:       2" in info_out

    cli.cmd_ls(argparse.Namespace(targets=[repo_url], limit=100, cursor=None, token=None))
    root_ls_out: str = capsys.readouterr().out
    assert "dir:  year=2026/" in root_ls_out
    assert f"file: {ROOT_README}" in root_ls_out

    cli.cmd_ls(argparse.Namespace(targets=[repo_url, "year=2026/month=01"], limit=100, cursor=None, token=None))
    sub_ls_out: str = capsys.readouterr().out
    assert "file: bars.parquet" in sub_ls_out

    cli.cmd_log(argparse.Namespace(url=repo_url, token=None, limit=5, before_seq=None))
    remote_log_out: str = capsys.readouterr().out
    assert "manifest-00000001" in remote_log_out

    # inside a cloned workspace, URL can be omitted for repo-info and ls
    workdir: Path = tmp_path / "clone"
    bearpond_client.BearpondClient.clone(live_server, conftest.REPO_NAME, workdir)
    monkeypatch.chdir(workdir)

    cli.cmd_repo_info(argparse.Namespace(url=None, token=None))
    ws_info_out: str = capsys.readouterr().out
    assert "manifest-00000001" in ws_info_out

    cli.cmd_ls(argparse.Namespace(targets=["year=2026"], limit=100, cursor=None, token=None))
    ws_ls_out: str = capsys.readouterr().out
    assert "dir:  month=01/" in ws_ls_out


# ----------------------------------------------------------------------------------------------------------------------
def test_07_client_cli_shows_and_installs_bundled_skill(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.cmd_skill_show(argparse.Namespace())
    shown_text: str = capsys.readouterr().out
    assert "name: bearpond" in shown_text
    assert "bearpond repo-list" in shown_text

    skills_dir: Path = tmp_path / ".agents" / "skills"
    cli.cmd_skill_install(argparse.Namespace(dir=skills_dir))
    install_out: str = capsys.readouterr().out
    installed_path: Path = skills_dir / "bearpond" / "SKILL.md"
    assert installed_path.is_file()
    assert installed_path.read_text(encoding="utf-8") == shown_text
    assert str(installed_path) in install_out


# ----------------------------------------------------------------------------------------------------------------------
def test_08_client_renames_server_repository_and_repoints_existing_workspace_remote(
    live_server: str,
    repo: repository.Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conftest.commit_files(repo, {PATH_JAN: BYTES_JAN})

    # clone the repository under its original name
    workdir: Path = tmp_path / "mirror"
    bearpond_client.BearpondClient.clone(live_server, conftest.REPO_NAME, workdir)
    capsys.readouterr()
    monkeypatch.chdir(workdir)

    cli.cmd_remote(argparse.Namespace(target=None, offline=False, token=None))
    initial_remote_out: str = capsys.readouterr().out.strip()
    assert initial_remote_out == f"{live_server}/{conftest.REPO_NAME}"

    # rename the repository on the server via `bearpond repo-rename`
    cli.cmd_repo_rename(
        argparse.Namespace(url=f"{live_server}/{conftest.REPO_NAME}", new_name="equities-v2", token=None)
    )
    rename_out: str = capsys.readouterr().out
    assert f"Renamed repository: {live_server}/{conftest.REPO_NAME} -> {live_server}/equities-v2" in rename_out

    # pulling before updating the workspace remote fails with 404, and mistyping the new repo name is caught
    with pytest.raises(server_client.BearpondError, match="404"):
        cli.cmd_pull(argparse.Namespace(token=None, dry_run=False, seq=None, query=None))
    with pytest.raises(server_client.BearpondError, match="no such repository"):
        cli.cmd_remote(argparse.Namespace(target="typo-repo-name", offline=False, token=None))

    # repoint the workspace by bare repo name (keeping the server URL), then commit and pull seamlessly
    cli.cmd_remote(argparse.Namespace(target="equities-v2", offline=False, token=None))
    updated_remote_out: str = capsys.readouterr().out
    assert f"{live_server}/{conftest.REPO_NAME} -> {live_server}/equities-v2" in updated_remote_out

    cli.cmd_remote(argparse.Namespace(target=None, offline=False, token=None))
    assert capsys.readouterr().out.strip() == f"{live_server}/equities-v2"

    feb_file: Path = workdir / PATH_FEB
    feb_file.parent.mkdir(parents=True, exist_ok=True)
    feb_file.write_bytes(BYTES_FEB)
    cli.cmd_add(argparse.Namespace(stage_all=False, paths=[feb_file]))
    cli.cmd_commit(argparse.Namespace(token=None, message="add february after rename", if_staged=False))
    capsys.readouterr()

    cli.cmd_repo_info(argparse.Namespace(url=None, token=None))
    info_after_commit: str = capsys.readouterr().out
    assert f"{live_server}/equities-v2 — manifest-00000002" in info_after_commit
    assert "files:       2" in info_after_commit

    # full URL and --offline updates also work
    cli.cmd_remote(argparse.Namespace(target=f"{live_server}/equities-v2", offline=True, token=None))
    capsys.readouterr()
    cli.cmd_pull(argparse.Namespace(token=None, dry_run=False, seq=None, query=None))
    pull_out: str = capsys.readouterr().out
    assert "manifest-00000002: 2 files (0 to download, 0 to delete)" in pull_out

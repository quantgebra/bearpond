from collections.abc import Iterator
import http.server
import json
from pathlib import Path
import threading
from typing import NamedTuple, cast

import pytest

from scripts import ci_publish_pypi


# ======================================================================================================================
class RecordedPackRatCall(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    method: str
    path: str
    authorization: str
    body: dict[str, object] | None


# ======================================================================================================================
class LocalPackRatServer:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self) -> None:
        self.published_versions: dict[str, set[str]] = {}
        self.recorded_calls: list[RecordedPackRatCall] = []
        self.uploaded_filenames: list[str] = []
        self.should_fail_commit: bool = False
        self._server: http.server.ThreadingHTTPServer = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self._make_handler()
        )
        self._thread: threading.Thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self.base_url: str = f"http://127.0.0.1:{self._server.server_port}"

    # ------------------------------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    # ------------------------------------------------------------------------------------------------------------------
    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)

    # ------------------------------------------------------------------------------------------------------------------
    def _make_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        owner: LocalPackRatServer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                owner._handle(self, "GET")

            def do_POST(self) -> None:
                owner._handle(self, "POST")

            def do_PATCH(self) -> None:
                owner._handle(self, "PATCH")

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return None

        return Handler

    # ------------------------------------------------------------------------------------------------------------------
    def _handle(self, handler: http.server.BaseHTTPRequestHandler, method: str) -> None:
        content_length: int = int(handler.headers.get("Content-Length", "0"))
        raw_body: bytes = handler.rfile.read(content_length) if content_length > 0 else b""
        authorization: str = handler.headers.get("Authorization", "")
        content_type: str = handler.headers.get("Content-Type", "")
        parsed_json: dict[str, object] | None = None
        if raw_body and "application/json" in content_type:
            loaded: object = json.loads(raw_body.decode("utf-8"))
            if isinstance(loaded, dict):
                parsed_json = cast(dict[str, object], loaded)
        self.recorded_calls.append(
            RecordedPackRatCall(method=method, path=handler.path, authorization=authorization, body=parsed_json)
        )

        status_code: int = 404
        response_content_type: str = "application/json"
        response_body: bytes = b'{"error":"not_found"}'
        simple_prefix: str = "/pypi/main/simple/"

        if method == "GET" and handler.path.startswith(simple_prefix) and handler.path.endswith("/"):
            package_name: str = handler.path[len(simple_prefix) : -1]
            versions: set[str] = self.published_versions.get(package_name, set())
            if len(versions) > 0:
                links: list[str] = []
                for ver in sorted(versions):
                    file_name: str = f"{package_name.replace('-', '_')}-{ver}-py3-none-any.whl"
                    links.append(f'<a href="/pypi/main/files/{package_name}/{ver}/{file_name}">{file_name}</a>')
                status_code = 200
                response_content_type = "text/html; charset=utf-8"
                response_body = ("<html><body>" + "".join(links) + "</body></html>").encode("utf-8")
        elif method == "POST" and handler.path == "/transactions":
            status_code = 201
            response_body = json.dumps(
                {"id": "txn-123", "status": "open", "uploadUrl": f"{self.base_url}/transactions/txn-123"}
            ).encode("utf-8")
        elif method == "PATCH" and handler.path == "/transactions/txn-123/metadata":
            status_code = 200
            response_body = b'{"id":"txn-123","status":"open"}'
        elif method == "POST" and handler.path == "/transactions/txn-123/pypi/main/":
            # multipart twine upload
            decoded_upload: str = raw_body.decode("latin-1")
            for token in decoded_upload.split('filename="'):
                if '"' in token and (".whl" in token.split('"', 1)[0] or ".tar.gz" in token.split('"', 1)[0]):
                    self.uploaded_filenames.append(token.split('"', 1)[0])
            status_code = 200
            response_body = b'{"ok":true}'
        elif method == "POST" and handler.path == "/transactions/txn-123/commit":
            if self.should_fail_commit:
                status_code = 409
                response_body = b'{"error":"version_exists"}'
            else:
                status_code = 200
                response_body = b'{"id":"txn-123","status":"committed"}'
        elif method == "POST" and handler.path == "/transactions/txn-123/cancel":
            status_code = 200
            response_body = b'{"id":"txn-123","status":"cancelled"}'

        handler.send_response(status_code)
        handler.send_header("Content-Type", response_content_type)
        handler.send_header("Content-Length", str(len(response_body)))
        handler.end_headers()
        handler.wfile.write(response_body)


# ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def packrat_server() -> Iterator[LocalPackRatServer]:
    server: LocalPackRatServer = LocalPackRatServer()
    server.start()
    try:
        yield server
    finally:
        server.close()


# ----------------------------------------------------------------------------------------------------------------------
def _write_fake_distributions(dist_dir: Path, version: str) -> None:
    dist_dir.mkdir(parents=True, exist_ok=True)
    for package in ci_publish_pypi.PACKAGES:
        normalized: str = package.distribution_name.replace("-", "_")
        (dist_dir / f"{normalized}-{version}-py3-none-any.whl").write_bytes(b"wheel")
        (dist_dir / f"{normalized}-{version}.tar.gz").write_bytes(b"sdist")


# ----------------------------------------------------------------------------------------------------------------------
def test_01_git_tags_and_dev_versions_normalize_to_pep440() -> None:
    assert ci_publish_pypi.normalize_tagged_version("v0.1.0") == "0.1.0"
    assert ci_publish_pypi.normalize_tagged_version("v1.2.3-alpha.4") == "1.2.3a4"
    assert ci_publish_pypi.normalize_tagged_version("v1.2.3-beta.2") == "1.2.3b2"
    assert ci_publish_pypi.normalize_tagged_version("v1.2.3-rc.1") == "1.2.3rc1"
    assert ci_publish_pypi.compute_dev_version("0.1.0", set(), 67) == "0.1.0.dev67"
    assert ci_publish_pypi.compute_dev_version("0.1.0", {"v0.1.0"}, 68) == "0.1.1.dev68"
    with pytest.raises(ValueError):
        ci_publish_pypi.normalize_tagged_version("0.1.0")


# ----------------------------------------------------------------------------------------------------------------------
def test_02_workspace_stamping_pins_internal_dependencies_and_distinguishes_bearpond_from_subpackages(
    tmp_path: Path,
) -> None:
    (tmp_path / "bearpond-protocol").mkdir()
    (tmp_path / "bearpond-protocol" / "pyproject.toml").write_text(
        '[project]\nname = "bearpond-protocol"\nversion = "0.1.0"\ndependencies = ["pydantic>=2.6"]\n',
        encoding="utf-8",
    )
    (tmp_path / "bearpond-server").mkdir()
    (tmp_path / "bearpond-server" / "pyproject.toml").write_text(
        '[project]\nname = "bearpond-server"\nversion = "0.1.0"\ndependencies = [\n    "bearpond-protocol",\n]\n',
        encoding="utf-8",
    )
    (tmp_path / "bearpond-http").mkdir()
    (tmp_path / "bearpond-http" / "pyproject.toml").write_text(
        '[project]\nname = "bearpond-http"\nversion = "0.1.0"\n'
        'dependencies = [\n    "bearpond-protocol",\n    "bearpond-server",\n]\n'
        '[project.optional-dependencies]\npostgres = [\n    "bearpond-server[postgres]",\n]\n',
        encoding="utf-8",
    )
    (tmp_path / "bearpond-client").mkdir()
    (tmp_path / "bearpond-client" / "pyproject.toml").write_text(
        '[project]\nname = "bearpond"\nversion = "0.1.0"\n'
        'dependencies = [\n    "bearpond-protocol",\n]\n'
        '[project.optional-dependencies]\ndev = [\n    "bearpond-server",\n]\n',
        encoding="utf-8",
    )

    version: str = "0.1.0.dev67"
    ci_publish_pypi.stamp_workspace_versions(tmp_path, version)

    dist_dir: Path = tmp_path / "dist"
    _write_fake_distributions(dist_dir, version)
    client_artifacts: list[Path] = ci_publish_pypi.collect_package_artifacts(dist_dir, "bearpond", version)
    protocol_artifacts: list[Path] = ci_publish_pypi.collect_package_artifacts(dist_dir, "bearpond-protocol", version)

    server_toml: str = (tmp_path / "bearpond-server" / "pyproject.toml").read_text(encoding="utf-8")
    http_toml: str = (tmp_path / "bearpond-http" / "pyproject.toml").read_text(encoding="utf-8")
    client_toml: str = (tmp_path / "bearpond-client" / "pyproject.toml").read_text(encoding="utf-8")

    assert f'version = "{version}"' in server_toml
    assert f'"bearpond-protocol=={version}"' in server_toml
    assert f'"bearpond-protocol=={version}"' in http_toml
    assert f'"bearpond-server=={version}"' in http_toml
    assert f'"bearpond-server[postgres]=={version}"' in http_toml
    assert f'"bearpond-protocol=={version}"' in client_toml
    assert f'"bearpond-server=={version}"' in client_toml
    assert [path.name for path in client_artifacts] == [
        f"bearpond-{version}-py3-none-any.whl",
        f"bearpond-{version}.tar.gz",
    ]
    assert [path.name for path in protocol_artifacts] == [
        f"bearpond_protocol-{version}-py3-none-any.whl",
        f"bearpond_protocol-{version}.tar.gz",
    ]


# ----------------------------------------------------------------------------------------------------------------------
def test_03_packrat_publish_stages_unpublished_packages_with_provenance_and_cancels_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, packrat_server: LocalPackRatServer
) -> None:
    version: str = "0.1.0.dev67"
    _write_fake_distributions(tmp_path, version)
    packrat_server.published_versions["bearpond-protocol"] = {version}

    staged_batches: list[list[str]] = []

    def record_stage(
        self: ci_publish_pypi.PackRatPypiClient,
        transaction: ci_publish_pypi.PackRatTransaction,
        artifact_paths: list[Path],
    ) -> None:
        batch: list[str] = []
        for artifact_path in artifact_paths:
            batch.append(artifact_path.name)
        staged_batches.append(batch)

    monkeypatch.setattr(ci_publish_pypi.PackRatPypiClient, "stage_distributions", record_stage)

    client: ci_publish_pypi.PackRatPypiClient = ci_publish_pypi.PackRatPypiClient(
        packrat_server.base_url, "mob_test_secret"
    )
    provenance: ci_publish_pypi.GitHubProvenance = ci_publish_pypi.GitHubProvenance(
        github_repo="https://github.com/quantgebra/bearpond",
        github_commit="0123456789abcdef0123456789abcdef01234567",
        build_url="https://github.com/quantgebra/bearpond/actions/runs/778899",
        build_label="CI and Publish #70",
    )
    ci_publish_pypi.publish_distributions(client, tmp_path, version, provenance)

    assert staged_batches == [
        [
            f"bearpond_server-{version}-py3-none-any.whl",
            f"bearpond_server-{version}.tar.gz",
            f"bearpond_http-{version}-py3-none-any.whl",
            f"bearpond_http-{version}.tar.gz",
            f"bearpond-{version}-py3-none-any.whl",
            f"bearpond-{version}.tar.gz",
        ]
    ]
    recorded_endpoints: list[tuple[str, str]] = [
        (call.method, call.path) for call in packrat_server.recorded_calls
    ]
    assert ("POST", "/transactions") in recorded_endpoints
    assert ("PATCH", "/transactions/txn-123/metadata") in recorded_endpoints
    assert ("POST", "/transactions/txn-123/commit") in recorded_endpoints
    assert ("POST", "/transactions/txn-123/cancel") not in recorded_endpoints

    # commit failure cancels the open transaction cleanly
    packrat_server.recorded_calls.clear()
    packrat_server.should_fail_commit = True
    with pytest.raises(RuntimeError, match="HTTP 409"):
        ci_publish_pypi.publish_distributions(client, tmp_path, version, None)
    failure_endpoints: list[tuple[str, str]] = [
        (call.method, call.path) for call in packrat_server.recorded_calls
    ]
    assert ("POST", "/transactions/txn-123/cancel") in failure_endpoints


# ----------------------------------------------------------------------------------------------------------------------
def test_04_upload_url_preserves_configured_https_origin_when_reverse_proxied_packrat_returns_http() -> None:
    client: ci_publish_pypi.PackRatPypiClient = ci_publish_pypi.PackRatPypiClient(
        "https://packrat.quantelligent.ai", "mob_test_secret"
    )
    resolved: str = client._resolve_upload_url(
        "302f93a0-16c9-4332-996f-3741fb6c0a5d",
        "http://packrat.quantelligent.ai/transactions/302f93a0-16c9-4332-996f-3741fb6c0a5d/",
    )
    assert resolved == "https://packrat.quantelligent.ai/transactions/302f93a0-16c9-4332-996f-3741fb6c0a5d"

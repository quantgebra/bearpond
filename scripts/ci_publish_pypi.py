import argparse
from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import NamedTuple, cast

DEFAULT_PACKRAT_URL: str = "https://packrat.quantelligent.ai"


# ======================================================================================================================
class WorkspacePackage(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    directory_name: str
    distribution_name: str


PACKAGES: list[WorkspacePackage] = [
    WorkspacePackage(directory_name="bearpond-protocol", distribution_name="bearpond-protocol"),
    WorkspacePackage(directory_name="bearpond-server", distribution_name="bearpond-server"),
    WorkspacePackage(directory_name="bearpond-http", distribution_name="bearpond-http"),
    WorkspacePackage(directory_name="bearpond-client", distribution_name="bearpond"),
]

_GITHUB_ACTIONS_ENV_VAR: str = "GITHUB_ACTIONS"
_GITHUB_SERVER_URL_ENV_VAR: str = "GITHUB_SERVER_URL"
_GITHUB_REF_TYPE_ENV_VAR: str = "GITHUB_REF_TYPE"
_GITHUB_REF_NAME_ENV_VAR: str = "GITHUB_REF_NAME"
_GITHUB_REPOSITORY_ENV_VAR: str = "GITHUB_REPOSITORY"
_GITHUB_SHA_ENV_VAR: str = "GITHUB_SHA"
_GITHUB_RUN_ID_ENV_VAR: str = "GITHUB_RUN_ID"
_GITHUB_WORKFLOW_ENV_VAR: str = "GITHUB_WORKFLOW"
_GITHUB_RUN_NUMBER_ENV_VAR: str = "GITHUB_RUN_NUMBER"
_PACKRAT_URL_ENV_VAR: str = "PACKRAT_URL"
_PACKRAT_API_KEY_ENV_VAR: str = "PACKRAT_API_KEY"

_BASE_VERSION_REGEXP: re.Pattern[str] = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_TAG_VERSION_REGEXP: re.Pattern[str] = re.compile(
    r"^(\d+\.\d+\.\d+)(?:-(alpha|beta|rc|dev)\.(\d+)|(a|b|rc|\.dev)(\d+))?$"
)
_PROJECT_VERSION_REGEXP: re.Pattern[str] = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)
_PROTOCOL_DEPENDENCY_REGEXP: re.Pattern[str] = re.compile(r'"bearpond-protocol(?:==[^"]+)?"')
_SERVER_DEPENDENCY_REGEXP: re.Pattern[str] = re.compile(r'"bearpond-server(\[[^\]]+\])?(?:==[^"]+)?"')
_HEX_SHA_REGEXP: re.Pattern[str] = re.compile(r"^[0-9a-fA-F]{40}$")
_PRERELEASE_MAP: dict[str, str] = {
    "alpha": "a",
    "beta": "b",
    "rc": "rc",
    "dev": ".dev",
}


# ======================================================================================================================
class PackRatTransaction(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    transaction_id: str
    upload_url: str
    status: str


# ======================================================================================================================
class GitHubProvenance(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    github_repo: str
    github_commit: str
    build_url: str | None = None
    build_label: str | None = None


# ======================================================================================================================
@dataclass(frozen=True)
class _TransactionPayload:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def from_raw(raw: dict[str, object]) -> "_TransactionPayload":
        raw_upload_url: object = raw.get("uploadUrl")
        upload_url: str | None = raw_upload_url if isinstance(raw_upload_url, str) else None
        return _TransactionPayload(
            id=str(raw["id"]),
            upload_url=upload_url,
            status=str(raw.get("status", "open")),
        )

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    id: str
    upload_url: str | None = None
    status: str = "open"


# ======================================================================================================================
@dataclass(frozen=True)
class _MetadataUpdateBody:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    github_repo: str
    github_commit: str
    build_url: str | None = None
    build_label: str | None = None

    # ------------------------------------------------------------------------------------------------------------------
    def to_json_bytes(self) -> bytes:
        payload: dict[str, str] = {
            "githubRepo": self.github_repo,
            "githubCommit": self.github_commit,
        }
        if self.build_url is not None and self.build_url != "":
            payload["buildUrl"] = self.build_url
        if self.build_label is not None and self.build_label != "":
            payload["buildLabel"] = self.build_label
        return json.dumps(payload).encode("utf-8")


# ======================================================================================================================
class PackRatPypiClient:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, server_url: str, api_key: str, python_executable: str = sys.executable) -> None:
        self.server_url: str = server_url.rstrip("/")
        self.api_key: str = api_key
        self.python_executable: str = python_executable

    # ------------------------------------------------------------------------------------------------------------------
    def is_version_published(self, distribution_name: str, version: str) -> bool:
        normalized_name: str = re.sub(r"[-_.]+", "-", distribution_name.lower())
        simple_url: str = f"{self.server_url}/pypi/main/simple/{normalized_name}/"
        request: urllib.request.Request = urllib.request.Request(
            simple_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            method="GET",
        )
        result: bool = False
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                html_body: str = response.read().decode("utf-8")
                expected_marker: str = f"/pypi/main/files/{normalized_name}/{version}/"
                result = expected_marker in html_body
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def start_transaction(self) -> PackRatTransaction:
        raw_payload: dict[str, object] = self._request_json("POST", "/transactions", None)
        payload: _TransactionPayload = _TransactionPayload.from_raw(raw_payload)
        upload_url: str = self._resolve_upload_url(payload.id, payload.upload_url)
        return PackRatTransaction(transaction_id=payload.id, upload_url=upload_url, status=payload.status)

    # ------------------------------------------------------------------------------------------------------------------
    def update_transaction_metadata(self, transaction_id: str, provenance: GitHubProvenance) -> None:
        body: _MetadataUpdateBody = _MetadataUpdateBody(
            github_repo=provenance.github_repo,
            github_commit=provenance.github_commit,
            build_url=provenance.build_url,
            build_label=provenance.build_label,
        )
        self._request_json("PATCH", f"/transactions/{transaction_id}/metadata", body.to_json_bytes())

    # ------------------------------------------------------------------------------------------------------------------
    def stage_distributions(self, transaction: PackRatTransaction, artifact_paths: list[Path]) -> None:
        repository_url: str = f"{transaction.upload_url.rstrip('/')}/pypi/main/"
        upload_env: dict[str, str] = dict(os.environ)
        upload_env["TWINE_USERNAME"] = "__token__"
        upload_env["TWINE_PASSWORD"] = self.api_key
        upload_env["TWINE_NON_INTERACTIVE"] = "1"
        file_arguments: list[str] = []
        for artifact_path in artifact_paths:
            file_arguments.append(str(artifact_path))
        subprocess.run(
            [
                self.python_executable,
                "-m",
                "twine",
                "upload",
                "--non-interactive",
                "--repository-url",
                repository_url,
                *file_arguments,
            ],
            env=upload_env,
            check=True,
        )

    # ------------------------------------------------------------------------------------------------------------------
    def commit_transaction(self, transaction_id: str) -> None:
        self._request_json("POST", f"/transactions/{transaction_id}/commit", None)

    # ------------------------------------------------------------------------------------------------------------------
    def cancel_transaction(self, transaction_id: str) -> None:
        self._request_json("POST", f"/transactions/{transaction_id}/cancel", None)

    # ------------------------------------------------------------------------------------------------------------------
    def _request_json(self, method: str, path: str, encoded_body: bytes | None) -> dict[str, object]:
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        if encoded_body is not None:
            headers["Content-Type"] = "application/json"
        request: urllib.request.Request = urllib.request.Request(
            f"{self.server_url}{path}",
            data=encoded_body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw_text: str = response.read().decode("utf-8")
                loaded: object = json.loads(raw_text) if raw_text != "" else {}
                parsed: dict[str, object] = cast(dict[str, object], loaded) if isinstance(loaded, dict) else {}
        except urllib.error.HTTPError as error:
            detail: str = error.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"PackRat {method} {path} failed with HTTP {error.code}: {detail}") from error
        return parsed

    # ------------------------------------------------------------------------------------------------------------------
    def _resolve_upload_url(self, transaction_id: str, raw_upload_url: str | None) -> str:
        # keeps the configured server_url scheme and host when PackRat behind a TLS proxy reports an http:// uploadUrl
        result: str = f"{self.server_url}/transactions/{transaction_id}"
        if raw_upload_url is not None and raw_upload_url.strip() != "":
            parsed_upload: urllib.parse.SplitResult = urllib.parse.urlsplit(raw_upload_url.strip())
            upload_path: str = parsed_upload.path.rstrip("/")
            if upload_path != "":
                parsed_server: urllib.parse.SplitResult = urllib.parse.urlsplit(self.server_url)
                result = f"{parsed_server.scheme}://{parsed_server.netloc}{upload_path}"
        return result


# ----------------------------------------------------------------------------------------------------------------------
def normalize_tagged_version(tag_name: str) -> str:
    if not tag_name.startswith("v"):
        raise ValueError(f'Git tag "{tag_name}" must start with "v" (e.g. v0.1.0 or v0.1.0-rc.1).')
    raw_version: str = tag_name[1:]
    match: re.Match[str] | None = _TAG_VERSION_REGEXP.fullmatch(raw_version)
    if match is None:
        raise ValueError(
            f'Git tag "{tag_name}" is not a supported SemVer/PEP 440 version '
            "(expected vX.Y.Z, vX.Y.Z-rc.N, or vX.Y.ZrcN)."
        )

    core_version: str = match.group(1)
    semver_channel: str | None = match.group(2)
    semver_number: str | None = match.group(3)
    pep440_channel: str | None = match.group(4)
    pep440_number: str | None = match.group(5)

    result: str = core_version
    if semver_channel is not None and semver_number is not None:
        result = f"{core_version}{_PRERELEASE_MAP[semver_channel]}{semver_number}"
    elif pep440_channel is not None and pep440_number is not None:
        result = f"{core_version}{pep440_channel}{pep440_number}"
    return result


# ----------------------------------------------------------------------------------------------------------------------
def compute_dev_version(base_version: str, existing_tags: set[str], rev_count: int) -> str:
    match: re.Match[str] | None = _BASE_VERSION_REGEXP.fullmatch(base_version.strip())
    if match is None:
        raise ValueError(f'Base version "{base_version}" must be X.Y.Z.')
    major: int = int(match.group(1))
    minor: int = int(match.group(2))
    patch: int = int(match.group(3))
    target_base: str = f"{major}.{minor}.{patch + 1}" if f"v{base_version}" in existing_tags else base_version
    result: str = f"{target_base}.dev{rev_count}"
    return result


# ----------------------------------------------------------------------------------------------------------------------
def read_base_version(repo_root: Path) -> str:
    manifest_text: str = (repo_root / "bearpond-protocol" / "pyproject.toml").read_text(encoding="utf-8")
    match: re.Match[str] | None = _PROJECT_VERSION_REGEXP.search(manifest_text)
    if match is None:
        raise ValueError("Could not find version in bearpond-protocol/pyproject.toml.")
    result: str = match.group(1)
    return result


# ----------------------------------------------------------------------------------------------------------------------
def stamp_workspace_versions(repo_root: Path, version: str) -> None:
    for package in PACKAGES:
        manifest_path: Path = repo_root / package.directory_name / "pyproject.toml"
        manifest_text: str = manifest_path.read_text(encoding="utf-8")
        updated_text: str = _PROJECT_VERSION_REGEXP.sub(f'version = "{version}"', manifest_text, count=1)
        if package.directory_name != "bearpond-protocol":
            updated_text = _PROTOCOL_DEPENDENCY_REGEXP.sub(f'"bearpond-protocol=={version}"', updated_text)
        if package.directory_name in ("bearpond-http", "bearpond-client"):
            updated_text = _SERVER_DEPENDENCY_REGEXP.sub(
                lambda m: f'"bearpond-server{m.group(1) or ""}=={version}"', updated_text
            )
        manifest_path.write_text(updated_text, encoding="utf-8")


# ----------------------------------------------------------------------------------------------------------------------
def resolve_ci_version(repo_root: Path, ref_type: str, ref_name: str) -> str:
    result: str
    if ref_type == "tag" and ref_name.startswith("v"):
        result = normalize_tagged_version(ref_name)
    else:
        base_version: str = read_base_version(repo_root)
        tags_output: str = _run_git(repo_root, ["tag", "--list", "v*"])
        existing_tags: set[str] = set()
        for line in tags_output.splitlines():
            stripped_line: str = line.strip()
            if stripped_line != "":
                existing_tags.add(stripped_line)
        rev_count_text: str = _run_git(repo_root, ["rev-list", "--count", "HEAD"]).strip()
        result = compute_dev_version(base_version, existing_tags, int(rev_count_text))
    return result


# ----------------------------------------------------------------------------------------------------------------------
def build_distributions(repo_root: Path, dist_dir: Path) -> None:
    dist_dir.mkdir(parents=True, exist_ok=True)
    for package in PACKAGES:
        subprocess.run(
            [sys.executable, "-m", "build", "--outdir", str(dist_dir), str(repo_root / package.directory_name)],
            check=True,
        )


# ----------------------------------------------------------------------------------------------------------------------
def collect_package_artifacts(dist_dir: Path, distribution_name: str, version: str) -> list[Path]:
    normalized_stem: str = distribution_name.replace("-", "_") + f"-{version}"
    raw_stem: str = f"{distribution_name}-{version}"
    wheel_prefix: str = f"{normalized_stem}-"
    expected_sdists: set[str] = {f"{normalized_stem}.tar.gz", f"{raw_stem}.tar.gz"}
    artifacts: list[Path] = []
    for path in sorted(dist_dir.iterdir()):
        if path.is_file():
            is_matching_wheel: bool = path.name.startswith(wheel_prefix) and path.name.endswith(".whl")
            is_matching_sdist: bool = path.name in expected_sdists
            if is_matching_wheel or is_matching_sdist:
                artifacts.append(path)
    return artifacts


# ----------------------------------------------------------------------------------------------------------------------
def publish_distributions(
    client: PackRatPypiClient,
    dist_dir: Path,
    version: str,
    provenance: GitHubProvenance | None,
) -> None:
    # gather distributions for workspace packages whose version is not yet sealed on PackRat
    artifacts_to_upload: list[Path] = []
    for package in PACKAGES:
        if client.is_version_published(package.distribution_name, version):
            print(f"Skipping {package.distribution_name}=={version} (already published on PackRat)")
        else:
            package_artifacts: list[Path] = collect_package_artifacts(dist_dir, package.distribution_name, version)
            if len(package_artifacts) == 0:
                raise RuntimeError(
                    f"No built distribution files found for {package.distribution_name}=={version} in {dist_dir}."
                )
            for artifact_path in package_artifacts:
                artifacts_to_upload.append(artifact_path)

    # stage and commit all unpublished workspace packages together inside one atomic PackRat transaction
    if len(artifacts_to_upload) > 0:
        transaction: PackRatTransaction = client.start_transaction()
        print(f"Opened PackRat transaction {transaction.transaction_id}")
        try:
            if provenance is not None:
                client.update_transaction_metadata(transaction.transaction_id, provenance)
            client.stage_distributions(transaction, artifacts_to_upload)
            client.commit_transaction(transaction.transaction_id)
            print(f"Committed PackRat transaction {transaction.transaction_id} ({len(artifacts_to_upload)} files)")
        except BaseException:
            try:
                client.cancel_transaction(transaction.transaction_id)
                print(f"Cancelled failed PackRat transaction {transaction.transaction_id}")
            except Exception as cancel_error:
                print(f"Warning: could not cancel PackRat transaction {transaction.transaction_id}: {cancel_error}")
            raise


# ----------------------------------------------------------------------------------------------------------------------
def main() -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description="Stamp, build, and publish BearPond packages to PackRat"
    )
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--publish", action="store_true")
    args: argparse.Namespace = parser.parse_args()

    repo_root: Path = Path.cwd()
    ref_type: str = os.environ.get(_GITHUB_REF_TYPE_ENV_VAR, "")
    ref_name: str = os.environ.get(_GITHUB_REF_NAME_ENV_VAR, "")

    version: str = resolve_ci_version(repo_root, ref_type, ref_name)
    print(f"Stamping BearPond packages as version {version}")
    stamp_workspace_versions(repo_root, version)
    build_distributions(repo_root, args.dist_dir)

    if args.publish:
        if os.environ.get(_GITHUB_ACTIONS_ENV_VAR) != "true":
            raise RuntimeError("Refusing to publish locally: only GitHub Actions builds may publish packages.")

        api_key: str = _resolve_packrat_api_key(os.environ.get(_PACKRAT_API_KEY_ENV_VAR, ""))
        if api_key == "":
            raise RuntimeError("Cannot publish to PackRat: PACKRAT_API_KEY is unset.")
        print(f"::add-mask::{api_key}")

        packrat_url: str = os.environ.get(_PACKRAT_URL_ENV_VAR, DEFAULT_PACKRAT_URL).strip() or DEFAULT_PACKRAT_URL
        provenance: GitHubProvenance | None = _resolve_github_provenance(
            repo_root,
            os.environ.get(_GITHUB_REPOSITORY_ENV_VAR, ""),
            os.environ.get(_GITHUB_SHA_ENV_VAR, ""),
            os.environ.get(_GITHUB_SERVER_URL_ENV_VAR, ""),
            os.environ.get(_GITHUB_RUN_ID_ENV_VAR, ""),
            os.environ.get(_GITHUB_WORKFLOW_ENV_VAR, ""),
            os.environ.get(_GITHUB_RUN_NUMBER_ENV_VAR, ""),
        )
        client: PackRatPypiClient = PackRatPypiClient(packrat_url, api_key)
        publish_distributions(client, args.dist_dir, version, provenance)
    return 0


# ----------------------------------------------------------------------------------------------------------------------
def _run_git(repo_root: Path, git_args: list[str]) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ["git", "-C", str(repo_root), *git_args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


# ----------------------------------------------------------------------------------------------------------------------
def _resolve_packrat_api_key(raw_value: str) -> str:
    trimmed: str = raw_value.strip()
    result: str = (
        trimmed.removeprefix(f"{_PACKRAT_API_KEY_ENV_VAR}=").strip()
        if trimmed.startswith(f"{_PACKRAT_API_KEY_ENV_VAR}=")
        else trimmed
    )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def _resolve_github_provenance(
    repo_root: Path,
    github_repository: str,
    github_sha: str,
    github_server_url: str = "",
    github_run_id: str = "",
    github_workflow: str = "",
    github_run_number: str = "",
) -> GitHubProvenance | None:
    trimmed_repo: str = github_repository.strip()
    resolved_sha: str = github_sha.strip()
    if resolved_sha == "":
        resolved_sha = _run_git(repo_root, ["rev-parse", "HEAD"]).strip()
    server_url: str = (github_server_url.strip() or "https://github.com").rstrip("/")
    trimmed_run_id: str = github_run_id.strip()
    trimmed_workflow: str = github_workflow.strip()
    trimmed_run_number: str = github_run_number.strip()

    result: GitHubProvenance | None = None
    if trimmed_repo != "" and _HEX_SHA_REGEXP.fullmatch(resolved_sha) is not None:
        build_url: str | None = None
        build_label: str | None = None
        if trimmed_run_id != "" and server_url.startswith("https://"):
            build_url = f"{server_url}/{trimmed_repo}/actions/runs/{trimmed_run_id}"
            if trimmed_workflow != "" and trimmed_run_number != "":
                build_label = f"{trimmed_workflow} #{trimmed_run_number}"
            elif trimmed_workflow != "":
                build_label = trimmed_workflow
            elif trimmed_run_number != "":
                build_label = f"Run #{trimmed_run_number}"
        result = GitHubProvenance(
            github_repo=f"{server_url}/{trimmed_repo}",
            github_commit=resolved_sha,
            build_url=build_url,
            build_label=build_label,
        )
    return result


if __name__ == "__main__":
    raise SystemExit(main())

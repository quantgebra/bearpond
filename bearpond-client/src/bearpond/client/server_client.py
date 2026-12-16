import hashlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import httpx

from bearpond.protocol import types

CHUNK_SIZE = 1024 * 1024


# ======================================================================================================================
class BearpondError(Exception):
    # the one client-side error type, shared by the transport layer here and the workspace layer in
    # bearpond_client.py (it lives here because bearpond_client imports this module, not the other way around)
    pass


# ======================================================================================================================
class HashAndSize(NamedTuple):
    sha256: types.Sha256
    size: int


# ----------------------------------------------------------------------------------------------------------------------
def hash_and_size(local_path: Path) -> HashAndSize:
    # streams the file in chunks rather than reading it whole — files here can be multiple GB
    digest: hashlib._Hash = hashlib.sha256()
    size: int = 0
    with local_path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
            digest.update(chunk)
            size += len(chunk)
    return HashAndSize(sha256=types.Sha256(digest.hexdigest()), size=size)


# ----------------------------------------------------------------------------------------------------------------------
def iter_file_chunks(local_path: Path) -> Iterator[bytes]:
    # the request body for an upload — reads and yields chunks so the client never holds more than one chunk of a
    # large file in memory at a time
    with local_path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
            yield chunk


# ======================================================================================================================
class ServerClient:

    # the transport layer: a thin wrapper over the bearpond HTTP protocol. Knows nothing about local disk
    # state — workspace concerns (workspace state, staging, status) live in bearpond_client.BearpondClient.

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        response.read()  # safe no-op if already read; needed for streamed responses
        if not response.is_success:
            detail: str
            try:
                detail = response.json().get("detail", response.text)
            except Exception:
                detail = response.text
            raise BearpondError(f"{response.status_code}: {detail}")

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def declare_files(files: dict[str, Path]) -> list[types.FileMetadata]:
        # pure local hashing, no network call — builds the added-file list begin_transaction() needs, from a mapping
        # of hive-relative path to local file path
        declared: list[types.FileMetadata] = []
        for rel_path, local_path in files.items():
            hashed: HashAndSize = hash_and_size(local_path)
            declared.append(types.FileMetadata(path=rel_path, sha256=hashed.sha256, size=hashed.size))
        return declared

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, base_url: str, repo: str, token: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        # transport is injectable so tests (or exotic deployments, e.g. unix sockets) can swap how requests are carried
        self.token: str | None = token
        self._base: str = f"/repos/{repo}"
        self._client: httpx.Client = httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0, transport=transport)

    # ------------------------------------------------------------------------------------------------------------------
    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------------------------------------------------------
    def _check_protocol_version(self) -> None:
        response: httpx.Response = self._client.get("/version", headers=self._headers())
        self._raise_for_status(response)
        info: types.VersionInfo = types.VersionInfo.model_validate_json(response.text)
        if info.protocol_version != types.PROTOCOL_VERSION:
            raise BearpondError(
                f"protocol version mismatch: this client speaks protocol {types.PROTOCOL_VERSION}, "
                f"server speaks protocol {info.protocol_version} (server version {info.server_version}) — "
                f"upgrade whichever side is older"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def __enter__(self) -> "ServerClient":
        self._check_protocol_version()
        return self

    # ------------------------------------------------------------------------------------------------------------------
    def __exit__(self, *exc_info) -> None:
        self.close()

    # ------------------------------------------------------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    # --- repository management ---------------------------------------------------------------------------------------

    # ------------------------------------------------------------------------------------------------------------------
    def list_repositories(self) -> list[str]:
        response: httpx.Response = self._client.get("/repos", headers=self._headers())
        self._raise_for_status(response)
        names: list[str] = []
        for raw_entry in response.json():
            entry: types.RepositoryInfo = types.RepositoryInfo.model_validate(raw_entry)
            names.append(entry.name)
        return names

    # ------------------------------------------------------------------------------------------------------------------
    def get_repository_summary(self) -> types.RepositorySummary:
        response: httpx.Response = self._client.get(self._base, headers=self._headers())
        self._raise_for_status(response)
        result: types.RepositorySummary = types.RepositorySummary.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def list_directory(
        self, rel_path: str = "", limit: int = 1000, cursor: str | None = None
    ) -> types.DirectoryListing:
        # trailing slash ensures the server always answers with a directory listing rather than streaming a file
        trimmed_path: str = rel_path.strip("/")
        url_path: str = f"{self._base}/files/{trimmed_path}/" if trimmed_path else f"{self._base}/files/"
        params: dict[str, str | int] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        response: httpx.Response = self._client.get(url_path, params=params, headers=self._headers())
        self._raise_for_status(response)
        result: types.DirectoryListing = types.DirectoryListing.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def create_repository(self, name: str) -> types.RepositoryInfo:
        body: types.CreateRepositoryRequest = types.CreateRepositoryRequest(name=name)
        response: httpx.Response = self._client.post("/repos", json=body.model_dump(), headers=self._headers())
        self._raise_for_status(response)
        result: types.RepositoryInfo = types.RepositoryInfo.model_validate_json(response.text)
        return result

    # --- reads -----------------------------------------------------------------------------------------------------

    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest(self, seq: int | None = None) -> types.Manifest:
        params: dict[str, int] = {}
        if seq is not None:
            params["seq"] = seq
        response: httpx.Response = self._client.get(f"{self._base}/manifest", params=params, headers=self._headers())

        manifest: types.Manifest
        if response.status_code == 404:
            if seq is None:
                # nothing has ever been committed to this lake yet — a legitimate empty state, not an error
                manifest = types.Manifest(seq=0, created_at=None, files=[])
            else:
                # a missing manifest for an explicitly requested seq is a real 404 — raise it like any other error
                self._raise_for_status(response)
        else:
            self._raise_for_status(response)
            manifest = types.Manifest.model_validate_json(response.text)
        return manifest

    # ------------------------------------------------------------------------------------------------------------------
    def download_file(self, rel_path: str, dest_path: Path) -> types.Sha256:
        # streams to a temp file while hashing chunk by chunk, then renames into place — never buffers the whole
        # file in memory and never leaves a partial file at dest_path if the transfer is interrupted
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path = dest_path.with_suffix(dest_path.suffix + ".tmp")
        digest: hashlib._Hash = hashlib.sha256()
        with self._client.stream("GET", f"{self._base}/files/{rel_path}", headers=self._headers()) as response:
            self._raise_for_status(response)
            with tmp_path.open("wb") as f:
                for chunk in response.iter_bytes(chunk_size=CHUNK_SIZE):
                    digest.update(chunk)
                    f.write(chunk)
        checksum: types.Sha256 = types.Sha256(digest.hexdigest())
        os.replace(tmp_path, dest_path)
        return checksum

    # ------------------------------------------------------------------------------------------------------------------
    def get_commit_history(self, limit: int = 20, before_seq: int | None = None) -> types.CommitHistoryPage:
        # the repo's commit history, newest first — pass a page's next_cursor as before_seq for the next page
        params: dict = {"limit": limit}
        if before_seq is not None:
            params["before_seq"] = before_seq
        response: httpx.Response = self._client.get(
            f"{self._base}/commits", params=params, headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.CommitHistoryPage = types.CommitHistoryPage.model_validate_json(response.text)
        return result

    # --- transaction lifecycle --------------------------------------------------------------------------------------

    # ------------------------------------------------------------------------------------------------------------------
    def begin_transaction(self, manifest: types.TransactionManifest) -> types.TxnUuid:
        # user and reason ride on the manifest — they're the transaction's intent, declared at begin time
        response: httpx.Response = self._client.post(f"{self._base}/transactions", json=manifest.model_dump(), headers=self._headers())
        self._raise_for_status(response)
        result: types.BeginTransactionResponse = types.BeginTransactionResponse.model_validate_json(
            response.text
        )
        return result.txn_uuid

    # ------------------------------------------------------------------------------------------------------------------
    def upload_file(self, txn_uuid: types.TxnUuid, rel_path: str, local_path: Path) -> types.FileMetadata:
        response: httpx.Response = self._client.put(
            f"{self._base}/transactions/{txn_uuid}/files/{rel_path}", content=iter_file_chunks(local_path), headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.FileMetadata = types.FileMetadata.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def upload_files(self, txn_uuid: types.TxnUuid, files: dict[str, Path]) -> list[types.FileMetadata]:
        # uploads into an already-open transaction; doesn't begin, commit, or abort it — that's the caller's own
        # call to make: begin_transaction() -> upload_files() -> commit() or abort()
        results: list[types.FileMetadata] = []
        for rel_path, local_path in files.items():
            results.append(self.upload_file(txn_uuid, rel_path, local_path))
        return results

    # ------------------------------------------------------------------------------------------------------------------
    def commit(self, txn_uuid: types.TxnUuid) -> types.CommitResponse:
        # no body — the reason was declared at begin time; the commit call only finalizes the transaction
        response: httpx.Response = self._client.post(
            f"{self._base}/transactions/{txn_uuid}/commit", headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.CommitResponse = types.CommitResponse.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def abort(self, txn_uuid: types.TxnUuid) -> None:
        response: httpx.Response = self._client.delete(f"{self._base}/transactions/{txn_uuid}", headers=self._headers())
        self._raise_for_status(response)

    # ------------------------------------------------------------------------------------------------------------------
    def revert(self, target_seq: int, user: str | None = None, reason: str | None = None) -> types.CommitResponse:
        body: types.RevertRequest = types.RevertRequest(target_seq=target_seq, user=user, reason=reason)
        response: httpx.Response = self._client.post(
            f"{self._base}/transactions/revert", json=body.model_dump(), headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.CommitResponse = types.CommitResponse.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_transaction_status(self, txn_uuid: types.TxnUuid) -> types.TransactionStatus:
        # tells a caller whether a transaction is still open or already committed — the way to learn the outcome
        # of a commit whose response was lost (retrying commit() itself is also safe: it's idempotent)
        response: httpx.Response = self._client.get(f"{self._base}/transactions/{txn_uuid}", headers=self._headers())
        self._raise_for_status(response)
        result: types.TransactionStatus = types.TransactionStatus.model_validate_json(response.text)
        return result

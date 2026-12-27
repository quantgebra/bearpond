from collections.abc import Iterator
import hashlib
import os
from pathlib import Path
from typing import NamedTuple

import httpx
from pydantic import TypeAdapter

from bearpond_protocol import batch_stream
from bearpond_protocol import types

CHUNK_SIZE: int = 1024 * 1024
_FILE_METADATA_LIST_ADAPTER: TypeAdapter[list[types.FileMetadata]] = TypeAdapter(list[types.FileMetadata])


# ======================================================================================================================
class BearpondError(Exception):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    pass


# ======================================================================================================================
class HashAndSize(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    sha256: types.Sha256
    size: int


# ----------------------------------------------------------------------------------------------------------------------
def hash_and_size(local_path: Path) -> HashAndSize:
    # stream the file in 1 MiB chunks so multi-GB files never buffer in memory
    digest: hashlib._Hash = hashlib.sha256()
    size: int = 0
    with local_path.open("rb") as file_handle:
        chunk: bytes = file_handle.read(CHUNK_SIZE)
        while chunk:
            digest.update(chunk)
            size += len(chunk)
            chunk = file_handle.read(CHUNK_SIZE)
    return HashAndSize(sha256=types.Sha256(digest.hexdigest()), size=size)


# ----------------------------------------------------------------------------------------------------------------------
def iter_file_chunks(local_path: Path) -> Iterator[bytes]:
    # request body generator for large single-file uploads
    with local_path.open("rb") as file_handle:
        chunk: bytes = file_handle.read(CHUNK_SIZE)
        while chunk:
            yield chunk
            chunk = file_handle.read(CHUNK_SIZE)


# ----------------------------------------------------------------------------------------------------------------------
def _iter_local_batch_frames(batch_files: list[tuple[str, Path]]) -> Iterator[batch_stream.BatchFrame]:
    for rel_path, local_path in batch_files:
        raw_bytes: bytes = local_path.read_bytes()
        yield batch_stream.make_frame_from_raw_bytes(rel_path, raw_bytes)


# ----------------------------------------------------------------------------------------------------------------------
def _partition_small_upload_batches(small_items: list[tuple[str, Path, int]]) -> list[list[tuple[str, Path]]]:
    # group small files into bounded batches by both file count and uncompressed byte budget
    batches: list[list[tuple[str, Path]]] = []
    current_batch: list[tuple[str, Path]] = []
    current_bytes: int = 0
    for rel_path, local_path, file_size in small_items:
        would_exceed_count: bool = len(current_batch) >= types.BATCH_MAX_FILES
        would_exceed_bytes: bool = len(current_batch) > 0 and (current_bytes + file_size > types.BATCH_MAX_BYTES)
        if would_exceed_count or would_exceed_bytes:
            batches.append(current_batch)
            current_batch = []
            current_bytes = 0
        current_batch.append((rel_path, local_path))
        current_bytes += file_size
    if current_batch:
        batches.append(current_batch)
    return batches


# ======================================================================================================================
class ServerClient:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def declare_files(files: dict[str, Path]) -> list[types.FileMetadata]:
        # compute local sha256 and byte length for each path without contacting the server
        declared: list[types.FileMetadata] = []
        for rel_path, local_path in files.items():
            hashed: HashAndSize = hash_and_size(local_path)
            declared.append(types.FileMetadata(path=rel_path, sha256=hashed.sha256, size=hashed.size))
        return declared

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if not response.is_success:
            response.read()
            detail: str
            try:
                detail = str(response.json().get("detail", response.text))
            except Exception:
                detail = response.text
            raise BearpondError(f"{response.status_code}: {detail}")

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        base_url: str,
        repo: str,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.token: str | None = token
        self._base: str = f"/repos/{repo}"
        default_timeout: httpx.Timeout = httpx.Timeout(connect=30.0, read=300.0, write=300.0, pool=30.0)
        self._client: httpx.Client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=default_timeout, transport=transport
        )

    # ------------------------------------------------------------------------------------------------------------------
    def __enter__(self) -> "ServerClient":
        self._check_protocol_version()
        return self

    # ------------------------------------------------------------------------------------------------------------------
    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------------------------------------------------------
    def close(self) -> None:
        self._client.close()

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

    # ------------------------------------------------------------------------------------------------------------------
    def rename_repository(self, old_name: str, new_name: str) -> types.RepositoryInfo:
        body: types.RenameRepositoryRequest = types.RenameRepositoryRequest(name=new_name)
        response: httpx.Response = self._client.patch(
            f"/repos/{old_name}", json=body.model_dump(), headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.RepositoryInfo = types.RepositoryInfo.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest(self, seq: int | None = None) -> types.Manifest:
        params: dict[str, int] = {}
        if seq is not None:
            params["seq"] = seq
        response: httpx.Response = self._client.get(f"{self._base}/manifest", params=params, headers=self._headers())

        manifest: types.Manifest = types.Manifest(seq=0, created_at=None, files=[])
        if response.status_code == 404:
            if seq is not None:
                self._raise_for_status(response)
        else:
            self._raise_for_status(response)
            manifest = types.Manifest.model_validate_json(response.text)
        return manifest

    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest_page(
        self,
        seq: int | None = None,
        limit: int = types.MANIFEST_PAGE_LIMIT,
        after_path: str | None = None,
    ) -> types.ManifestPage:
        params: dict[str, str | int] = {"limit": limit}
        if seq is not None:
            params["seq"] = seq
        if after_path is not None:
            params["after_path"] = after_path
        response: httpx.Response = self._client.get(
            f"{self._base}/manifest-page", params=params, headers=self._headers()
        )

        page: types.ManifestPage = types.ManifestPage(seq=0, created_at=None, files=[], next_cursor=None)
        if response.status_code == 404:
            if seq is not None:
                self._raise_for_status(response)
        else:
            self._raise_for_status(response)
            page = types.ManifestPage.model_validate_json(response.text)
        return page

    # ------------------------------------------------------------------------------------------------------------------
    def iter_manifest_pages(
        self, seq: int | None = None, limit: int = types.MANIFEST_PAGE_LIMIT
    ) -> Iterator[types.ManifestPage]:
        # pin the first page's seq across all subsequent pages so concurrent commits never tear the snapshot
        first_page: types.ManifestPage = self.get_manifest_page(seq=seq, limit=limit, after_path=None)
        yield first_page
        pinned_seq: int = first_page.seq
        cursor: str | None = first_page.next_cursor
        while cursor is not None:
            next_page: types.ManifestPage = self.get_manifest_page(seq=pinned_seq, limit=limit, after_path=cursor)
            yield next_page
            cursor = next_page.next_cursor

    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest_diff(self, from_seq: int, to_seq: int | None = None) -> types.ManifestDiff:
        params: dict[str, int] = {"from_seq": from_seq}
        if to_seq is not None:
            params["to_seq"] = to_seq
        response: httpx.Response = self._client.get(
            f"{self._base}/manifest-diff", params=params, headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.ManifestDiff = types.ManifestDiff.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def download_file(self, rel_path: str, dest_path: Path, seq: int | None = None) -> types.Sha256:
        # stream to a sibling temp file while hashing chunk by chunk, then atomically replace dest_path
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path = dest_path.with_suffix(dest_path.suffix + ".tmp")
        digest: hashlib._Hash = hashlib.sha256()
        params: dict[str, int] = {}
        if seq is not None:
            params["seq"] = seq
        with self._client.stream(
            "GET", f"{self._base}/files/{rel_path}", params=params, headers=self._headers()
        ) as response:
            self._raise_for_status(response)
            with tmp_path.open("wb") as file_handle:
                for chunk in response.iter_bytes(chunk_size=CHUNK_SIZE):
                    digest.update(chunk)
                    file_handle.write(chunk)
        checksum: types.Sha256 = types.Sha256(digest.hexdigest())
        os.replace(tmp_path, dest_path)
        return checksum

    # ------------------------------------------------------------------------------------------------------------------
    def download_files_batch(
        self,
        expected_files: list[types.FileMetadata],
        workdir: Path,
        seq: int | None = None,
    ) -> Iterator[types.FileMetadata]:
        # stream a batch of small files in one HTTP request, verifying each file's sha256 before atomic placement
        expected_by_path: dict[str, types.FileMetadata] = {}
        request_paths: list[str] = []
        for expected in expected_files:
            expected_by_path[expected.path] = expected
            request_paths.append(expected.path)

        body: types.BatchDownloadRequest = types.BatchDownloadRequest(paths=request_paths, seq=seq)
        received_count: int = 0
        with self._client.stream(
            "POST",
            f"{self._base}/files-batch",
            json=body.model_dump(),
            headers=self._headers(),
        ) as response:
            self._raise_for_status(response)
            try:
                for frame in batch_stream.iter_decoded_frames(response.iter_bytes(chunk_size=CHUNK_SIZE)):
                    expected_item: types.FileMetadata | None = expected_by_path.get(frame.path)
                    if expected_item is None:
                        raise BearpondError(f"unexpected path in batch download response: {frame.path}")
                    decoded: batch_stream.DecodedBatchFile = batch_stream.decode_and_verify_frame(frame)
                    if decoded.sha256 != expected_item.sha256:
                        raise BearpondError(f"checksum mismatch after fetching {frame.path}")
                    if decoded.raw_size != expected_item.size:
                        raise BearpondError(f"size mismatch after fetching {frame.path}")

                    dest_path: Path = workdir / frame.path
                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path: Path = dest_path.with_suffix(dest_path.suffix + ".tmp")
                    tmp_path.write_bytes(decoded.raw_bytes)
                    os.replace(tmp_path, dest_path)
                    received_count += 1
                    yield expected_item
            except batch_stream.BatchStreamError as error:
                raise BearpondError(str(error)) from error

        if received_count != len(expected_files):
            raise BearpondError(
                f"incomplete batch download: expected {len(expected_files)} file(s), received {received_count}"
            )

    # ------------------------------------------------------------------------------------------------------------------
    def get_commit_history(self, limit: int = 20, before_seq: int | None = None) -> types.CommitHistoryPage:
        params: dict[str, int] = {"limit": limit}
        if before_seq is not None:
            params["before_seq"] = before_seq
        response: httpx.Response = self._client.get(
            f"{self._base}/commits", params=params, headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.CommitHistoryPage = types.CommitHistoryPage.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def get_commit_summaries(
        self, limit: int = 20, before_seq: int | None = None
    ) -> types.CommitSummaryHistoryPage:
        params: dict[str, int] = {"limit": limit}
        if before_seq is not None:
            params["before_seq"] = before_seq
        response: httpx.Response = self._client.get(
            f"{self._base}/commit-summaries", params=params, headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.CommitSummaryHistoryPage = types.CommitSummaryHistoryPage.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def begin_transaction(self, manifest: types.TransactionManifest) -> types.TxnUuid:
        response: httpx.Response = self._client.post(
            f"{self._base}/transactions", json=manifest.model_dump(), headers=self._headers()
        )
        self._raise_for_status(response)
        result: types.BeginTransactionResponse = types.BeginTransactionResponse.model_validate_json(response.text)
        return result.txn_uuid

    # ------------------------------------------------------------------------------------------------------------------
    def upload_file(self, txn_uuid: types.TxnUuid, rel_path: str, local_path: Path) -> types.FileMetadata:
        response: httpx.Response = self._client.put(
            f"{self._base}/transactions/{txn_uuid}/files/{rel_path}",
            content=iter_file_chunks(local_path),
            headers=self._headers(),
        )
        self._raise_for_status(response)
        result: types.FileMetadata = types.FileMetadata.model_validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def upload_files_batch(
        self, txn_uuid: types.TxnUuid, batch_files: list[tuple[str, Path]]
    ) -> list[types.FileMetadata]:
        headers: dict[str, str] = self._headers()
        headers["Content-Type"] = "application/octet-stream"
        response: httpx.Response = self._client.post(
            f"{self._base}/transactions/{txn_uuid}/files-batch",
            content=batch_stream.iter_encoded_stream(_iter_local_batch_frames(batch_files)),
            headers=headers,
        )
        self._raise_for_status(response)
        result: list[types.FileMetadata] = _FILE_METADATA_LIST_ADAPTER.validate_json(response.text)
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def upload_files(self, txn_uuid: types.TxnUuid, files: dict[str, Path]) -> list[types.FileMetadata]:
        # upload into an open transaction without beginning, committing, or aborting it: batch small files and stream
        # large files individually
        small_items: list[tuple[str, Path, int]] = []
        large_items: list[tuple[str, Path]] = []
        for rel_path, local_path in files.items():
            file_size: int = local_path.stat().st_size
            if file_size < types.PACK_THRESHOLD_BYTES:
                small_items.append((rel_path, local_path, file_size))
            else:
                large_items.append((rel_path, local_path))

        results: list[types.FileMetadata] = []
        for batch in _partition_small_upload_batches(small_items):
            batch_uploaded: list[types.FileMetadata] = self.upload_files_batch(txn_uuid, batch)
            results.extend(batch_uploaded)
        for rel_path, local_path in large_items:
            results.append(self.upload_file(txn_uuid, rel_path, local_path))
        return results

    # ------------------------------------------------------------------------------------------------------------------
    def commit(self, txn_uuid: types.TxnUuid) -> types.CommitResponse:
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
        response: httpx.Response = self._client.get(f"{self._base}/transactions/{txn_uuid}", headers=self._headers())
        self._raise_for_status(response)
        result: types.TransactionStatus = types.TransactionStatus.model_validate_json(response.text)
        return result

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
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

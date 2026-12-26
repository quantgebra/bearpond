import bisect
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timezone
from typing import TypeVar

from sqlalchemy import exc as sqlalchemy_exc
from sqlalchemy import orm

from bearpond_protocol import batch_stream
from bearpond_protocol import types
from . import commit_record
from . import object_record
from . import object_store
from . import packed_object_record
from . import repo_record
from . import transaction
from . import transaction_declared_file_record
from . import transaction_record
from . import transaction_uploaded_file_record

# serializes the commits of this process, which is all that serializes them on SQLite; a database that has row locks
# serializes the commits of every process too, by locking the row of the repo
commit_lock: threading.Lock = threading.Lock()
_commit_lock: threading.Lock = commit_lock

# a file record carried in a transaction's sorted lists
F = TypeVar("F", types.FileMetadata, types.UpdatedFileMetadata)


# ======================================================================================================================
class RepositoryError(Exception):
    pass


# ======================================================================================================================
class Repository:
    
    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _sorted_unique(files: list[F], role: str) -> list[F]:
        # a transaction's file lists are sorted by path
        ordered: list[F] = sorted(files, key=lambda f: f.path)
        
        # once sorted, any duplicates would be right next to each other
        for prev, cur in zip(ordered, ordered[1:]):
            if prev.path == cur.path:
                raise transaction.TransactionValidationError(f"path {role} more than once: {cur.path}")
        return ordered
    
    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _find_by_path(files: list[F], rel_path: str) -> F | None:
        # the transaction's file lists are sorted by path, so a lookup is a binary search rather than a scan
        index: int = bisect.bisect_left(files, rel_path, key=lambda f: f.path)
        result: F | None = None
        if index < len(files) and files[index].path == rel_path:
            result = files[index]
        return result
    
    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _diff_manifests(
        current_files: list[types.FileMetadata], target_files: list[types.FileMetadata]
    ) -> types.TransactionManifest:
        # what a caller would need to add/remove/update to turn current_files into target_files
        current_by_path: dict[str, types.FileMetadata] = {f.path: f for f in current_files}
        target_by_path: dict[str, types.FileMetadata] = {f.path: f for f in target_files}
        
        added: list[types.FileMetadata] = []
        updated: list[types.UpdatedFileMetadata] = []
        for path, target_file in target_by_path.items():
            if path not in current_by_path:
                added.append(target_file)
            elif current_by_path[path].sha256 != target_file.sha256:
                updated_file: types.UpdatedFileMetadata = types.UpdatedFileMetadata(
                    path=path,
                    old_sha256=current_by_path[path].sha256,
                    old_size=current_by_path[path].size,
                    new_sha256=target_file.sha256,
                    new_size=target_file.size,
                )
                updated.append(updated_file)
        
        removed: list[types.FileMetadata] = []
        for path, current_file in current_by_path.items():
            if path not in target_by_path:
                removed.append(current_file)
        
        return types.TransactionManifest(added=added, removed=removed, updated=updated)
    
    # ------------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        name: str,
        session: orm.Session,
        obj_store: object_store.ObjectStore,
    ) -> None:
        # a repository is a namespace in the metadata tables, read and written in the session of the request that is
        # being served, which whoever made it commits. content-addressed objects live in a server-wide store shared
        # across repositories, so identical bytes are stored once regardless of repo.
        self.name: str = name
        self.session: orm.Session = session
        self.object_store: object_store.ObjectStore = obj_store
    
    # ------------------------------------------------------------------------------------------------------------------
    def begin_transaction(self, manifest: types.TransactionManifest) -> transaction.Transaction:
        # a transaction that neither adds nor removes nor updates anything isn't meaningful
        if not manifest.added and not manifest.removed and not manifest.updated:
            raise transaction.TransactionValidationError("transaction must add, remove, or update at least one file")
        
        # the transaction's canonical shape is path-sorted lists, matching the manifest and the commit record
        added: list[types.FileMetadata] = self._sorted_unique(manifest.added, "added")
        removed: list[types.FileMetadata] = self._sorted_unique(manifest.removed, "removed")
        updated: list[types.UpdatedFileMetadata] = self._sorted_unique(manifest.updated, "updated")
        
        # perform preliminary check to determine whether we should reject the Transaction right now
        # a path can only play one role in a single transaction
        added_paths: set[str] = {f.path for f in added}
        removed_paths: set[str] = {f.path for f in removed}
        updated_paths: set[str] = {f.path for f in updated}
        for overlap_path in added_paths & removed_paths:
            raise transaction.TransactionValidationError(
                f"path cannot be both added and removed: {overlap_path}"
            )
        for overlap_path in added_paths & updated_paths:
            raise transaction.TransactionValidationError(
                f"path cannot be both added and updated: {overlap_path}"
            )
        for overlap_path in removed_paths & updated_paths:
            raise transaction.TransactionValidationError(
                f"path cannot be both removed and updated: {overlap_path}"
            )
        
        # load existing live rows only for the paths declared in this transaction
        existing_by_path: dict[str, types.FileMetadata] = object_record.ObjectRecord.get_live_files_for_paths(
            self.session, self.name, added_paths | removed_paths | updated_paths
        )

        # verify removed paths
        for removed_file in removed:
            current_for_removal: types.FileMetadata | None = existing_by_path.get(removed_file.path)
            # a missing removal target means the client's view of the lake is stale
            if current_for_removal is None:
                raise transaction.TransactionConflictError(
                    f"cannot remove a path that doesn't exist in the lake: {removed_file.path}"
                )
            # the hash of existing path must match hash specified to be removed
            if current_for_removal.sha256 != removed_file.sha256:
                raise transaction.TransactionConflictError(
                    f"{removed_file.path} has changed since it was declared for removal — remove is only safe against the "
                    f"exact content that was observed"
                )
        
        # verify added paths
        for added_file in added:
            existing: types.FileMetadata | None = existing_by_path.get(added_file.path)
            # added path must not already exist in repository
            if existing is not None:
                if existing.sha256 == added_file.sha256:
                    # re-adding identical content would change nothing — a no-op commit is a malformed request
                    raise transaction.TransactionValidationError(
                        f"{added_file.path} already exists in the lake with identical content — re-adding it is a no-op"
                    )
                else:
                    raise transaction.TransactionConflictError(
                        f"{added_file.path} already exists in the lake with different content — "
                        f"remove it before adding new content"
                    )
        
        # verify updated paths
        for updated_file in updated:
            current_for_update: types.FileMetadata | None = existing_by_path.get(updated_file.path)
            # a missing update target means the client's view of the lake is stale
            if current_for_update is None:
                raise transaction.TransactionConflictError(
                    f"cannot update a path that doesn't exist in the lake: {updated_file.path}"
                )
            # the hash of the existing file must match the expected hash in the transaction
            if current_for_update.sha256 != updated_file.old_sha256:
                raise transaction.TransactionConflictError(
                    f"{updated_file.path} has changed since it was declared for update — update is only safe against the "
                    f"exact content that was observed"
                )
            # the hash of the existing file must NOT match the expected hash in the transaction
            if updated_file.old_sha256 == updated_file.new_sha256:
                raise transaction.TransactionValidationError(
                    f"{updated_file.path} old and new content are identical — updating it is a no-op"
                )
        
        # create the transaction in memory, then persist its state to the metadata store so it survives restarts
        # and can be loaded by any stateless server process. created_at is stamped by the server here — the client
        # never supplies it. user and reason are declared here too, at begin time — they're properties of the
        # transaction's intent, not of the commit call that finalizes it.
        result: transaction.Transaction = transaction.Transaction(
            txn_uuid=types.TxnUuid(uuid.uuid4().hex),
            created_at=datetime.now(timezone.utc).isoformat(),
            added=added,
            removed=removed,
            updated=updated,
            user=manifest.user,
            reason=manifest.reason,
        )
        
        # store the transaction in the MetadataStore
        transaction_record.TransactionRecord.add_transaction(self.session, self.name, result)
        
        # return the newly created Transaction object
        return result
    
    # ------------------------------------------------------------------------------------------------------------------
    def get_transaction(self, txn_uuid: types.TxnUuid) -> transaction.Transaction | None:
        # None means no open transaction has this id — the caller decides whether that is an error
        return transaction_record.TransactionRecord.get_transaction(self.session, self.name, txn_uuid)

    # ------------------------------------------------------------------------------------------------------------------
    def get_open_transaction_created_at(self, txn_uuid: types.TxnUuid) -> str | None:
        return transaction_record.TransactionRecord.get_created_at_by_txn_uuid(self.session, self.name, txn_uuid)
    
    # ------------------------------------------------------------------------------------------------------------------
    async def upload_file(
        self, txn: transaction.Transaction, rel_path: str, chunks: AsyncIterator[bytes]
    ) -> types.FileMetadata:
        # only files declared as added or updated in the original transaction manifest can be uploaded
        added_hit: types.FileMetadata | None = self._find_by_path(txn.added, rel_path)
        updated_hit: types.UpdatedFileMetadata | None = self._find_by_path(txn.updated, rel_path)
        if added_hit is not None:
            expected_sha256: types.Sha256 = added_hit.sha256
            expected_size: int = added_hit.size
        elif updated_hit is not None:
            expected_sha256 = updated_hit.new_sha256
            expected_size = updated_hit.new_size
        else:
            raise transaction.TransactionValidationError(
                f"path was not declared when the transaction was opened: {rel_path}"
            )
        
        # stream the bytes straight into the content-addressed object store. The store verifies both size and hash,
        # so a mismatch leaves nothing committed at the address.
        try:
            await self.object_store.upload(expected_sha256, chunks, expected_size)
        except object_store.ObjectStoreError as e:
            raise transaction.TransactionValidationError(str(e)) from e
        
        # record the upload so commit() can refuse if anything declared is still missing — one row per file,
        # so each upload is a cheap insert rather than a rewrite of the whole transaction record
        uploaded_file: types.FileMetadata = types.FileMetadata(
            path=rel_path, sha256=expected_sha256, size=expected_size
        )
        self._record_uploaded_file(txn, uploaded_file)
        
        # echo back what was stored so the caller can confirm size and hash match
        return uploaded_file

    # ------------------------------------------------------------------------------------------------------------------
    async def upload_file_by_txn_uuid(
        self, txn_uuid: types.TxnUuid, rel_path: str, chunks: AsyncIterator[bytes]
    ) -> types.FileMetadata:
        # validate transaction existence and fetch only this path's declared metadata without deserializing the full manifest
        if self.get_open_transaction_created_at(txn_uuid) is None:
            raise transaction.TransactionNotFoundError(f"unknown transaction: {txn_uuid}")
        declared: types.FileMetadata | None = (
            transaction_declared_file_record.TransactionDeclaredFileRecord.get_file_by_path(
                self.session, self.name, txn_uuid, rel_path
            )
        )
        if declared is None:
            raise transaction.TransactionValidationError(
                f"path was not declared when the transaction was opened: {rel_path}"
            )
        try:
            await self.object_store.upload(declared.sha256, chunks, declared.size)
        except object_store.ObjectStoreError as error:
            raise transaction.TransactionValidationError(str(error)) from error
        transaction_uploaded_file_record.TransactionUploadedFileRecord.record_file(
            self.session, self.name, txn_uuid, declared
        )
        return declared

    # ------------------------------------------------------------------------------------------------------------------
    async def upload_files_batch(
        self, txn: transaction.Transaction, chunks: AsyncIterator[bytes]
    ) -> list[types.FileMetadata]:
        # build expected metadata map for all added and updated paths declared by this transaction
        declared_by_path: dict[str, types.FileMetadata] = {}
        for added_file in txn.added:
            declared_by_path[added_file.path] = added_file
        for updated_file in txn.updated:
            declared_by_path[updated_file.path] = types.FileMetadata(
                path=updated_file.path, sha256=updated_file.new_sha256, size=updated_file.new_size
            )
        uploaded_files: list[types.FileMetadata] = await self._decode_pack_and_record_batch(
            txn.txn_uuid, chunks, declared_by_path
        )
        for each_uploaded in uploaded_files:
            self._merge_uploaded_in_memory(txn, each_uploaded)
        return uploaded_files

    # ------------------------------------------------------------------------------------------------------------------
    async def upload_files_batch_by_txn_uuid(
        self, txn_uuid: types.TxnUuid, chunks: AsyncIterator[bytes]
    ) -> list[types.FileMetadata]:
        # stateless HTTP batch upload path: verify open transaction by primary key and query only the batch's declared rows
        if self.get_open_transaction_created_at(txn_uuid) is None:
            raise transaction.TransactionNotFoundError(f"unknown transaction: {txn_uuid}")
        uploaded_files: list[types.FileMetadata] = await self._decode_pack_and_record_batch(
            txn_uuid, chunks, None
        )
        return uploaded_files
    
    # ------------------------------------------------------------------------------------------------------------------
    def commit(self, txn: transaction.Transaction) -> types.CommitResponse:
        # refuse to commit while any declared file hasn't actually been uploaded yet
        required_uploads: set[str] = {f.path for f in txn.added} | {f.path for f in txn.updated}
        missing: set[str] = required_uploads - {f.path for f in txn.uploaded}
        if missing:
            raise transaction.TransactionValidationError(f"declared files not yet uploaded: {sorted(missing)}")
        
        with _commit_lock:
            # objects were placed during upload; commit verifies in one batched check that all remain present
            needed_addresses: set[types.Sha256] = set()
            for added_file in txn.added:
                needed_addresses.add(added_file.sha256)
            for updated_file in txn.updated:
                needed_addresses.add(updated_file.new_sha256)
            present_addresses: set[types.Sha256] = self.object_store.find_present_addresses(
                needed_addresses, self.session
            )
            for added_file in txn.added:
                if added_file.sha256 not in present_addresses:
                    raise transaction.TransactionConflictError(
                        f"uploaded object missing from store: {added_file.path}"
                    )
            for updated_file in txn.updated:
                if updated_file.new_sha256 not in present_addresses:
                    raise transaction.TransactionConflictError(
                        f"uploaded object missing from store: {updated_file.path}"
                    )
            
            # the commit point: one atomic metadata transaction flips every pointer. Idempotent by txn_uuid,
            # so a client that lost the response can safely retry. user and reason come from the transaction
            # as declared at begin time.
            record: types.CommitRecord = self._record_commit(txn)
            
            # the transaction state has served its purpose
            transaction_record.TransactionRecord.delete_by_txn_uuid(self.session, self.name, txn.txn_uuid)
        
        # report the manifest version this commit produced and how many files were added/removed/updated
        result: types.CommitResponse = types.CommitResponse(
            seq=record.seq,
            files_added_count=len(txn.added),
            files_removed_count=len(txn.removed),
            files_updated_count=len(txn.updated),
        )
        return result
    
    # ------------------------------------------------------------------------------------------------------------------
    def get_commit_response(self, txn_uuid: types.TxnUuid) -> types.CommitResponse | None:
        # a transaction's state is deleted once it commits, so a retried commit (e.g. its response was lost to a
        # crash or timeout) is answered from the commit summary instead. None means no commit has this txn_uuid
        prior: types.CommitSummary | None = commit_record.CommitRecord.get_commit_summary_by_txn_uuid(
            self.session, self.name, txn_uuid
        )
        result: types.CommitResponse | None = None
        if prior is not None:
            result = types.CommitResponse(
                seq=prior.seq,
                files_added_count=prior.files_added_count,
                files_removed_count=prior.files_removed_count,
                files_updated_count=prior.files_updated_count,
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def abort(self, txn: transaction.Transaction) -> None:
        # objects uploaded for this transaction are left in the store as orphans until garbage collection reclaims any
        # object not referenced by a committed manifest; this keeps abort simple and stateless
        transaction_record.TransactionRecord.delete_by_txn_uuid(self.session, self.name, txn.txn_uuid)

    # ------------------------------------------------------------------------------------------------------------------
    def abort_by_txn_uuid(self, txn_uuid: types.TxnUuid) -> None:
        if self.get_open_transaction_created_at(txn_uuid) is not None:
            transaction_record.TransactionRecord.delete_by_txn_uuid(self.session, self.name, txn_uuid)
    
    # ------------------------------------------------------------------------------------------------------------------
    def get_current_seq(self) -> int:
        # the version of the lake now, 0 while nothing has been committed
        return commit_record.CommitRecord.get_current_seq(self.session, self.name)
    
    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest(self, seq: int) -> types.Manifest | None:
        # the lake as of the given seq: everything added at or before it and not yet removed by then. Returns None for
        # a seq with no commit record (0 — the never-committed state — or beyond the current seq). Every recorded commit
        # advances the seq exactly once, so each seq has exactly one commit record, and its time is the manifest's.
        committed_at: str | None = commit_record.CommitRecord.get_committed_at_by_seq(self.session, self.name, seq)
        manifest: types.Manifest | None = None
        if committed_at is not None:
            files: list[types.FileMetadata] = object_record.ObjectRecord.get_files_as_of_seq(
                self.session, self.name, seq
            )
            manifest = types.Manifest(seq=seq, created_at=committed_at, files=files)
        return manifest

    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest_page(self, seq: int, limit: int, after_path: str | None = None) -> types.ManifestPage | None:
        committed_at: str | None = commit_record.CommitRecord.get_committed_at_by_seq(self.session, self.name, seq)
        page: types.ManifestPage | None = None
        if committed_at is not None:
            rows: object_record.ManifestPageRows = object_record.ObjectRecord.get_manifest_page_as_of_seq(
                self.session, self.name, seq, limit, after_path
            )
            page = types.ManifestPage(
                seq=seq,
                created_at=committed_at,
                files=rows.files,
                next_cursor=rows.next_cursor,
            )
        return page

    # ------------------------------------------------------------------------------------------------------------------
    def get_manifest_diff(self, from_seq: int, to_seq: int) -> types.ManifestDiff | None:
        if from_seq < 0 or to_seq < from_seq:
            raise transaction.TransactionValidationError(
                f"invalid manifest diff range: from_seq={from_seq}, to_seq={to_seq}"
            )

        diff: types.ManifestDiff | None = None
        if to_seq == 0:
            if self.get_current_seq() == 0:
                diff = types.ManifestDiff(from_seq=0, to_seq=0, created_at=None, upserted=[], removed_paths=[])
        else:
            to_committed_at: str | None = commit_record.CommitRecord.get_committed_at_by_seq(
                self.session, self.name, to_seq
            )
            from_valid: bool = True
            if from_seq > 0:
                from_valid = (
                    commit_record.CommitRecord.get_committed_at_by_seq(self.session, self.name, from_seq) is not None
                )
            if to_committed_at is not None and from_valid:
                if from_seq == to_seq:
                    diff = types.ManifestDiff(
                        from_seq=from_seq,
                        to_seq=to_seq,
                        created_at=to_committed_at,
                        upserted=[],
                        removed_paths=[],
                    )
                else:
                    rows: object_record.ManifestDiffRows = object_record.ObjectRecord.get_manifest_diff(
                        self.session, self.name, from_seq, to_seq
                    )
                    diff = types.ManifestDiff(
                        from_seq=from_seq,
                        to_seq=to_seq,
                        created_at=to_committed_at,
                        upserted=rows.upserted,
                        removed_paths=rows.removed_paths,
                    )
        return diff

    # ------------------------------------------------------------------------------------------------------------------
    def prepare_batch_download(self, paths: list[str], seq: int | None = None) -> Iterator[bytes]:
        if seq is not None:
            if commit_record.CommitRecord.get_committed_at_by_seq(self.session, self.name, seq) is None:
                raise FileNotFoundInRepositoryError(f"no manifest for seq {seq}")

        found_by_path: dict[str, types.FileMetadata] = object_record.ObjectRecord.get_files_for_paths_as_of_seq(
            self.session, self.name, paths, seq
        )
        ordered_items: list[types.FileMetadata] = []
        needed_addresses: set[types.Sha256] = set()
        for rel_path in paths:
            item: types.FileMetadata | None = found_by_path.get(rel_path)
            if item is None:
                raise FileNotFoundInRepositoryError(f"file not found: {rel_path}")
            ordered_items.append(item)
            needed_addresses.add(item.sha256)

        packed_by_sha256: dict[types.Sha256, packed_object_record.PackedSlice] = (
            packed_object_record.PackedObjectRecord.get_by_sha256_many(self.session, needed_addresses)
        )
        frame_iter: Iterator[batch_stream.BatchFrame] = self.object_store.iter_stored_payloads(
            ordered_items, packed_by_sha256
        )
        return batch_stream.iter_encoded_stream(frame_iter)
    
    # ------------------------------------------------------------------------------------------------------------------
    def revert(self, target_seq: int, user: str | None = None, reason: str | None = None) -> types.CommitResponse:
        # resolve the current and target states; get_manifest returns None for any seq with no real commit record
        current_manifest: types.Manifest | None = self.get_manifest(self.get_current_seq())
        target_manifest: types.Manifest | None = self.get_manifest(target_seq)
        if target_manifest is None:
            raise transaction.TransactionValidationError(f"no such manifest version: {target_seq}")
        
        # what would need to change to make the current state match the target version
        current_files: list[types.FileMetadata] = current_manifest.files if current_manifest is not None else []
        diff: types.TransactionManifest = self._diff_manifests(current_files, target_manifest.files)
        
        # historical content is normally retained forever, but a future GC could reclaim something no longer live
        # at any retained seq — this is the one place that would surface as a revert failure rather than corruption
        revert_addresses: set[types.Sha256] = set()
        for added_file in diff.added:
            revert_addresses.add(added_file.sha256)
        for updated_file in diff.updated:
            revert_addresses.add(updated_file.new_sha256)
        present_for_revert: set[types.Sha256] = self.object_store.find_present_addresses(revert_addresses, self.session)
        for added_file in diff.added:
            if added_file.sha256 not in present_for_revert:
                raise transaction.TransactionValidationError(
                    f"cannot revert: content for {added_file.path} is no longer available"
                )
        for updated_file in diff.updated:
            if updated_file.new_sha256 not in present_for_revert:
                raise transaction.TransactionValidationError(
                    f"cannot revert: content for {updated_file.path} is no longer available"
                )
        
        # drive the standard begin/commit lifecycle exactly as a client would, reusing every existing conflict
        # check for free — but skip the upload step, since the content is already resident (verified above)
        manifest: types.TransactionManifest = types.TransactionManifest(
            added=diff.added, removed=diff.removed, updated=diff.updated, user=user, reason=reason,
        )
        txn: transaction.Transaction = self.begin_transaction(manifest)
        resident_uploads: list[types.FileMetadata] = list(txn.added)
        for updated_file in txn.updated:
            resident_uploads.append(
                types.FileMetadata(
                    path=updated_file.path, sha256=updated_file.new_sha256, size=updated_file.new_size
                )
            )
        if resident_uploads:
            transaction_uploaded_file_record.TransactionUploadedFileRecord.record_files(
                self.session, self.name, txn.txn_uuid, resident_uploads
            )
            txn.uploaded = sorted(resident_uploads, key=lambda f: f.path)

        return self.commit(txn)

    # ------------------------------------------------------------------------------------------------------------------
    async def _decode_pack_and_record_batch(
        self,
        txn_uuid: types.TxnUuid,
        chunks: AsyncIterator[bytes],
        preloaded_declared: dict[str, types.FileMetadata] | None,
    ) -> list[types.FileMetadata]:
        raw_decoded: list[batch_stream.DecodedBatchFile] = []
        streamed_paths: set[str] = set()
        try:
            async for frame in batch_stream.aiter_decoded_frames(chunks):
                decoded: batch_stream.DecodedBatchFile = batch_stream.decode_and_verify_frame(frame)
                raw_decoded.append(decoded)
                streamed_paths.add(decoded.path)
        except batch_stream.BatchStreamError as error:
            raise transaction.TransactionValidationError(str(error)) from error

        declared_by_path: dict[str, types.FileMetadata]
        if preloaded_declared is not None:
            declared_by_path = preloaded_declared
        else:
            declared_by_path = transaction_declared_file_record.TransactionDeclaredFileRecord.get_files_for_paths(
                self.session, self.name, txn_uuid, streamed_paths
            )

        uploaded_files: list[types.FileMetadata] = []
        for decoded_entry in raw_decoded:
            expected: types.FileMetadata | None = declared_by_path.get(decoded_entry.path)
            if expected is None:
                raise transaction.TransactionValidationError(
                    f"path was not declared when the transaction was opened: {decoded_entry.path}"
                )
            if decoded_entry.sha256 != expected.sha256:
                raise transaction.TransactionValidationError(
                    f"sha256 mismatch for {decoded_entry.path}: expected {expected.sha256}, got {decoded_entry.sha256}"
                )
            if decoded_entry.raw_size != expected.size:
                raise transaction.TransactionValidationError(
                    f"uploaded size does not match declared size for {decoded_entry.path}: "
                    f"expected {expected.size}, got {decoded_entry.raw_size}"
                )
            uploaded_files.append(expected)

        candidate_addresses: set[types.Sha256] = set()
        for decoded_entry in raw_decoded:
            candidate_addresses.add(decoded_entry.sha256)
        present_addresses: set[types.Sha256] = self.object_store.find_present_addresses(
            candidate_addresses, self.session
        )

        pack_inputs: list[object_store.PackEntryInput] = []
        for decoded_entry in raw_decoded:
            if decoded_entry.sha256 not in present_addresses:
                pack_inputs.append(
                    object_store.PackEntryInput(
                        sha256=decoded_entry.sha256,
                        raw_size=decoded_entry.raw_size,
                        codec=decoded_entry.codec,
                        stored_payload=decoded_entry.stored_payload,
                    )
                )

        if pack_inputs:
            slices: list[packed_object_record.PackedSlice] = self.object_store.write_pack(pack_inputs)
            packed_object_record.PackedObjectRecord.record_slices(self.session, slices)

        if uploaded_files:
            transaction_uploaded_file_record.TransactionUploadedFileRecord.record_files(
                self.session, self.name, txn_uuid, uploaded_files
            )
        return uploaded_files
    
    # ------------------------------------------------------------------------------------------------------------------
    def _record_uploaded_file(self, txn: transaction.Transaction, uploaded_file: types.FileMetadata) -> None:
        # the database is the system of record for what has been uploaded
        transaction_uploaded_file_record.TransactionUploadedFileRecord.record_file(
            self.session, self.name, txn.txn_uuid, uploaded_file
        )
        self._merge_uploaded_in_memory(txn, uploaded_file)

    # ------------------------------------------------------------------------------------------------------------------
    def _merge_uploaded_in_memory(self, txn: transaction.Transaction, uploaded_file: types.FileMetadata) -> None:
        # keep the in-memory transaction in step so the caller can commit the same object — the list stays sorted by
        # path with one entry per path, matching what the store returns on load
        index: int = bisect.bisect_left(txn.uploaded, uploaded_file.path, key=lambda f: f.path)
        if index < len(txn.uploaded) and txn.uploaded[index].path == uploaded_file.path:
            txn.uploaded[index] = uploaded_file
        else:
            txn.uploaded.insert(index, uploaded_file)

    
    # ------------------------------------------------------------------------------------------------------------------
    def _record_commit(self, txn: transaction.Transaction) -> types.CommitRecord:
        # the commit point: every pointer flips, and the commit is chained onto the history, in the one transaction of
        # the request. Idempotent by txn_uuid, so a client that lost the response can safely retry.
        # the repo is locked first, so that the checks below and the changes they guard are one atomic unit: a
        # concurrent commit can't slip between check and act
        if repo_record.RepoRecord.get_locked_by_name(self.session, self.name) is None:
            raise RepositoryNotFoundError(f"unknown repository: {self.name}")
        
        # a commit that already recorded itself is a retry after a lost response — answer with the original record
        result: types.CommitRecord | None = commit_record.CommitRecord.get_commit_by_txn_uuid(
            self.session, self.name, txn.txn_uuid
        )
        if result is None:
            self._check_commit_against_lake(txn)
            result = self._write_commit(txn)
        return result
    
    # ------------------------------------------------------------------------------------------------------------------
    def _check_commit_against_lake(self, txn: transaction.Transaction) -> None:
        # a path can only be in one of added, removed, or updated within a single commit
        added_paths: set[str] = {f.path for f in txn.added}
        removed_paths: set[str] = {f.path for f in txn.removed}
        updated_paths: set[str] = {f.path for f in txn.updated}
        for path in added_paths & removed_paths:
            raise transaction.TransactionValidationError(f"path cannot be both added and removed: {path}")
        for path in added_paths & updated_paths:
            raise transaction.TransactionValidationError(f"path cannot be both added and updated: {path}")
        for path in removed_paths & updated_paths:
            raise transaction.TransactionValidationError(f"path cannot be both removed and updated: {path}")

        # load only the paths touched by this transaction rather than the entire live lake
        current_path_2_metadata: dict[str, types.FileMetadata] = object_record.ObjectRecord.get_live_files_for_paths(
            self.session, self.name, added_paths | removed_paths | updated_paths
        )
        
        # an added path must not be live at all — different content is a conflict against the lake, identical content
        # is a no-op validation failure, and both are rejected: every recorded commit changes the lake by construction
        for added_file in txn.added:
            if added_file.path in current_path_2_metadata:
                if current_path_2_metadata[added_file.path].sha256 == added_file.sha256:
                    raise transaction.TransactionValidationError(
                        f"{added_file.path} already exists in the lake with identical content — re-adding it is a no-op"
                    )
                else:
                    raise transaction.TransactionConflictError(
                        f"{added_file.path} already exists in the lake with different content — "
                        f"remove it before adding new content"
                    )
        
        # a removal is only safe against the exact content the client observed when it decided to remove
        for removed_file in txn.removed:
            if removed_file.path not in current_path_2_metadata:
                raise transaction.TransactionConflictError(f"path to remove no longer exists: {removed_file.path}")
            if current_path_2_metadata[removed_file.path].sha256 != removed_file.sha256:
                raise transaction.TransactionConflictError(
                    f"{removed_file.path} has changed since it was declared for removal — "
                    f"remove is only safe against the exact content that was observed"
                )
        
        # an update is only safe against the exact content the client observed, and the new content must actually be
        # different — otherwise the commit would be a no-op
        for updated_file in txn.updated:
            if updated_file.path not in current_path_2_metadata:
                raise transaction.TransactionConflictError(f"path to update no longer exists: {updated_file.path}")
            if current_path_2_metadata[updated_file.path].sha256 != updated_file.old_sha256:
                raise transaction.TransactionConflictError(
                    f"{updated_file.path} has changed since it was declared for update — "
                    f"update is only safe against the exact content that was observed"
                )
            if updated_file.old_sha256 == updated_file.new_sha256:
                raise transaction.TransactionValidationError(
                    f"{updated_file.path} old and new content are identical — updating it is a no-op"
                )
    
    # ------------------------------------------------------------------------------------------------------------------
    def _write_commit(self, txn: transaction.Transaction) -> types.CommitRecord:
        # the checks guarantee this commit changes the mapping, so the seq always advances; the head of the chain
        # becomes this commit's parent, binding it to the full history behind it
        committed_at: str = datetime.now(timezone.utc).isoformat()
        seq: int = commit_record.CommitRecord.get_current_seq(self.session, self.name) + 1
        parent_commit_hash: str | None = commit_record.CommitRecord.get_head_commit_hash(self.session, self.name)
        commit_hash: str = commit_record.CommitRecord.compute_commit_hash(
            parent_commit_hash, seq, committed_at, txn.added, txn.removed, txn.updated, txn.user, txn.reason
        )
        
        # flip the pointers in bulk: mark removed and updated live rows as removed first, then insert new live rows
        paths_to_remove: list[str] = []
        for removed_file in txn.removed:
            paths_to_remove.append(removed_file.path)
        for updated_file in txn.updated:
            paths_to_remove.append(updated_file.path)
        object_record.ObjectRecord.remove_live_files(self.session, self.name, paths_to_remove, txn.txn_uuid, seq)

        files_to_add: list[types.FileMetadata] = list(txn.added)
        for updated_file in txn.updated:
            files_to_add.append(
                types.FileMetadata(
                    path=updated_file.path, sha256=updated_file.new_sha256, size=updated_file.new_size
                )
            )
        object_record.ObjectRecord.add_live_files(self.session, self.name, files_to_add, txn.txn_uuid, seq)
        
        result: types.CommitRecord = types.CommitRecord(
            commit_hash=commit_hash,
            parent_commit_hash=parent_commit_hash,
            txn_uuid=txn.txn_uuid,
            seq=seq,
            committed_at=committed_at,
            created_at=txn.created_at,
            added=txn.added,
            removed=txn.removed,
            updated=txn.updated,
            user=txn.user,
            reason=txn.reason,
        )
        try:
            commit_record.CommitRecord.add_commit(self.session, self.name, result)
        except sqlalchemy_exc.IntegrityError as error:
            raise transaction.TransactionConflictError(
                f"another commit landed in the meantime: {error.orig}"
            ) from error
        return result


# ======================================================================================================================
class RepositoryNotFoundError(RepositoryError):
    pass


# ======================================================================================================================
class RepositoryExistsError(RepositoryError):
    pass


# ======================================================================================================================
class InvalidRepositoryNameError(RepositoryError):
    pass


# ======================================================================================================================
class FileNotFoundInRepositoryError(RepositoryError):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    pass

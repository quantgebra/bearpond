from collections.abc import AsyncIterator, Iterator
import hashlib
import os
from pathlib import Path
from typing import BinaryIO, NamedTuple
import uuid
import zlib

from sqlalchemy import orm

from bearpond_protocol import batch_stream
from bearpond_protocol import types
from . import packed_object_record
from . import utils

PACKS_DIR_NAME: str = "packs"


# ======================================================================================================================
class ObjectStoreError(Exception):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    pass


# ======================================================================================================================
class PackEntryInput(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    sha256: types.Sha256
    raw_size: int
    codec: int
    stored_payload: bytes


# ======================================================================================================================
class StoredObjectPayload(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    codec: int
    payload: bytes
    raw_size: int


# ======================================================================================================================
class ObjectStore:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, objects_root: Path) -> None:
        self.objects_root: Path = objects_root

    # ------------------------------------------------------------------------------------------------------------------
    def get_location_for_address(self, address: types.Sha256) -> Path:
        # one level of fanout (objects/ab/abcdef...) so a large lake doesn't pile every loose object into one directory
        return self.objects_root / address[:2] / address

    # ------------------------------------------------------------------------------------------------------------------
    def get_pack_location(self, pack_id: str) -> Path:
        return self.objects_root / PACKS_DIR_NAME / f"{pack_id}.pack"

    # ------------------------------------------------------------------------------------------------------------------
    def has_loose_address(self, address: types.Sha256) -> bool:
        return self.get_location_for_address(address).is_file()

    # ------------------------------------------------------------------------------------------------------------------
    def contains_address(self, address: types.Sha256, session: orm.Session | None = None) -> bool:
        result: bool = self.has_loose_address(address)
        if not result and session is not None:
            packed_slice: packed_object_record.PackedSlice | None = packed_object_record.PackedObjectRecord.get_by_sha256(
                session, address
            )
            if packed_slice is not None:
                result = self.get_pack_location(packed_slice.pack_id).is_file()
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def find_present_addresses(self, addresses: set[types.Sha256], session: orm.Session) -> set[types.Sha256]:
        present: set[types.Sha256] = set()
        remaining: set[types.Sha256] = set()
        for address in addresses:
            if self.has_loose_address(address):
                present.add(address)
            else:
                remaining.add(address)

        if remaining:
            packed_map: dict[types.Sha256, packed_object_record.PackedSlice] = (
                packed_object_record.PackedObjectRecord.get_by_sha256_many(session, remaining)
            )
            verified_pack_ids: dict[str, bool] = {}
            for address, packed_slice in packed_map.items():
                if packed_slice.pack_id not in verified_pack_ids:
                    verified_pack_ids[packed_slice.pack_id] = self.get_pack_location(packed_slice.pack_id).is_file()
                if verified_pack_ids[packed_slice.pack_id]:
                    present.add(address)
        return present

    # ------------------------------------------------------------------------------------------------------------------
    async def upload(self, address: types.Sha256, stream: AsyncIterator[bytes], expected_size: int) -> None:
        # stream content to a sibling temp file while verifying size and sha256 before publishing at its address
        dest_path: Path = self.get_location_for_address(address)
        tmp_path: Path = dest_path.with_suffix(dest_path.suffix + ".tmp")

        size: int = 0
        digest: hashlib._Hash = hashlib.sha256()
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        with tmp_path.open("wb") as file_handle:
            async for chunk in stream:
                size += len(chunk)
                digest.update(chunk)
                file_handle.write(chunk)
            file_handle.flush()
            os.fsync(file_handle.fileno())

        actual_address: types.Sha256 = types.Sha256(digest.hexdigest())
        if actual_address != address:
            tmp_path.unlink(missing_ok=True)
            raise ObjectStoreError(f"sha256 mismatch: expected {address}, got {actual_address}")
        if size != expected_size:
            tmp_path.unlink(missing_ok=True)
            raise ObjectStoreError(
                f"uploaded size does not match declared size for {address}: expected {expected_size}, got {size}"
            )

        if dest_path.exists():
            tmp_path.unlink(missing_ok=True)
        else:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp_path, dest_path)
            utils.fsync_dir(dest_path.parent)

    # ------------------------------------------------------------------------------------------------------------------
    def write_pack(self, entries: list[PackEntryInput]) -> list[packed_object_record.PackedSlice]:
        # write all distinct small objects of a batch sequentially into one immutable packfile with a single fsync
        slices: list[packed_object_record.PackedSlice] = []
        if entries:
            pack_id: str = uuid.uuid4().hex
            dest_path: Path = self.get_pack_location(pack_id)
            tmp_path: Path = dest_path.with_suffix(".pack.tmp")
            dest_path.parent.mkdir(parents=True, exist_ok=True)

            seen_addresses: set[types.Sha256] = set()
            current_offset: int = 0
            with tmp_path.open("wb") as file_handle:
                for entry in entries:
                    if entry.sha256 not in seen_addresses:
                        seen_addresses.add(entry.sha256)
                        stored_len: int = len(entry.stored_payload)
                        file_handle.write(entry.stored_payload)
                        slices.append(
                            packed_object_record.PackedSlice(
                                sha256=entry.sha256,
                                pack_id=pack_id,
                                offset=current_offset,
                                stored_size=stored_len,
                                raw_size=entry.raw_size,
                                codec=entry.codec,
                            )
                        )
                        current_offset += stored_len
                file_handle.flush()
                os.fsync(file_handle.fileno())

            os.replace(tmp_path, dest_path)
            utils.fsync_dir(dest_path.parent)
        return slices

    # ------------------------------------------------------------------------------------------------------------------
    def read_stored_payload(
        self,
        address: types.Sha256,
        packed_slice: packed_object_record.PackedSlice | None,
    ) -> StoredObjectPayload:
        # read a packed slice directly without decompressing, or fall back to reading the loose object file
        result: StoredObjectPayload
        if packed_slice is not None:
            pack_path: Path = self.get_pack_location(packed_slice.pack_id)
            if not pack_path.is_file():
                raise ObjectStoreError(f"missing packfile {packed_slice.pack_id} for object {address}")
            payload_bytes: bytes = self._read_pack_slice_bytes(pack_path, packed_slice.offset, packed_slice.stored_size)
            result = StoredObjectPayload(
                codec=packed_slice.codec,
                payload=payload_bytes,
                raw_size=packed_slice.raw_size,
            )
        else:
            loose_path: Path = self.get_location_for_address(address)
            if not loose_path.is_file():
                raise ObjectStoreError(f"missing object {address}")
            raw_bytes: bytes = loose_path.read_bytes()
            result = StoredObjectPayload(
                codec=batch_stream.CODEC_RAW,
                payload=raw_bytes,
                raw_size=len(raw_bytes),
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def iter_stored_payloads(
        self,
        items: list[types.FileMetadata],
        packed_by_sha256: dict[types.Sha256, packed_object_record.PackedSlice],
    ) -> Iterator[batch_stream.BatchFrame]:
        # keep each referenced packfile open across the batch so thousands of slices reuse one file descriptor
        open_packs: dict[str, BinaryIO] = {}
        try:
            for item in items:
                packed_slice: packed_object_record.PackedSlice | None = packed_by_sha256.get(item.sha256)
                if packed_slice is not None:
                    pack_handle: BinaryIO | None = open_packs.get(packed_slice.pack_id)
                    if pack_handle is None:
                        pack_path: Path = self.get_pack_location(packed_slice.pack_id)
                        if not pack_path.is_file():
                            raise ObjectStoreError(f"missing packfile {packed_slice.pack_id} for object {item.sha256}")
                        pack_handle = pack_path.open("rb")
                        open_packs[packed_slice.pack_id] = pack_handle
                    pack_handle.seek(packed_slice.offset)
                    slice_bytes: bytes = pack_handle.read(packed_slice.stored_size)
                    if len(slice_bytes) != packed_slice.stored_size:
                        raise ObjectStoreError(
                            f"truncated packfile read from {packed_slice.pack_id} at offset {packed_slice.offset}"
                        )
                    yield batch_stream.BatchFrame(
                        path=item.path,
                        sha256=item.sha256,
                        raw_size=packed_slice.raw_size,
                        codec=packed_slice.codec,
                        payload=slice_bytes,
                    )
                else:
                    loose_path: Path = self.get_location_for_address(item.sha256)
                    if not loose_path.is_file():
                        raise ObjectStoreError(f"missing object {item.sha256}")
                    raw_bytes: bytes = loose_path.read_bytes()
                    yield batch_stream.BatchFrame(
                        path=item.path,
                        sha256=item.sha256,
                        raw_size=len(raw_bytes),
                        codec=batch_stream.CODEC_RAW,
                        payload=raw_bytes,
                    )
        finally:
            for handle in open_packs.values():
                handle.close()

    # ------------------------------------------------------------------------------------------------------------------
    def read_raw_bytes(self, address: types.Sha256, session: orm.Session) -> bytes:
        # return uncompressed object bytes for single-file HTTP responses when an object lives inside a packfile
        result: bytes
        loose_path: Path = self.get_location_for_address(address)
        if loose_path.is_file():
            result = loose_path.read_bytes()
        else:
            packed_slice: packed_object_record.PackedSlice | None = packed_object_record.PackedObjectRecord.get_by_sha256(
                session, address
            )
            if packed_slice is None:
                raise ObjectStoreError(f"missing object {address}")
            stored: StoredObjectPayload = self.read_stored_payload(address, packed_slice)
            if stored.codec == batch_stream.CODEC_RAW:
                result = stored.payload
            elif stored.codec == batch_stream.CODEC_ZLIB:
                result = zlib.decompress(stored.payload)
            else:
                raise ObjectStoreError(f"unsupported pack codec {stored.codec} for object {address}")
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def _read_pack_slice_bytes(self, pack_path: Path, offset: int, stored_size: int) -> bytes:
        with pack_path.open("rb") as file_handle:
            file_handle.seek(offset)
            data: bytes = file_handle.read(stored_size)
        if len(data) != stored_size:
            raise ObjectStoreError(
                f"truncated packfile read from {pack_path.name} at offset {offset}: "
                f"expected {stored_size} bytes, got {len(data)}"
            )
        return data

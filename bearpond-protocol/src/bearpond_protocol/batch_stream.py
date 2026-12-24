from collections.abc import AsyncIterator, Iterable, Iterator
import hashlib
import struct
from typing import NamedTuple
import zlib

from . import types

STREAM_MAGIC_BYTES: bytes = b"BPB1"
EOF_PATH_LENGTH_BYTES: bytes = b"\x00\x00"
CODEC_RAW: int = 0
CODEC_ZLIB: int = 1
ZLIB_COMPRESSION_LEVEL: int = 6

# frame body header following the 2-byte path length: stored_size (u32), raw_size (u64), codec (u8), sha256 (32 bytes)
_FRAME_META_STRUCT: struct.Struct = struct.Struct(">IQB32s")
_PATH_LEN_STRUCT: struct.Struct = struct.Struct(">H")


# ======================================================================================================================
class BatchStreamError(Exception):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    pass


# ======================================================================================================================
class BatchFrame(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    sha256: types.Sha256
    raw_size: int
    codec: int
    payload: bytes


# ======================================================================================================================
class DecodedBatchFile(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    path: str
    sha256: types.Sha256
    raw_size: int
    codec: int
    stored_payload: bytes
    raw_bytes: bytes


# ======================================================================================================================
class CompressedPayload(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    codec: int
    payload: bytes


# ======================================================================================================================
class _ByteAccumulator:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self) -> None:
        self._buffer: bytearray = bytearray()
        self._offset: int = 0

    # ------------------------------------------------------------------------------------------------------------------
    def available_byte_count(self) -> int:
        return len(self._buffer) - self._offset

    # ------------------------------------------------------------------------------------------------------------------
    def append(self, chunk: bytes) -> None:
        if chunk:
            if self._offset > 65536 and self._offset * 2 >= len(self._buffer):
                del self._buffer[: self._offset]
                self._offset = 0
            self._buffer.extend(chunk)

    # ------------------------------------------------------------------------------------------------------------------
    def take(self, byte_count: int) -> bytes:
        if self.available_byte_count() < byte_count:
            raise BatchStreamError(f"truncated batch stream: needed {byte_count} bytes, got {self.available_byte_count()}")
        end_offset: int = self._offset + byte_count
        result: bytes = bytes(self._buffer[self._offset : end_offset])
        self._offset = end_offset
        if self._offset == len(self._buffer):
            self._buffer.clear()
            self._offset = 0
        return result


# ----------------------------------------------------------------------------------------------------------------------
def compress_for_batch(raw_bytes: bytes) -> CompressedPayload:
    # compress small text/CSV/JSON payloads with zlib, falling back to raw bytes when compression does not shrink them
    codec: int = CODEC_RAW
    payload: bytes = raw_bytes
    if len(raw_bytes) >= 64:
        compressed: bytes = zlib.compress(raw_bytes, level=ZLIB_COMPRESSION_LEVEL)
        if len(compressed) < len(raw_bytes):
            codec = CODEC_ZLIB
            payload = compressed
    return CompressedPayload(codec=codec, payload=payload)


# ----------------------------------------------------------------------------------------------------------------------
def make_frame_from_raw_bytes(path: str, raw_bytes: bytes) -> BatchFrame:
    digest_hex: types.Sha256 = types.Sha256(hashlib.sha256(raw_bytes).hexdigest())
    compressed: CompressedPayload = compress_for_batch(raw_bytes)
    result: BatchFrame = BatchFrame(
        path=path,
        sha256=digest_hex,
        raw_size=len(raw_bytes),
        codec=compressed.codec,
        payload=compressed.payload,
    )
    return result


# ----------------------------------------------------------------------------------------------------------------------
def decode_and_verify_frame(frame: BatchFrame) -> DecodedBatchFile:
    # decompress the frame payload and verify both byte length and sha256 against the frame header
    raw_bytes: bytes
    if frame.codec == CODEC_RAW:
        raw_bytes = frame.payload
    elif frame.codec == CODEC_ZLIB:
        try:
            raw_bytes = zlib.decompress(frame.payload)
        except zlib.error as error:
            raise BatchStreamError(f"corrupt zlib payload for {frame.path}: {error}") from error
    else:
        raise BatchStreamError(f"unsupported batch frame codec {frame.codec} for {frame.path}")

    if len(raw_bytes) != frame.raw_size:
        raise BatchStreamError(
            f"batch frame size mismatch for {frame.path}: expected {frame.raw_size}, got {len(raw_bytes)}"
        )

    actual_sha256: types.Sha256 = types.Sha256(hashlib.sha256(raw_bytes).hexdigest())
    if actual_sha256 != frame.sha256:
        raise BatchStreamError(
            f"checksum mismatch in batch frame for {frame.path}: expected {frame.sha256}, got {actual_sha256}"
        )

    return DecodedBatchFile(
        path=frame.path,
        sha256=actual_sha256,
        raw_size=frame.raw_size,
        codec=frame.codec,
        stored_payload=frame.payload,
        raw_bytes=raw_bytes,
    )


# ----------------------------------------------------------------------------------------------------------------------
def encode_frame_bytes(frame: BatchFrame) -> bytes:
    path_bytes: bytes = frame.path.encode("utf-8")
    if len(path_bytes) == 0 or len(path_bytes) > 65535:
        raise BatchStreamError(f"invalid batch frame path length: {len(path_bytes)}")
    try:
        sha256_bytes: bytes = bytes.fromhex(frame.sha256)
    except ValueError as error:
        raise BatchStreamError(f"invalid sha256 hex in batch frame for {frame.path}") from error
    if len(sha256_bytes) != 32:
        raise BatchStreamError(f"invalid sha256 byte length in batch frame for {frame.path}")

    prefix: bytes = _PATH_LEN_STRUCT.pack(len(path_bytes))
    meta: bytes = _FRAME_META_STRUCT.pack(len(frame.payload), frame.raw_size, frame.codec, sha256_bytes)
    return prefix + meta + path_bytes + frame.payload


# ----------------------------------------------------------------------------------------------------------------------
def iter_encoded_stream(frames: Iterable[BatchFrame]) -> Iterator[bytes]:
    yield STREAM_MAGIC_BYTES
    for frame in frames:
        yield encode_frame_bytes(frame)
    yield EOF_PATH_LENGTH_BYTES


# ----------------------------------------------------------------------------------------------------------------------
def iter_decoded_frames(chunks: Iterable[bytes]) -> Iterator[BatchFrame]:
    accumulator: _ByteAccumulator = _ByteAccumulator()
    chunk_iter: Iterator[bytes] = iter(chunks)

    _fill_until(accumulator, chunk_iter, len(STREAM_MAGIC_BYTES))
    magic: bytes = accumulator.take(len(STREAM_MAGIC_BYTES))
    if magic != STREAM_MAGIC_BYTES:
        raise BatchStreamError("invalid batch stream magic header")

    _fill_until(accumulator, chunk_iter, _PATH_LEN_STRUCT.size)
    path_byte_len: int = _PATH_LEN_STRUCT.unpack(accumulator.take(_PATH_LEN_STRUCT.size))[0]
    while path_byte_len > 0:
        _fill_until(accumulator, chunk_iter, _FRAME_META_STRUCT.size + path_byte_len)
        meta_tuple: tuple[int, int, int, bytes] = _FRAME_META_STRUCT.unpack(accumulator.take(_FRAME_META_STRUCT.size))
        stored_len: int = meta_tuple[0]
        raw_size: int = meta_tuple[1]
        codec: int = meta_tuple[2]
        sha256_hex: types.Sha256 = types.Sha256(meta_tuple[3].hex())
        path_text: str = accumulator.take(path_byte_len).decode("utf-8")

        _fill_until(accumulator, chunk_iter, stored_len)
        payload: bytes = accumulator.take(stored_len)
        yield BatchFrame(path=path_text, sha256=sha256_hex, raw_size=raw_size, codec=codec, payload=payload)

        _fill_until(accumulator, chunk_iter, _PATH_LEN_STRUCT.size)
        path_byte_len = _PATH_LEN_STRUCT.unpack(accumulator.take(_PATH_LEN_STRUCT.size))[0]


# ----------------------------------------------------------------------------------------------------------------------
async def aiter_decoded_frames(chunks: AsyncIterator[bytes]) -> AsyncIterator[BatchFrame]:
    accumulator: _ByteAccumulator = _ByteAccumulator()

    await _afill_until(accumulator, chunks, len(STREAM_MAGIC_BYTES))
    magic: bytes = accumulator.take(len(STREAM_MAGIC_BYTES))
    if magic != STREAM_MAGIC_BYTES:
        raise BatchStreamError("invalid batch stream magic header")

    await _afill_until(accumulator, chunks, _PATH_LEN_STRUCT.size)
    path_byte_len: int = _PATH_LEN_STRUCT.unpack(accumulator.take(_PATH_LEN_STRUCT.size))[0]
    while path_byte_len > 0:
        await _afill_until(accumulator, chunks, _FRAME_META_STRUCT.size + path_byte_len)
        meta_tuple: tuple[int, int, int, bytes] = _FRAME_META_STRUCT.unpack(accumulator.take(_FRAME_META_STRUCT.size))
        stored_len: int = meta_tuple[0]
        raw_size: int = meta_tuple[1]
        codec: int = meta_tuple[2]
        sha256_hex: types.Sha256 = types.Sha256(meta_tuple[3].hex())
        path_text: str = accumulator.take(path_byte_len).decode("utf-8")

        await _afill_until(accumulator, chunks, stored_len)
        payload: bytes = accumulator.take(stored_len)
        yield BatchFrame(path=path_text, sha256=sha256_hex, raw_size=raw_size, codec=codec, payload=payload)

        await _afill_until(accumulator, chunks, _PATH_LEN_STRUCT.size)
        path_byte_len = _PATH_LEN_STRUCT.unpack(accumulator.take(_PATH_LEN_STRUCT.size))[0]


# ----------------------------------------------------------------------------------------------------------------------
def _fill_until(accumulator: _ByteAccumulator, chunk_iter: Iterator[bytes], needed_bytes: int) -> None:
    exhausted: bool = False
    while accumulator.available_byte_count() < needed_bytes and not exhausted:
        next_chunk: bytes | None = next(chunk_iter, None)
        if next_chunk is None:
            exhausted = True
        else:
            accumulator.append(next_chunk)


# ----------------------------------------------------------------------------------------------------------------------
async def _afill_until(accumulator: _ByteAccumulator, chunks: AsyncIterator[bytes], needed_bytes: int) -> None:
    exhausted: bool = False
    while accumulator.available_byte_count() < needed_bytes and not exhausted:
        try:
            next_chunk: bytes = await anext(chunks)
            accumulator.append(next_chunk)
        except StopAsyncIteration:
            exhausted = True

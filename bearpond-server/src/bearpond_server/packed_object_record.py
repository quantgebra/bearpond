from typing import NamedTuple

import sqlalchemy
from sqlalchemy import orm
from sqlalchemy.dialects import postgresql, sqlite

from bearpond_protocol import types
from . import base

_SQL_CHUNK_SIZE: int = 500


# ======================================================================================================================
class PackedSlice(NamedTuple):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    sha256: types.Sha256
    pack_id: str
    offset: int
    stored_size: int
    raw_size: int
    codec: int


# ======================================================================================================================
class PackedObjectRecord(base.Base):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    __tablename__ = "packed_objects"

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_sha256(session: orm.Session, address: types.Sha256) -> PackedSlice | None:
        record: PackedObjectRecord | None = session.get(PackedObjectRecord, str(address))
        result: PackedSlice | None = None
        if record is not None:
            result = PackedSlice(
                sha256=types.Sha256(record.sha256),
                pack_id=record.pack_id,
                offset=record.offset,
                stored_size=record.stored_size,
                raw_size=record.raw_size,
                codec=record.codec,
            )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def get_by_sha256_many(session: orm.Session, addresses: set[types.Sha256]) -> dict[types.Sha256, PackedSlice]:
        result: dict[types.Sha256, PackedSlice] = {}
        address_list: list[str] = sorted(addresses)
        start_index: int = 0
        while start_index < len(address_list):
            chunk: list[str] = address_list[start_index : start_index + _SQL_CHUNK_SIZE]
            statement: sqlalchemy.Select = sqlalchemy.select(PackedObjectRecord).where(
                PackedObjectRecord.sha256.in_(chunk)
            )
            for record in session.scalars(statement):
                typed_sha: types.Sha256 = types.Sha256(record.sha256)
                result[typed_sha] = PackedSlice(
                    sha256=typed_sha,
                    pack_id=record.pack_id,
                    offset=record.offset,
                    stored_size=record.stored_size,
                    raw_size=record.raw_size,
                    codec=record.codec,
                )
            start_index += _SQL_CHUNK_SIZE
        return result

    # ------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def record_slices(session: orm.Session, slices: list[PackedSlice]) -> None:
        # deduplicate within the batch first, then ignore any sha256 already recorded by an earlier or concurrent upload
        rows_by_sha256: dict[str, dict[str, object]] = {}
        for each_slice in slices:
            sha_key: str = str(each_slice.sha256)
            if sha_key not in rows_by_sha256:
                rows_by_sha256[sha_key] = {
                    "sha256": sha_key,
                    "pack_id": each_slice.pack_id,
                    "offset": each_slice.offset,
                    "stored_size": each_slice.stored_size,
                    "raw_size": each_slice.raw_size,
                    "codec": each_slice.codec,
                }

        all_rows: list[dict[str, object]] = list(rows_by_sha256.values())
        dialect_name: str = session.get_bind().dialect.name
        start_index: int = 0
        while start_index < len(all_rows):
            chunk: list[dict[str, object]] = all_rows[start_index : start_index + _SQL_CHUNK_SIZE]
            if dialect_name == "postgresql":
                pg_stmt: postgresql.Insert = postgresql.insert(PackedObjectRecord).values(chunk)
                session.execute(pg_stmt.on_conflict_do_nothing(index_elements=["sha256"]))
            else:
                sq_stmt: sqlite.Insert = sqlite.insert(PackedObjectRecord).values(chunk)
                session.execute(sq_stmt.on_conflict_do_nothing(index_elements=["sha256"]))
            start_index += _SQL_CHUNK_SIZE
        if all_rows:
            session.flush()

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    sha256: orm.Mapped[str] = orm.mapped_column(primary_key=True)
    pack_id: orm.Mapped[str] = orm.mapped_column(index=True)
    offset: orm.Mapped[int] = orm.mapped_column(sqlalchemy.BigInteger)
    stored_size: orm.Mapped[int]
    raw_size: orm.Mapped[int] = orm.mapped_column(sqlalchemy.BigInteger)
    codec: orm.Mapped[int]

from collections.abc import Callable
import os
from pathlib import Path
import time

import httpx
import pytest

import conftest
from bearpond_client import bearpond_client
from bearpond_client import server_client
from bearpond_protocol import types
from bearpond_server import repository


# ----------------------------------------------------------------------------------------------------------------------
def test_01_small_files_are_stored_in_packfiles_and_served_via_batch_and_single_file_endpoints(
    live_server: str, repo: repository.Repository, tmp_path: Path
) -> None:
    writer_dir: Path = tmp_path / "writer"
    (writer_dir / "CME" / "AD_FUT").mkdir(parents=True)
    (writer_dir / "CBOE" / "VIX_FUT").mkdir(parents=True)

    json_a: bytes = (b'{"symbol":"AD_FUT","tick":0.00005,"exchange":"CME"}\n' * 40)
    json_b: bytes = (b'{"symbol":"VIX_FUT","tick":0.05,"exchange":"CBOE"}\n' * 40)
    (writer_dir / "CME" / "AD_FUT" / "20261221.market_details.json").write_bytes(json_a)
    (writer_dir / "CBOE" / "VIX_FUT" / "20261221.market_details.json").write_bytes(json_b)

    writer: bearpond_client.BearpondClient = bearpond_client.BearpondClient(writer_dir)
    writer.stage_all()
    with server_client.ServerClient(live_server, conftest.REPO_NAME) as client:
        commit_resp: types.CommitResponse = writer.commit(client, message="day 1 small json drops")

    assert commit_resp.seq == 1

    # small files (< 1 MiB) live inside objects/packs/*.pack rather than loose objects/<ab>/<sha256>
    sha_a: types.Sha256 = conftest.sha256_hex(json_a)
    sha_b: types.Sha256 = conftest.sha256_hex(json_b)
    assert not repo.object_store.has_loose_address(sha_a)
    assert not repo.object_store.has_loose_address(sha_b)
    pack_files: list[Path] = list((repo.object_store.objects_root / "packs").glob("*.pack"))
    assert len(pack_files) == 1

    # single-file HTTP download (used by Web UI download links) transparently decompresses the pack slice
    single_resp: httpx.Response = httpx.get(
        f"{live_server}/repos/{conftest.REPO_NAME}/files/CME/AD_FUT/20261221.market_details.json",
        timeout=10.0,
    )
    assert single_resp.status_code == 200
    assert single_resp.content == json_a

    # cloning into a mirror fetches via /files-batch and verifies sha256 end-to-end
    mirror_dir: Path = tmp_path / "mirror"
    bearpond_client.BearpondClient.clone(live_server, conftest.REPO_NAME, mirror_dir)
    assert (mirror_dir / "CME" / "AD_FUT" / "20261221.market_details.json").read_bytes() == json_a
    assert (mirror_dir / "CBOE" / "VIX_FUT" / "20261221.market_details.json").read_bytes() == json_b


# ----------------------------------------------------------------------------------------------------------------------
def test_02_mixed_commit_packs_small_files_and_keeps_large_files_loose_and_supports_revert(
    live_server: str, repo: repository.Repository, tmp_path: Path
) -> None:
    writer_dir: Path = tmp_path / "writer"
    (writer_dir / "experiments").mkdir(parents=True)
    (writer_dir / "CME" / "ES_FUT").mkdir(parents=True)

    large_pickle: bytes = b"P" * (types.PACK_THRESHOLD_BYTES + 4096)
    small_csv_v1: bytes = b"date,close\n2026-12-21,6050.25\n"
    small_csv_v2: bytes = b"date,close\n2026-12-21,6050.25\n2026-12-22,6075.50\n"
    (writer_dir / "experiments" / "model.pickle").write_bytes(large_pickle)
    (writer_dir / "CME" / "ES_FUT" / "ES_FUT.2027H.csv").write_bytes(small_csv_v1)

    writer: bearpond_client.BearpondClient = bearpond_client.BearpondClient(writer_dir)
    writer.stage_all()
    with server_client.ServerClient(live_server, conftest.REPO_NAME) as client:
        writer.commit(client, message="mixed initial commit")

        # large object is stored loose; small object is stored packed
        assert repo.object_store.has_loose_address(conftest.sha256_hex(large_pickle))
        assert not repo.object_store.has_loose_address(conftest.sha256_hex(small_csv_v1))

        # update the small CSV in seq 2, then revert back to seq 1 (verifying revert finds packed historical content)
        (writer_dir / "CME" / "ES_FUT" / "ES_FUT.2027H.csv").write_bytes(small_csv_v2)
        writer.stage_all()
        writer.commit(client, message="append day 2 row")

        revert_resp: types.CommitResponse = client.revert(1, reason="revert to day 1")
        assert revert_resp.seq == 3

        mirror_dir: Path = tmp_path / "mirror"
        mirror: bearpond_client.BearpondClient = bearpond_client.BearpondClient.clone(
            live_server, conftest.REPO_NAME, mirror_dir
        )
        assert (mirror_dir / "experiments" / "model.pickle").read_bytes() == large_pickle
        assert (mirror_dir / "CME" / "ES_FUT" / "ES_FUT.2027H.csv").read_bytes() == small_csv_v1
        assert mirror.status().workspace_seq == 3


# ----------------------------------------------------------------------------------------------------------------------
def test_03_multi_batch_small_files_use_incremental_diffs_and_stat_cache_skips_rehashing(
    live_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2,150 small files span multiple batches (> BATCH_MAX_FILES = 2,000) across scattered exchange/symbol folders
    writer_dir: Path = tmp_path / "writer"
    file_count: int = 2150
    for idx in range(file_count):
        exchange: str = "CME" if idx % 2 == 0 else "CBOT"
        symbol: str = f"SYM_{idx % 25:02d}"
        file_path: Path = writer_dir / exchange / symbol / f"20261221_{idx:04d}.json"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(f'{{"idx": {idx}, "symbol": "{symbol}"}}\n'.encode("utf-8"))

    writer: bearpond_client.BearpondClient = bearpond_client.BearpondClient(writer_dir)
    writer.stage_all()
    with server_client.ServerClient(live_server, conftest.REPO_NAME) as client:
        first_commit: types.CommitResponse = writer.commit(client, message="bootstrap 2150 files")
        assert first_commit.seq == 1
        assert first_commit.files_added_count == file_count

    # clone full mirror using paginated manifest-page + multi-batch /files-batch downloads
    mirror_dir: Path = tmp_path / "mirror"
    mirror: bearpond_client.BearpondClient = bearpond_client.BearpondClient.clone(
        live_server, conftest.REPO_NAME, mirror_dir
    )
    assert mirror.status().workspace_seq == 1
    assert not (mirror_dir / ".bearpond" / "manifest.json").exists()
    assert (mirror_dir / ".bearpond" / "workspace.sqlite").is_file()

    # backdate mtime by 1 second on all mirror files, run status() once to warm any racy entries, then verify that
    # subsequent status() and stage_all() skip hashing all 2,150 untouched files
    past_seconds: float = time.time() - 2.0
    for idx in range(file_count):
        exchange = "CME" if idx % 2 == 0 else "CBOT"
        symbol = f"SYM_{idx % 25:02d}"
        p: Path = mirror_dir / exchange / symbol / f"20261221_{idx:04d}.json"
        os.utime(p, (past_seconds, past_seconds))

    mirror.status()

    hash_calls: list[Path] = []
    real_hash_and_size: Callable[[Path], server_client.HashAndSize] = server_client.hash_and_size

    def counting_hash_and_size(local_path: Path) -> server_client.HashAndSize:
        hash_calls.append(local_path)
        return real_hash_and_size(local_path)

    monkeypatch.setattr(server_client, "hash_and_size", counting_hash_and_size)
    clean_status: bearpond_client.WorkspaceStatus = mirror.status()
    assert clean_status.modified == []
    assert clean_status.untracked == []
    assert clean_status.missing == []
    assert len(hash_calls) == 0

    # now add 5 new daily files, modify 2 existing files, and delete 1 file in writer; commit and incrementally pull
    monkeypatch.setattr(server_client, "hash_and_size", real_hash_and_size)
    for new_idx in range(5):
        new_file: Path = writer_dir / "CME" / f"SYM_{new_idx:02d}" / f"20261222_{new_idx:04d}.json"
        new_file.write_bytes(f'{{"day": 2, "new_idx": {new_idx}}}\n'.encode("utf-8"))
    (writer_dir / "CME" / "SYM_00" / "20261221_0000.json").write_bytes(b'{"idx": 0, "updated": true}\n')
    (writer_dir / "CBOT" / "SYM_01" / "20261221_0001.json").write_bytes(b'{"idx": 1, "updated": true}\n')
    (writer_dir / "CME" / "SYM_02" / "20261221_0002.json").unlink()

    writer.stage_all()
    with server_client.ServerClient(live_server, conftest.REPO_NAME) as client:
        # ensure incremental commit and incremental pull never call full get_manifest or get_manifest_page
        def forbidden_full_manifest(*args: object, **kwargs: object) -> None:
            raise AssertionError("full manifest endpoint should not be called on incremental sync")

        monkeypatch.setattr(client, "get_manifest", forbidden_full_manifest)
        monkeypatch.setattr(client, "get_manifest_page", forbidden_full_manifest)

        second_commit: types.CommitResponse = writer.commit(client, message="day 2 incremental delta")
        assert second_commit.seq == 2
        assert second_commit.files_added_count == 5
        assert second_commit.files_updated_count == 2
        assert second_commit.files_removed_count == 1

        mirror.pull(client)

    assert mirror.status().workspace_seq == 2
    assert (mirror_dir / "CME" / "SYM_00" / "20261222_0000.json").read_bytes() == b'{"day": 2, "new_idx": 0}\n'
    assert (mirror_dir / "CME" / "SYM_00" / "20261221_0000.json").read_bytes() == b'{"idx": 0, "updated": true}\n'
    assert not (mirror_dir / "CME" / "SYM_02" / "20261221_0002.json").exists()

    # lightweight commit summaries and Web UI row caps keep history and browser views fast even on 2,150-file commits
    with server_client.ServerClient(live_server, conftest.REPO_NAME) as summary_client:
        summary_page: types.CommitSummaryHistoryPage = summary_client.get_commit_summaries(limit=5)
    assert [item.seq for item in summary_page.records] == [2, 1]
    assert summary_page.records[0].files_added_count == 5
    assert summary_page.records[0].files_removed_count == 1
    assert summary_page.records[0].files_updated_count == 2
    assert summary_page.records[1].files_added_count == file_count

    commit_ui_resp: httpx.Response = httpx.get(
        f"{live_server}/repositories/{conftest.REPO_NAME}/commits/1", timeout=15.0
    )
    assert commit_ui_resp.status_code == 200
    assert "Showing first 500 of 2150 files." in commit_ui_resp.text

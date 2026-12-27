from pathlib import Path

import pytest
from sqlalchemy import orm

import conftest
from bearpond_protocol import types
from bearpond_server import auth_services
from bearpond_server import config
from bearpond_server import commit_record
from bearpond_server import object_record
from bearpond_server import repository
from bearpond_server import server as server_module
from bearpond_server import server_auth
from bearpond_server import transaction
from bearpond_server.permissions import grant
from bearpond_server.permissions import grant_rule

HIVE_PATH = "year=2024/month=01/part.parquet"
CONTENT = b"fake parquet bytes"


# ----------------------------------------------------------------------------------------------------------------------
def begin(
    repo: repository.Repository,
    added: list[types.FileMetadata] | None = None,
    removed: list[types.FileMetadata] | None = None,
) -> transaction.Transaction:
    return repo.begin_transaction(types.TransactionManifest(added=added or [], removed=removed or []))


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_empty_manifest(repo: repository.Repository) -> None:
    with pytest.raises(transaction.TransactionValidationError, match="at least one file"):
        begin(repo)


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_allows_csv_in_hive_path(repo: repository.Repository) -> None:
    # hive layout is recommended for subset pulls but no longer required
    txn: transaction.Transaction = begin(repo, added=[conftest.file_meta("year=2024/data.csv", CONTENT)])
    assert txn.added[0].size == len(CONTENT)


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_allows_arbitrary_path(repo: repository.Repository) -> None:
    # paths are no longer required to follow hive-style key=value directories
    txn: transaction.Transaction = begin(repo, added=[conftest.file_meta("trades/2024-08-22/executions.json", CONTENT)])
    assert txn.added[0].size == len(CONTENT)


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_allows_top_level_file(repo: repository.Repository) -> None:
    # a bare filename is also valid
    txn: transaction.Transaction = begin(repo, added=[conftest.file_meta("part.csv", CONTENT)])
    assert txn.added[0].size == len(CONTENT)


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_duplicate_added_path(repo: repository.Repository) -> None:
    meta: types.FileMetadata = conftest.file_meta(HIVE_PATH, CONTENT)
    with pytest.raises(transaction.TransactionValidationError, match="more than once"):
        begin(repo, added=[meta, meta])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_duplicate_removed_path(repo: repository.Repository) -> None:
    meta: types.FileMetadata = conftest.file_meta(HIVE_PATH, CONTENT)
    with pytest.raises(transaction.TransactionValidationError, match="more than once"):
        begin(repo, removed=[meta, meta])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_add_remove_overlap(repo: repository.Repository) -> None:
    meta: types.FileMetadata = conftest.file_meta(HIVE_PATH, CONTENT)
    with pytest.raises(transaction.TransactionValidationError, match="both added and removed"):
        begin(repo, added=[meta], removed=[meta])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_removal_of_missing_path(repo: repository.Repository) -> None:
    with pytest.raises(transaction.TransactionConflictError, match="doesn't exist"):
        begin(repo, removed=[conftest.file_meta(HIVE_PATH, CONTENT)])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_removal_with_stale_sha(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})
    stale: types.FileMetadata = conftest.file_meta(HIVE_PATH, b"content the client saw long ago")
    with pytest.raises(transaction.TransactionConflictError, match="has changed"):
        begin(repo, removed=[stale])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_add_colliding_with_different_content(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})
    with pytest.raises(transaction.TransactionConflictError, match="different content"):
        begin(repo, added=[conftest.file_meta(HIVE_PATH, b"different bytes entirely")])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_rejects_byte_identical_readd(repo: repository.Repository) -> None:
    # re-adding exactly what's already there would commit nothing — a no-op is a malformed request, not a success
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})
    with pytest.raises(transaction.TransactionValidationError, match="no-op"):
        begin(repo, added=[conftest.file_meta(HIVE_PATH, CONTENT)])


# ----------------------------------------------------------------------------------------------------------------------
def test_begin_creates_transaction_state(repo: repository.Repository) -> None:
    meta: types.FileMetadata = conftest.file_meta(HIVE_PATH, CONTENT)
    txn: transaction.Transaction = begin(repo, added=[meta])
    assert txn.added[0].sha256 == meta.sha256

    # the same transaction is reachable by id afterwards, with the same state
    fetched: transaction.Transaction | None = repo.get_transaction(txn.txn_uuid)
    assert fetched is not None
    assert [f.path for f in fetched.added] == [f.path for f in txn.added]


# ----------------------------------------------------------------------------------------------------------------------
def test_get_transaction_unknown_id_returns_none(repo: repository.Repository) -> None:
    assert repo.get_transaction(types.TxnUuid("no-such-transaction")) is None


# ----------------------------------------------------------------------------------------------------------------------
def test_get_commit_response_answers_from_the_commit_record(repo: repository.Repository) -> None:
    txn: transaction.Transaction = begin(repo, added=[conftest.file_meta(HIVE_PATH, b"x")])
    conftest.upload_bytes(repo, txn, HIVE_PATH, b"x")

    # nothing has committed yet, so there is no commit record to answer from
    assert repo.get_commit_response(txn.txn_uuid) is None

    # once committed the transaction state is gone, but a retry is still answered from the record
    committed: types.CommitResponse = repo.commit(txn)
    assert repo.get_transaction(txn.txn_uuid) is None
    assert repo.get_commit_response(txn.txn_uuid) == committed


# ----------------------------------------------------------------------------------------------------------------------
def test_latest_is_none_on_fresh_repo(repo: repository.Repository) -> None:
    assert conftest.current_manifest(repo) is None


# ----------------------------------------------------------------------------------------------------------------------
def test_multiple_repos_share_one_db_but_remain_isolated(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=repo_root / "bearpond.sqlite",
            object_store_root=repo_root / "objects",
        )
    )
    session: orm.Session = orm.Session(srv.engine, expire_on_commit=False)
    first: repository.Repository = srv.create_repository(session, "first")
    second: repository.Repository = srv.create_repository(session, "second")

    conftest.commit_files(first, {"year=2024/a.csv": b"first repo"})
    conftest.commit_files(second, {"year=2024/b.csv": b"second repo"})

    assert first.get_current_seq() == 1
    assert second.get_current_seq() == 1

    first_manifest: types.Manifest | None = first.get_manifest(1)
    second_manifest: types.Manifest | None = second.get_manifest(1)
    assert first_manifest is not None
    assert second_manifest is not None
    assert [f.path for f in first_manifest.files] == ["year=2024/a.csv"]
    assert [f.path for f in second_manifest.files] == ["year=2024/b.csv"]

    assert srv.list_repositories(session) == ["first", "second"]
    session.close()
    srv.close()


# ----------------------------------------------------------------------------------------------------------------------
def test_multiple_repos_share_one_object_store(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv: server_module.Server = server_module.Server(
        config.ServerConfig(
            db_path=repo_root / "bearpond.sqlite",
            object_store_root=repo_root / "objects",
        )
    )
    session: orm.Session = orm.Session(srv.engine, expire_on_commit=False)
    first: repository.Repository = srv.create_repository(session, "first")
    second: repository.Repository = srv.create_repository(session, "second")

    shared_content: bytes = b"shared bytes"
    conftest.commit_files(first, {"year=2024/shared.csv": shared_content})
    conftest.commit_files(second, {"year=2024/shared.csv": shared_content})

    first_location: Path = first.object_store.get_location_for_address(conftest.sha256_hex(shared_content))
    second_location: Path = second.object_store.get_location_for_address(conftest.sha256_hex(shared_content))
    assert first_location == second_location
    assert first_location.read_bytes() == shared_content

    session.close()
    srv.close()


OTHER_PATH = "year=2024/month=02/other.parquet"
OTHER_CONTENT = b"other fake parquet bytes"


# ----------------------------------------------------------------------------------------------------------------------
def test_revert_restores_a_removed_file(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})  # seq 1
    conftest.remove_files(repo, {HIVE_PATH: CONTENT})  # seq 2

    result: types.CommitResponse = repo.revert(1, reason="bring it back")

    assert result.seq == 3
    manifest: types.Manifest = repo.get_manifest(3)
    assert [f.path for f in manifest.files] == [HIVE_PATH]


# ----------------------------------------------------------------------------------------------------------------------
def test_revert_undoes_an_update(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})  # seq 1
    manifest: types.TransactionManifest = types.TransactionManifest(
        updated=[
            types.UpdatedFileMetadata(
                path=HIVE_PATH,
                old_sha256=conftest.sha256_hex(CONTENT),
                old_size=len(CONTENT),
                new_sha256=conftest.sha256_hex(OTHER_CONTENT),
                new_size=len(OTHER_CONTENT),
            )
        ]
    )
    txn: transaction.Transaction = repo.begin_transaction(manifest)
    conftest.upload_bytes(repo, txn, HIVE_PATH, OTHER_CONTENT)
    repo.commit(txn)  # seq 2

    result: types.CommitResponse = repo.revert(1)

    assert result.seq == 3
    reverted: types.FileMetadata | None = object_record.ObjectRecord.get_file_by_path(repo.session, repo.name, HIVE_PATH)
    assert reverted is not None and reverted.sha256 == conftest.sha256_hex(CONTENT)


# ----------------------------------------------------------------------------------------------------------------------
def test_revert_to_current_seq_raises(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})
    with pytest.raises(transaction.TransactionValidationError, match="at least one file"):
        repo.revert(1)


# ----------------------------------------------------------------------------------------------------------------------
def test_revert_to_invalid_seq_raises(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})
    with pytest.raises(transaction.TransactionValidationError, match="no such manifest version"):
        repo.revert(99)


# ----------------------------------------------------------------------------------------------------------------------
def test_revert_creates_a_new_commit_chained_to_head(repo: repository.Repository) -> None:
    conftest.commit_files(repo, {HIVE_PATH: CONTENT})  # seq 1
    conftest.commit_files(repo, {OTHER_PATH: OTHER_CONTENT})  # seq 2

    repo.revert(1)  # seq 3: drops OTHER_PATH

    records: list[types.CommitRecord] = commit_record.CommitRecord.get_all_commits(repo.session, repo.name)
    assert len(records) == 3
    assert records[2].parent_commit_hash == records[1].commit_hash


# ----------------------------------------------------------------------------------------------------------------------
def test_delete_repository_cleans_metadata_transactions_and_grants_while_preserving_shared_objects(
    server_slot: conftest.ServerSlot,
) -> None:
    srv: server_module.Server = server_slot.current
    srv.auth.start()
    shared_bytes: bytes = b"shared parquet payload across two repositories"
    inflight_bytes: bytes = b"uncommitted staging payload"

    with orm.Session(srv.engine, expire_on_commit=False) as session:
        alpha_repo: repository.Repository = srv.create_repository(session, "alpha")
        beta_repo: repository.Repository = srv.create_repository(session, "beta")
        session.commit()

        # commit identical content to both repositories so they share the content-addressed object
        conftest.commit_files(alpha_repo, {HIVE_PATH: shared_bytes})
        conftest.commit_files(beta_repo, {HIVE_PATH: shared_bytes})

        # leave an open transaction with declared and uploaded files on alpha
        inflight_meta: types.FileMetadata = conftest.file_meta("year=2024/month=02/part.parquet", inflight_bytes)
        open_txn: transaction.Transaction = alpha_repo.begin_transaction(
            types.TransactionManifest(added=[inflight_meta])
        )
        conftest.upload_bytes(alpha_repo, open_txn, inflight_meta.path, inflight_bytes)

        # attach a per-repository grant rule targeting alpha alongside a global rule
        services: auth_services.AuthServices = srv.auth.bind(session)
        custom_rules: list[grant_rule.GrantRule] = [
            grant_rule.GrantRule(
                role_name="viewers",
                grants=[
                    grant.Grant(
                        permission=server_auth.PERMISSION_READ,
                        subject="alpha",
                        subject_kind=server_auth.SUBJECT_KIND_REPOSITORY,
                    ),
                    grant.Grant(
                        permission=server_auth.PERMISSION_READ,
                        subject="beta",
                        subject_kind=server_auth.SUBJECT_KIND_REPOSITORY,
                    ),
                ],
            ),
            grant_rule.GrantRule(
                role_name=server_auth.ADMINISTRATORS_ROLE,
                grants=[grant.Grant(permission=server_auth.PERMISSION_ADMIN)],
            ),
        ]
        services.settings.replace_rules(session, custom_rules)
        session.commit()

        # delete alpha and verify unknown or invalid names are refused
        srv.delete_repository(session, "alpha")
        session.commit()

        assert srv.list_repositories(session) == ["beta"]
        with pytest.raises(repository.RepositoryNotFoundError, match="unknown repository: alpha"):
            srv.get_repository(session, "alpha")
        with pytest.raises(repository.RepositoryNotFoundError, match="unknown repository: alpha"):
            srv.delete_repository(session, "alpha")
        with pytest.raises(repository.RepositoryNotFoundError, match="invalid repository name"):
            srv.delete_repository(session, "../bad")

        # beta still reads the shared object, alpha's grant was pruned, and recreating alpha starts empty at seq 0
        beta_meta: types.FileMetadata | None = object_record.ObjectRecord.get_file_by_path(session, "beta", HIVE_PATH)
        assert beta_meta is not None
        beta_loaded: bytes = srv.object_store.read_raw_bytes(beta_meta.sha256, session)
        assert beta_loaded == shared_bytes
        remaining_subjects: list[str | None] = []
        for rule in srv.auth.current_config.config.rules:
            for each_grant in rule.grants:
                remaining_subjects.append(each_grant.subject)
        assert "alpha" not in remaining_subjects
        assert "beta" in remaining_subjects

        recreated: repository.Repository = srv.create_repository(session, "alpha")
        session.commit()
        assert recreated.get_current_seq() == 0
        assert commit_record.CommitRecord.get_all_commits(session, "alpha") == []
        assert object_record.ObjectRecord.get_live_files_by_path(session, "alpha") == {}
        with pytest.raises(repository.InvalidRepositoryNameError, match="invalid repository name: new"):
            srv.create_repository(session, "new")


# ----------------------------------------------------------------------------------------------------------------------
def test_rename_repository_moves_history_files_open_transactions_and_scoped_grants(
    server_slot: conftest.ServerSlot,
) -> None:
    srv: server_module.Server = server_slot.current
    srv.auth.start()
    committed_bytes: bytes = b"committed parquet payload"
    inflight_bytes: bytes = b"inflight parquet payload committed after rename"
    inflight_path: str = "year=2024/month=02/part.parquet"

    with orm.Session(srv.engine, expire_on_commit=False) as session:
        alpha_repo: repository.Repository = srv.create_repository(session, "alpha")
        srv.create_repository(session, "beta")
        session.commit()

        conftest.commit_files(alpha_repo, {HIVE_PATH: committed_bytes})
        commits_before: list[types.CommitRecord] = commit_record.CommitRecord.get_all_commits(session, "alpha")

        # start an in-flight transaction with an uploaded file before renaming the repository
        inflight_meta: types.FileMetadata = conftest.file_meta(inflight_path, inflight_bytes)
        open_txn: transaction.Transaction = alpha_repo.begin_transaction(
            types.TransactionManifest(added=[inflight_meta], reason="finish after rename")
        )
        conftest.upload_bytes(alpha_repo, open_txn, inflight_path, inflight_bytes)

        # attach a per-repository grant on alpha alongside one on beta
        services: auth_services.AuthServices = srv.auth.bind(session)
        custom_rules: list[grant_rule.GrantRule] = [
            grant_rule.GrantRule(
                role_name="viewers",
                grants=[
                    grant.Grant(
                        permission=server_auth.PERMISSION_READ,
                        subject="alpha",
                        subject_kind=server_auth.SUBJECT_KIND_REPOSITORY,
                    ),
                    grant.Grant(
                        permission=server_auth.PERMISSION_READ,
                        subject="beta",
                        subject_kind=server_auth.SUBJECT_KIND_REPOSITORY,
                    ),
                ],
            ),
            grant_rule.GrantRule(
                role_name=server_auth.ADMINISTRATORS_ROLE,
                grants=[grant.Grant(permission=server_auth.PERMISSION_ADMIN)],
            ),
        ]
        services.settings.replace_rules(session, custom_rules)
        session.commit()

        # invalid, reserved, unknown and colliding names are refused without mutating alpha
        with pytest.raises(repository.RepositoryNotFoundError, match="unknown repository: nope"):
            srv.rename_repository(session, "nope", "gamma")
        with pytest.raises(repository.RepositoryNotFoundError, match="invalid repository name"):
            srv.rename_repository(session, "../bad", "gamma")
        with pytest.raises(repository.InvalidRepositoryNameError, match="invalid repository name: new"):
            srv.rename_repository(session, "alpha", "new")
        with pytest.raises(repository.InvalidRepositoryNameError, match="invalid repository name"):
            srv.rename_repository(session, "alpha", "bad/name")
        with pytest.raises(repository.RepositoryExistsError, match="repository already exists: beta"):
            srv.rename_repository(session, "alpha", "beta")

        # rename alpha -> alpha-renamed (and verify self-rename is a safe no-op)
        renamed_repo: repository.Repository = srv.rename_repository(session, "alpha", "alpha-renamed")
        same_repo: repository.Repository = srv.rename_repository(session, "alpha-renamed", "alpha-renamed")
        session.commit()

        assert renamed_repo.name == "alpha-renamed"
        assert same_repo.name == "alpha-renamed"
        assert srv.list_repositories(session) == ["alpha-renamed", "beta"]
        with pytest.raises(repository.RepositoryNotFoundError, match="unknown repository: alpha"):
            srv.get_repository(session, "alpha")

        # commit history, live objects, open transaction, and RBAC grants all belong to alpha-renamed
        commits_after: list[types.CommitRecord] = commit_record.CommitRecord.get_all_commits(session, "alpha-renamed")
        assert len(commits_after) == 1
        assert commits_after[0].commit_hash == commits_before[0].commit_hash

        renamed_repo.commit(open_txn)
        session.commit()
        assert renamed_repo.get_current_seq() == 2
        live_files: dict[str, types.FileMetadata] = object_record.ObjectRecord.get_live_files_by_path(
            session, "alpha-renamed"
        )
        assert sorted(live_files.keys()) == [HIVE_PATH, inflight_path]

        viewer_subjects: list[str | None] = []
        for rule in srv.auth.current_config.config.rules:
            if rule.role_name == "viewers":
                for each_grant in rule.grants:
                    viewer_subjects.append(each_grant.subject)
        assert viewer_subjects == ["alpha-renamed", "beta"]

        # the old name is free to be created again as a brand-new empty repository
        fresh_alpha: repository.Repository = srv.create_repository(session, "alpha")
        session.commit()
        assert fresh_alpha.get_current_seq() == 0

import re

import sqlalchemy
from sqlalchemy import orm

from bearpond_protocol import types
from . import auth_services
from . import commit_record
from . import config
from . import object_record
from . import object_store
from . import repo_record
from . import repository
from . import server_auth
from . import server_database
from . import transaction_record


# ======================================================================================================================
class Server:

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================
    _REPO_NAME: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    _RESERVED_REPO_NAMES: frozenset[str] = frozenset({"new"})

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================

    # ------------------------------------------------------------------------------------------------------------------
    def __init__(self, server_config: config.ServerConfig) -> None:
        # owns the engine of the server's database, the server-wide ObjectStore, and domain auth/RBAC, and vends
        # Repository instances scoped to a single repo and to the session of one unit of work
        self.config: config.ServerConfig = server_config

        # the engine of the database that everything is kept in, whose tables are brought up to date at every start
        database_url: str = server_config.database_url or f"sqlite:///{server_config.db_path}"
        server_config.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine: sqlalchemy.Engine = server_database.make_engine(database_url)
        server_database.upgrade(self.engine)

        # create the content-addressed ObjectStore
        self.object_store: object_store.ObjectStore = object_store.ObjectStore(server_config.object_store_root)

        # domain authentication and role rules
        self.auth: server_auth.ServerAuth = server_auth.ServerAuth(server_config, self.engine)

    # ------------------------------------------------------------------------------------------------------------------
    def get_repository(self, session: orm.Session, name: str) -> repository.Repository:
        # ensure the name matches our rules
        if not self._REPO_NAME.match(name):
            raise repository.RepositoryNotFoundError(f"invalid repository name: {name}")

        result: repository.Repository
        if repo_record.RepoRecord.get_by_name(session, name) is not None:
            result = repository.Repository(name, session, self.object_store)
        else:
            raise repository.RepositoryNotFoundError(f"unknown repository: {name}")

        return result

    # ------------------------------------------------------------------------------------------------------------------
    def create_repository(self, session: orm.Session, name: str) -> repository.Repository:
        # ensure the name matches our rules and does not collide with reserved UI paths
        if not self._REPO_NAME.match(name) or name.lower() in self._RESERVED_REPO_NAMES:
            raise repository.InvalidRepositoryNameError(f"invalid repository name: {name}")

        # error on name collisions
        if repo_record.RepoRecord.get_by_name(session, name) is not None:
            raise repository.RepositoryExistsError(f"repository already exists: {name}")

        # create the repo, register it, and hand back the repository over the session that it was made in
        repo_record.RepoRecord.register(session, name)
        return repository.Repository(name, session, self.object_store)

    # ------------------------------------------------------------------------------------------------------------------
    def rename_repository(self, session: orm.Session, name: str, new_name: str) -> repository.Repository:
        # ensure the current name is syntactically valid and the target name satisfies repository naming rules
        if not self._REPO_NAME.match(name):
            raise repository.RepositoryNotFoundError(f"invalid repository name: {name}")
        if not self._REPO_NAME.match(new_name) or new_name.lower() in self._RESERVED_REPO_NAMES:
            raise repository.InvalidRepositoryNameError(f"invalid repository name: {new_name}")

        # serialize against concurrent commits and repoint dependent rows and repository-scoped grants atomically
        with repository.commit_lock:
            locked_repo: repo_record.RepoRecord | None = repo_record.RepoRecord.get_locked_by_name(session, name)
            if locked_repo is None:
                raise repository.RepositoryNotFoundError(f"unknown repository: {name}")

            if new_name != name:
                if repo_record.RepoRecord.get_by_name(session, new_name) is not None:
                    raise repository.RepositoryExistsError(f"repository already exists: {new_name}")

                repo_record.RepoRecord.register(session, new_name)
                transaction_record.TransactionRecord.rename_repo(session, name, new_name)
                object_record.ObjectRecord.rename_repo(session, name, new_name)
                commit_record.CommitRecord.rename_repo(session, name, new_name)
                session.flush()
                repo_record.RepoRecord.delete_by_name(session, name)

                services: auth_services.AuthServices = self.auth.bind(session)
                services.settings.rename_subject_grants(session, server_auth.SUBJECT_KIND_REPOSITORY, name, new_name)

        return repository.Repository(new_name, session, self.object_store)

    # ------------------------------------------------------------------------------------------------------------------
    def delete_repository(self, session: orm.Session, name: str) -> None:
        # ensure the name matches our rules
        if not self._REPO_NAME.match(name):
            raise repository.RepositoryNotFoundError(f"invalid repository name: {name}")

        # serialize against concurrent commits and lock the repository row before removing its dependents
        with repository.commit_lock:
            locked_repo: repo_record.RepoRecord | None = repo_record.RepoRecord.get_locked_by_name(session, name)
            if locked_repo is None:
                raise repository.RepositoryNotFoundError(f"unknown repository: {name}")

            # delete child rows in foreign-key order while leaving server-wide content-addressed objects intact
            transaction_record.TransactionRecord.delete_by_repo(session, name)
            object_record.ObjectRecord.delete_by_repo(session, name)
            commit_record.CommitRecord.delete_by_repo(session, name)
            repo_record.RepoRecord.delete_by_name(session, name)

            # drop any role rules that were scoped specifically to the deleted repository
            services: auth_services.AuthServices = self.auth.bind(session)
            services.settings.remove_subject_grants(session, server_auth.SUBJECT_KIND_REPOSITORY, name)

    # ------------------------------------------------------------------------------------------------------------------
    def list_repositories(self, session: orm.Session) -> list[str]:
        return repo_record.RepoRecord.get_all_names(session)

    # ------------------------------------------------------------------------------------------------------------------
    def get_repository_summary(self, session: orm.Session, name: str) -> types.RepositorySummary:
        # validates existence and returns current seq, live file/byte totals, and the latest commit summary
        repo: repository.Repository = self.get_repository(session, name)
        seq: int = commit_record.CommitRecord.get_current_seq(repo.session, repo.name)
        totals: object_record.LiveStorageTotals = object_record.ObjectRecord.get_live_storage_totals(
            repo.session, repo.name
        )
        latest_commit: types.CommitSummary | None = None
        if seq > 0:
            latest_commit = commit_record.CommitRecord.get_commit_summary_by_seq(repo.session, repo.name, seq)
        result: types.RepositorySummary = types.RepositorySummary(
            name=repo.name,
            seq=seq,
            file_count=totals.file_count,
            byte_count=totals.byte_count,
            latest_commit=latest_commit,
        )
        return result

    # ------------------------------------------------------------------------------------------------------------------
    def close(self) -> None:
        self.engine.dispose()

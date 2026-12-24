from fastapi import APIRouter, Depends, Request

from bearpond_protocol import types
from bearpond_server import commit_record
from bearpond_server import repository
from bearpond_server import transaction
from .. import token_auth_gate
from . import dependencies

router: APIRouter = APIRouter(
    prefix="/repos/{repo_name}/transactions", tags=["transactions"], dependencies=[Depends(dependencies.require_write)]
)


# ----------------------------------------------------------------------------------------------------------------------
@router.post("")
def begin_transaction(
    repo_name: str,
    manifest: types.TransactionManifest,
    found: token_auth_gate.RequestAuth = Depends(dependencies.require_write),
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.BeginTransactionResponse:
    # an authenticated user is the author of what they commit, whatever the client says; the shared token has no
    # person behind it, so what the client says is kept
    if found.user is not None:
        manifest = manifest.model_copy(update={"user": found.actor.username})
    txn: transaction.Transaction = repo.begin_transaction(manifest)
    return types.BeginTransactionResponse(
        txn_uuid=txn.txn_uuid,
        added_files=[f.path for f in txn.added],
        removed_files=[f.path for f in txn.removed],
        updated_files=[f.path for f in txn.updated],
    )


# ----------------------------------------------------------------------------------------------------------------------
@router.put("/{txn_uuid}/files/{rel_path:path}")
async def upload_file(
    repo_name: str,
    txn_uuid: types.TxnUuid,
    rel_path: str,
    request: Request,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.FileMetadata:
    return await repo.upload_file_by_txn_uuid(txn_uuid, rel_path, request.stream())


# ----------------------------------------------------------------------------------------------------------------------
@router.post("/{txn_uuid}/files-batch")
async def upload_files_batch(
    repo_name: str,
    txn_uuid: types.TxnUuid,
    request: Request,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> list[types.FileMetadata]:
    return await repo.upload_files_batch_by_txn_uuid(txn_uuid, request.stream())


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/{txn_uuid}")
def get_transaction_status(
    repo_name: str,
    txn_uuid: types.TxnUuid,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.TransactionStatus:
    open_created_at: str | None = repo.get_open_transaction_created_at(txn_uuid)
    result: types.TransactionStatus
    if open_created_at is not None:
        result = types.TransactionStatus(txn_uuid=txn_uuid, status="open", seq=None, created_at=open_created_at)
    else:
        # no open transaction — check scalar commit summary without deserializing multi-MB file lists
        summary: types.CommitSummary | None = commit_record.CommitRecord.get_commit_summary_by_txn_uuid(
            repo.session, repo.name, txn_uuid
        )
        if summary is not None:
            result = types.TransactionStatus(
                txn_uuid=txn_uuid, status="committed", seq=summary.seq, created_at=summary.created_at
            )
        else:
            raise transaction.TransactionNotFoundError(f"unknown transaction: {txn_uuid}")
    return result


# ----------------------------------------------------------------------------------------------------------------------
@router.post("/{txn_uuid}/commit")
def commit_transaction(
    repo_name: str,
    txn_uuid: types.TxnUuid,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.CommitResponse:
    result: types.CommitResponse | None
    txn: transaction.Transaction | None = repo.get_transaction(txn_uuid)
    if txn is not None:
        # user and reason were declared at begin time
        result = repo.commit(txn)
    else:
        # no open transaction — this may be a retry of a commit that already finished, so answer from its record
        result = repo.get_commit_response(txn_uuid)
        if result is None:
            raise transaction.TransactionNotFoundError(f"unknown transaction: {txn_uuid}")

    # result can not be None since we raise an Error if it's None
    assert result is not None
    return result


# ----------------------------------------------------------------------------------------------------------------------
@router.delete("/{txn_uuid}", status_code=204)
def abort_transaction(
    repo_name: str,
    txn_uuid: types.TxnUuid,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> None:
    # abort is idempotent: retrying an abort, or aborting an already-committed or unknown id, has nothing left to clean up
    repo.abort_by_txn_uuid(txn_uuid)


# ----------------------------------------------------------------------------------------------------------------------
@router.post("/revert")
def revert(
    repo_name: str,
    request: types.RevertRequest,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.CommitResponse:
    return repo.revert(request.target_seq, user=request.user, reason=request.reason)

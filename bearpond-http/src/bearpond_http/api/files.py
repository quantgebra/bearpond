from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse
from starlette.status import HTTP_404_NOT_FOUND

from bearpond_protocol import types
from bearpond_server import object_record
from bearpond_server import repository
from . import dependencies

router: APIRouter = APIRouter(
    prefix="/repos/{repo_name}", tags=["files"], dependencies=[Depends(dependencies.require_read)]
)


# ----------------------------------------------------------------------------------------------------------------------
@router.post("/files-batch")
def download_files_batch(
    repo_name: str,
    batch_request: types.BatchDownloadRequest,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> StreamingResponse:
    stream_iter: Iterator[bytes] = repo.prepare_batch_download(batch_request.paths, batch_request.seq)
    return StreamingResponse(stream_iter, media_type="application/octet-stream")


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/files/{rel_path:path}", response_model=None)
def get_file(
    repo_name: str,
    rel_path: str,
    seq: int | None = None,
    limit: int = 1000,
    cursor: str | None = None,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.DirectoryListing | Response:
    # doubles as a raw file download (from either loose object storage or a packfile slice) and an S3-style
    # prefix+delimiter directory listing
    result: types.DirectoryListing | Response
    current: types.FileMetadata | None = object_record.ObjectRecord.get_file_by_path_as_of_seq(
        repo.session, repo.name, rel_path, seq
    )
    if current is not None:
        if repo.object_store.has_loose_address(current.sha256):
            result = FileResponse(repo.object_store.get_location_for_address(current.sha256))
        else:
            raw_bytes: bytes = repo.object_store.read_raw_bytes(current.sha256, repo.session)
            result = Response(content=raw_bytes, media_type="application/octet-stream")
    else:
        if seq is not None:
            raise HTTPException(HTTP_404_NOT_FOUND, f"file not found at seq {seq}: {rel_path}")
        prefix: str = rel_path.rstrip("/") + "/" if rel_path else ""
        page: object_record.DirectoryPage = object_record.ObjectRecord.get_directory_page(
            repo.session, repo.name, prefix, limit, cursor
        )
        if not page.files and not page.directories and cursor is None and rel_path:
            raise HTTPException(HTTP_404_NOT_FOUND, f"file not found: {rel_path}")
        listed_files: list[types.ListedFile] = []
        for each_file in page.files:
            listed_file: types.ListedFile = types.ListedFile(name=each_file.path[len(prefix) :], size=each_file.size)
            listed_files.append(listed_file)
        result = types.DirectoryListing(
            path=rel_path,
            files=listed_files,
            directories=[d[len(prefix) :] for d in page.directories],
            next_cursor=page.next_cursor,
        )
    return result

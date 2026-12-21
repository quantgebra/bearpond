from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from starlette.status import HTTP_404_NOT_FOUND

from bearpond.protocol import types
from bearpond.server import object_record
from bearpond.server import repository
from . import dependencies

router: APIRouter = APIRouter(
    prefix="/repos/{repo_name}", tags=["files"], dependencies=[Depends(dependencies.require_read)]
)


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/files/{rel_path:path}", response_model=None)
def get_file(
    repo_name: str,
    rel_path: str,
    limit: int = 1000,
    cursor: str | None = None,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.DirectoryListing | FileResponse:
    # doubles as a raw file download (what the client's sync/download_file use) and an S3-style prefix+delimiter
    # directory listing (Contents + CommonPrefixes, files paginated via limit/cursor) for browsing and debugging
    result: types.DirectoryListing | FileResponse
    current: types.FileMetadata | None = object_record.ObjectRecord.get_file_by_path(repo.session, repo.name, rel_path)
    if current is not None:
        result = FileResponse(repo.object_store.get_location_for_address(current.sha256))
    else:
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

from fastapi import APIRouter, Depends, HTTPException
from starlette.status import HTTP_404_NOT_FOUND

from bearpond_protocol import types
from bearpond_server import repository
from . import dependencies

router: APIRouter = APIRouter(
    prefix="/repos/{repo_name}", tags=["manifest"], dependencies=[Depends(dependencies.require_read)]
)


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/manifest")
def get_manifest(
    repo_name: str,
    seq: int | None = None,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.Manifest:
    # reading the seq first and the manifest by seq gives a consistent snapshot even if a commit lands between the two
    target_seq: int = seq if seq is not None else repo.get_current_seq()
    manifest: types.Manifest | None = repo.get_manifest(target_seq)
    if manifest is None:
        if seq is not None:
            raise HTTPException(HTTP_404_NOT_FOUND, f"no manifest for seq {seq}")
        else:
            raise HTTPException(HTTP_404_NOT_FOUND, "no manifest has been generated yet")
    return manifest


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/manifest-page")
def get_manifest_page(
    repo_name: str,
    seq: int | None = None,
    limit: int = types.MANIFEST_PAGE_LIMIT,
    after_path: str | None = None,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.ManifestPage:
    target_seq: int = seq if seq is not None else repo.get_current_seq()
    page: types.ManifestPage | None = repo.get_manifest_page(target_seq, limit, after_path)
    if page is None:
        if seq is not None:
            raise HTTPException(HTTP_404_NOT_FOUND, f"no manifest for seq {seq}")
        else:
            raise HTTPException(HTTP_404_NOT_FOUND, "no manifest has been generated yet")
    return page


# ----------------------------------------------------------------------------------------------------------------------
@router.get("/manifest-diff")
def get_manifest_diff(
    repo_name: str,
    from_seq: int,
    to_seq: int | None = None,
    repo: repository.Repository = Depends(dependencies.get_repository),
) -> types.ManifestDiff:
    target_seq: int = to_seq if to_seq is not None else repo.get_current_seq()
    diff: types.ManifestDiff | None = repo.get_manifest_diff(from_seq, target_seq)
    if diff is None:
        raise HTTPException(HTTP_404_NOT_FOUND, f"no manifest diff available for {from_seq}..{target_seq}")
    return diff

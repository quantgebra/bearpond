from fastapi import Request


# ----------------------------------------------------------------------------------------------------------------------
def get_origin(request: Request) -> str:
    scheme: str = _get_first_header_value(request.headers.get("x-forwarded-proto")) or request.url.scheme
    host: str = _get_first_header_value(request.headers.get("x-forwarded-host")) or request.headers.get("host", "")
    result: str = f"{scheme}://{host}"
    return result


# ----------------------------------------------------------------------------------------------------------------------
def is_secure(request: Request) -> bool:
    result: bool = get_origin(request).startswith("https://")
    return result


# ----------------------------------------------------------------------------------------------------------------------
def _get_first_header_value(header: str | None) -> str | None:
    result: str | None = None
    if header is not None:
        result = header.split(",")[0].strip() or None
    return result

"""FAM-03: shared binary media responses with ETag and single-range support."""
from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path
from typing import AsyncIterator, Mapping

from starlette.requests import Request
from starlette.responses import FileResponse, Response, StreamingResponse

CHUNK_SIZE = 64 * 1024


def file_etag(path: str | Path) -> str:
    stat = Path(path).stat()
    return f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'


def _parse_range(header: str, size: int) -> tuple[int, int]:
    """Parse one ``bytes=`` range.  Multi-range requests fall back to 200."""
    if not header.lower().startswith("bytes="):
        raise ValueError("unsupported range unit")
    value = header.split("=", 1)[1].strip()
    if "," in value:
        raise ValueError("multiple ranges are not supported")
    start_text, _, end_text = value.partition("-")
    if not start_text:
        suffix = int(end_text)
        if suffix <= 0:
            raise ValueError("invalid suffix range")
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
    if start < 0 or end < start or start >= size:
        raise ValueError("range out of bounds")
    return start, min(end, size - 1)


async def _iter_range(path: Path, start: int, end: int) -> AsyncIterator[bytes]:
    remaining = end - start + 1
    with path.open("rb") as handle:
        handle.seek(start)
        while remaining > 0:
            chunk = handle.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def ranged_file_response(
    request: Request,
    path: str | Path,
    *,
    media_type: str | None = None,
    filename: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> Response:
    """Return a file with ``ETag``/``Accept-Ranges`` and HTTP 206 support.

    ``filename`` turns on attachment disposition; omit it for inline images,
    meshes and audio previews.
    """
    resolved = Path(path)
    if not resolved.is_file():
        return Response(status_code=404)
    size = resolved.stat().st_size
    etag = file_etag(resolved)
    guessed = media_type or mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    headers = {
        "ETag": etag,
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=0, must-revalidate",
        **(extra_headers or {}),
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)

    range_header = request.headers.get("range")
    if range_header:
        try:
            start, end = _parse_range(range_header, size)
        except (TypeError, ValueError):
            return Response(
                status_code=416,
                headers={**headers, "Content-Range": f"bytes */{size}"},
            )
        headers.update(
            {
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Content-Length": str(end - start + 1),
            }
        )
        return StreamingResponse(
            _iter_range(resolved, start, end),
            status_code=206,
            media_type=guessed,
            headers=headers,
        )
    return FileResponse(
        resolved,
        media_type=guessed,
        filename=filename,
        headers=headers,
    )


def ranged_bytes_response(
    request: Request,
    data: bytes,
    *,
    media_type: str = "application/octet-stream",
    filename: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> Response:
    """Same contract as :func:`ranged_file_response` for in-memory payloads."""
    size = len(data)
    etag = f'"{hashlib.sha256(data).hexdigest()}"'
    headers = {
        "ETag": etag,
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=0, must-revalidate",
        **(extra_headers or {}),
    }
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    range_header = request.headers.get("range")
    if range_header:
        try:
            start, end = _parse_range(range_header, size)
        except (TypeError, ValueError):
            return Response(
                status_code=416,
                headers={**headers, "Content-Range": f"bytes */{size}"},
            )
        headers.update(
            {
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Content-Length": str(end - start + 1),
            }
        )
        return Response(content=data[start : end + 1], status_code=206, media_type=media_type, headers=headers)
    return Response(content=data, status_code=200, media_type=media_type, headers=headers)


__all__ = ["file_etag", "ranged_bytes_response", "ranged_file_response"]

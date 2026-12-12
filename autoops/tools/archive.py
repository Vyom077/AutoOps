"""Source archives from a Git host, repacked into a clean Docker build context.

Both GitHub and GitLab return a `.tar.gz` with ONE top-level directory (`owner-repo-sha/`).
:func:`build_context` keeps only a sub-directory of it (the service's build context) and
re-roots it, rejecting anything unsafe (absolute paths, `..`, links, devices).
"""

from __future__ import annotations

import io
import tarfile
from typing import Any

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024  # what we are willing to download
MAX_CONTEXT_BYTES = 500 * 1024 * 1024  # what we are willing to unpack into a build context


class ArchiveError(RuntimeError):
    pass


def _safe(name: str) -> bool:
    parts = name.split("/")
    return not name.startswith("/") and ".." not in parts and "\\" not in name


def build_context(archive: bytes, subdir: str = ".") -> bytes:
    """Return a gzip tar of `subdir` of the archive, with `subdir` as the new root.

    Raises ArchiveError when the archive is unreadable, `subdir` does not exist or is empty."""
    sub = subdir.strip().strip("/")
    sub = "" if sub in (".", "") else sub
    out = io.BytesIO()
    total = 0
    kept = 0
    try:
        with (
            tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as src,
            tarfile.open(fileobj=out, mode="w:gz") as dst,
        ):
            top: str | None = None
            for member in src:
                if member.name in ("pax_global_header", "."):
                    continue
                if not _safe(member.name):
                    raise ArchiveError(f"unsafe path in the archive: {member.name!r}")
                head, _, rest = member.name.partition("/")
                if top is None:
                    top = head
                if head != top:
                    raise ArchiveError("the archive has more than one top-level directory")
                if rest == "":
                    continue
                if sub:
                    if rest != sub and not rest.startswith(sub + "/"):
                        continue
                    rest = rest[len(sub) :].lstrip("/")
                    if not rest:
                        continue
                if not (member.isreg() or member.isdir()):
                    continue  # symlinks, hard links, devices: never part of a build context
                total += member.size
                if total > MAX_CONTEXT_BYTES:
                    raise ArchiveError("the build context is larger than 500 MB")
                member.name = rest
                member.uid = member.gid = 0
                member.uname = member.gname = ""
                if member.isreg():
                    dst.addfile(member, src.extractfile(member))
                    kept += 1
                else:
                    dst.addfile(member)
    except tarfile.TarError as exc:
        raise ArchiveError(f"cannot read the source archive: {exc}") from exc
    if kept == 0:
        where = f"`{sub}`" if sub else "the repository"
        raise ArchiveError(
            f"no files found in {where} of the downloaded source: check the build context "
            "(Projects → service → Deploy → Build context)"
        )
    return out.getvalue()


def has_file(context: bytes, path: str) -> bool:
    with tarfile.open(fileobj=io.BytesIO(context), mode="r:gz") as tar:
        names = {m.name.removeprefix("./") for m in tar}
    return path.strip("/") in names


async def download_archive(
    client: Any,
    url: str,
    headers: dict[str, str],
    error: type[Exception],
    label: str,
    params: dict[str, str] | None = None,
) -> bytes:
    """Stream a source archive, following redirects (GitHub answers with a 302 to codeload),
    aborting past MAX_ARCHIVE_BYTES. `error` is the provider's GitError subclass."""
    import httpx

    chunks: list[bytes] = []
    size = 0
    try:
        async with client.stream(
            "GET", url, headers=headers, params=params, follow_redirects=True, timeout=120
        ) as r:
            if r.status_code == 404:
                raise error(
                    f"{label} cannot find that commit or repository (or the token has no access)"
                )
            if r.status_code >= 400:
                body = (await r.aread())[:200].decode("utf-8", errors="replace")
                raise error(f"{label} archive download -> {r.status_code}: {body}")
            async for chunk in r.aiter_bytes():
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise error("the source archive is larger than 200 MB")
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise error(f"{label} unreachable while downloading the source: {exc}") from exc
    return b"".join(chunks)

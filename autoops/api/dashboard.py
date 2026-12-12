"""Serves the statically exported dashboard (``dashboard/out``) from the API process.

The files are indexed once at start and looked up by exact name, so a request path is never
turned into a filesystem path (no traversal possible). Restart to pick up a rebuild.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

from starlette._utils import get_route_path
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

ENV_DIR = "AUTOOPS_DASHBOARD_DIR"
_DEFAULT_DIR = Path(__file__).resolve().parents[2] / "dashboard" / "out"

# Old pretty URLs (Slack messages, bookmarks) -> the exported page, which takes a query parameter.
_DYNAMIC = re.compile(r"(incidents|deployments|knowledge|projects)/(.+?)/?")
# explicit, because the OS registry (Windows) may map .js to text/plain
_TYPES = {
    ".css": "text/css",
    ".html": "text/html",
    ".js": "text/javascript",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".txt": "text/plain",
    ".woff2": "font/woff2",
}


def _index(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = Path(folder) / name
            if path.is_symlink():
                continue
            rel = path.relative_to(root).as_posix()
            files[rel] = path
            # A Windows build writes Next's prefetch files as `__next.a/__PAGE__.txt`, but the
            # browser asks for `__next.a.__PAGE__.txt` (Linux builds already use that name).
            head, sep, tail = rel.partition("__next.")
            if sep and "/" in tail:
                files[head + sep + tail.replace("/", ".")] = path
    return files


class Dashboard:
    """ASGI fallback for GET/HEAD requests no API route claimed."""

    def __init__(self, files: dict[str, Path], fallback: ASGIApp):
        self.files = files
        self.fallback = fallback

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = None
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD"):
            response = self._respond(get_route_path(scope), scope.get("query_string", b""))
        if response is None:
            await self.fallback(scope, receive, send)
        else:
            await response(scope, receive, send)

    def _file(self, name: str, status: int = 200) -> Response:
        path = self.files[name]
        cache = "public, max-age=31536000, immutable" if name.startswith("_next/static/") else None
        return FileResponse(
            path,
            status_code=status,
            media_type=_TYPES.get(path.suffix),
            headers={"Cache-Control": cache or "no-cache"},
        )

    def _respond(self, path: str, query: bytes) -> Response | None:
        name = path.strip("/")
        if name in ("api", "webhooks") or name.startswith(("api/", "webhooks/")):
            return None  # unknown API paths stay JSON 404s
        if name in self.files:
            return self._file(name)
        page = f"{name or 'index'}.html"
        if page in self.files:
            return self._file(page)
        match = _DYNAMIC.fullmatch(name)
        # ".txt" is Next's page-data fetch: it must 404, not redirect
        if match and not name.endswith(".txt") and f"{match[1]}/view.html" in self.files:
            key = "name" if match[1] == "projects" else "id"
            params = parse_qsl(query.decode("latin-1"), keep_blank_values=True)
            extra = urlencode([(k, v) for k, v in params if k != key])
            url = f"/{match[1]}/view?{key}={quote(match[2], safe='')}"
            return RedirectResponse(url + (f"&{extra}" if extra else ""))
        if "404.html" in self.files:
            return self._file("404.html", 404)
        return None


def mount_dashboard(app, directory: str | Path | None = None) -> bool:
    """Attach the dashboard to ``app``. False (API only) when it has not been built."""
    root = Path(directory or os.environ.get(ENV_DIR) or _DEFAULT_DIR)
    if not (root / "index.html").is_file():
        return False
    app.router.default = Dashboard(_index(root), app.router.default)
    return True

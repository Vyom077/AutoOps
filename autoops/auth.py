"""Single-admin authentication: signed session cookie, optional static API token, login throttle.

* The admin password comes from ``AUTOOPS_ADMIN_PASSWORD``; when unset a strong one is generated
  on first start, stored in ``{DATA_DIR}/admin-password`` (mode 600) and printed ONCE in the log.
* Session cookies (``autoops_session``) are HMAC-signed with ``AUTOOPS_SECRET_KEY`` (generated into
  ``{DATA_DIR}/secret.key`` when unset). The signing key also depends on the password, so changing
  the password invalidates every session.
* :class:`AuthMiddleware` (pure ASGI, so SSE streams untouched) protects everything under
  ``/api`` except ``/api/health`` (trimmed when anonymous), ``/api/auth/*`` and
  ``/api/webhooks/*`` (token-gated when ``AUTOOPS_WEBHOOK_TOKEN`` is set); ``/health`` and
  ``/webhooks/*`` follow the same rules. Outside ``/api``, GET/HEAD requests that match no route
  are the dashboard's pages and assets and are public. It exposes
  ``request.state.authenticated`` and ``request.state.auth_required``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from starlette._utils import get_route_path
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from autoops.security_config import SecuritySettings

log = logging.getLogger(__name__)

COOKIE_NAME = "autoops_session"
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 60


def disable_for_tests() -> None:
    """Switch authentication off for apps created afterwards in this process (env override).

    The repository-level ``conftest.py`` does the same via ``AUTOOPS_AUTH_ENABLED=false``.
    """
    os.environ["AUTOOPS_AUTH_ENABLED"] = "false"


# ---- credential bootstrap ----


def _read(path: Path) -> str:
    return path.read_text().strip()


def _write_secret_file(path: Path, value: str) -> bool:
    """Create ``path`` (mode 600) with ``value``. False when it already exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as fh:
        fh.write(value + "\n")
    return True


def _banner(password: str, path: Path) -> str:
    lines = [
        "AutoOps first start: admin password generated",
        "",
        f"    {password}",
        "",
        f"Stored in {path} (mode 600). Shown only this once.",
        "Set AUTOOPS_ADMIN_PASSWORD to choose your own.",
    ]
    width = max(len(x) for x in lines) + 4
    box = ["+" + "-" * width + "+"]
    box += ["|  " + x.ljust(width - 2) + "|" for x in lines]
    box.append("+" + "-" * width + "+")
    return "\n" + "\n".join(box)


def bootstrap_credentials(sec: SecuritySettings) -> tuple[str, str]:
    """Return (admin password, secret key), generating and persisting missing ones."""
    password = sec.admin_password.strip()
    if not password:
        path = sec.data_dir / "admin-password"
        if path.exists():
            password = _read(path)
        else:
            password = secrets.token_urlsafe(18)
            if _write_secret_file(path, password):
                log.warning("%s", _banner(password, path))
            else:  # another worker won the race
                password = _read(path)
    key = sec.secret_key.strip()
    if not key:
        path = sec.data_dir / "secret.key"
        if path.exists():
            key = _read(path)
        else:
            key = secrets.token_urlsafe(48)
            if _write_secret_file(path, key):
                log.info("generated session signing key at %s", path)
            else:
                key = _read(path)
    return password, key


# ---- manager ----


@dataclass
class Session:
    token: str
    expires_at: datetime


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class AuthManager:
    def __init__(self, sec: SecuritySettings):
        self.sec = sec
        self.enabled = sec.auth_enabled
        self._password = ""
        self._key = b""
        if self.enabled:
            password, secret = bootstrap_credentials(sec)
            self._password = password
            self._key = hmac.new(
                secret.encode(),
                b"autoops-session|" + hashlib.sha256(password.encode()).digest(),
                hashlib.sha256,
            ).digest()
        self._revoked: dict[str, float] = {}
        self._failures: dict[str, deque[float]] = {}

    # -- passwords / tokens --

    def check_password(self, candidate: str) -> bool:
        a = hashlib.sha256(candidate.encode()).digest()
        b = hashlib.sha256(self._password.encode()).digest()
        return hmac.compare_digest(a, b)

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self._key, payload.encode(), hashlib.sha256).digest())

    def issue(self) -> Session:
        expires = time.time() + self.sec.session_hours * 3600
        nonce = secrets.token_urlsafe(12)
        payload = _b64(json.dumps({"exp": expires, "n": nonce}, separators=(",", ":")).encode())
        return Session(f"{payload}.{self._sign(payload)}", datetime.fromtimestamp(expires, UTC))

    def _payload(self, token: str) -> dict[str, Any] | None:
        try:
            payload, sig = token.split(".", 1)
            if not hmac.compare_digest(sig, self._sign(payload)):
                return None
            data = json.loads(_unb64(payload))
            return data if isinstance(data, dict) else None
        except (ValueError, TypeError):
            return None

    def verify_session(self, token: str | None) -> bool:
        if not self.enabled or not token:
            return False
        data = self._payload(token)
        if not data or not isinstance(data.get("exp"), int | float) or data["exp"] < time.time():
            return False
        return token not in self._revoked

    def revoke(self, token: str | None) -> None:
        data = self._payload(token) if token else None
        if not data:
            return
        now = time.time()
        self._revoked = {t: e for t, e in self._revoked.items() if e > now}
        self._revoked[token or ""] = float(data.get("exp", now))

    def check_api_token(self, candidate: str | None) -> bool:
        token = self.sec.api_token.strip()
        return bool(token and candidate and hmac.compare_digest(candidate, token))

    def check_webhook_token(self, candidate: str | None) -> bool:
        token = self.sec.webhook_token.strip()
        return bool(token and candidate and hmac.compare_digest(candidate, token))

    # -- login throttle --

    def retry_after(self, client: str) -> int:
        """Seconds until another login attempt is allowed (0 = allowed)."""
        now = time.monotonic()
        q = self._failures.get(client)
        if not q:
            return 0
        while q and now - q[0] > LOGIN_WINDOW_SECONDS:
            q.popleft()
        if not q:
            self._failures.pop(client, None)
            return 0
        if len(q) >= LOGIN_MAX_FAILURES:
            return max(1, int(LOGIN_WINDOW_SECONDS - (now - q[0])) + 1)
        return 0

    def record_failure(self, client: str) -> None:
        if len(self._failures) > 10_000:  # bound memory under a spray from many addresses
            self._failures.clear()
        self._failures.setdefault(client, deque()).append(time.monotonic())

    def clear_failures(self, client: str) -> None:
        self._failures.pop(client, None)


# ---- request helpers ----


def is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


# ---- middleware ----


def _api_path(path: str) -> str | None:
    """The route path the auth rules apply to, or None when ``path`` is outside the API."""
    if path == "/api" or path.startswith("/api/"):
        return path[4:] or "/"
    if path in ("/health", "/webhooks") or path.startswith("/webhooks/"):
        return path
    return None


def _is_dashboard_file(scope: Scope) -> bool:
    """True when no route claims the request, so only the static fallback can answer it."""
    return all(route.matches(scope)[0] == Match.NONE for route in scope["app"].routes)


class AuthMiddleware:
    def __init__(self, app: ASGIApp, manager: AuthManager):
        self.app = app
        self.auth = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        auth = self.auth
        request = Request(scope)
        authed = (
            True
            if not auth.enabled
            else auth.verify_session(request.cookies.get(COOKIE_NAME))
            or auth.check_api_token(_bearer(request))
        )
        state = scope.setdefault("state", {})
        state["authenticated"] = authed
        state["auth_required"] = auth.enabled

        path = _api_path(get_route_path(scope))
        method = scope.get("method", "GET")
        if scope["type"] == "websocket":
            if authed:
                await self.app(scope, receive, send)
            else:
                await send({"type": "websocket.close", "code": 1008})
            return

        if not auth.enabled or method == "OPTIONS":
            await self.app(scope, receive, send)
            return
        if path is None:
            if authed or (method in ("GET", "HEAD") and _is_dashboard_file(scope)):
                await self.app(scope, receive, send)
            else:
                await self._deny(scope, receive, send, "not authenticated")
            return
        if path == "/auth" or path.startswith("/auth/"):
            await self.app(scope, receive, send)
            return
        if path == "/health" and method in ("GET", "HEAD"):
            await self._health(scope, receive, send, authed)
            return
        if path == "/webhooks/git":  # verified by the route itself (HMAC / X-Gitlab-Token)
            await self.app(scope, receive, send)
            return
        if path == "/webhooks" or path.startswith("/webhooks/"):
            token = request.headers.get("x-autoops-token") or _bearer(request)
            if authed or not auth.sec.webhook_token.strip() or auth.check_webhook_token(token):
                await self.app(scope, receive, send)
                return
            await self._deny(scope, receive, send, "invalid webhook token")
            return
        if authed:
            await self.app(scope, receive, send)
            return
        await self._deny(scope, receive, send, "not authenticated")

    @staticmethod
    async def _deny(scope: Scope, receive: Receive, send: Send, detail: str) -> None:
        response = JSONResponse(
            {"detail": detail}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
        await response(scope, receive, send)

    async def _health(self, scope: Scope, receive: Receive, send: Send, authed: bool) -> None:
        """Anonymous callers only get {status, version, auth_required}."""
        start: Message | None = None
        chunks: list[bytes] = []

        async def wrapped(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
                return
            if message["type"] != "http.response.body" or start is None:
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            if start["status"] == 200:
                try:
                    data = json.loads(body)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    if authed:
                        data["auth_required"] = True
                        data.setdefault("llm_mode", self._llm_mode(scope))
                    else:
                        data = {
                            "status": data.get("status", "ok"),
                            "version": data.get("version"),
                            "auth_required": True,
                        }
                    body = json.dumps(data).encode()
            headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, wrapped)

    @staticmethod
    def _llm_mode(scope: Scope) -> str:
        try:
            return str(scope["app"].state.services.llm.mode)
        except Exception:  # noqa: BLE001
            return "off"

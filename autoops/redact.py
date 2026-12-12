"""Redaction of secrets and PII before text leaves the network.

``redact(text)`` replaces every finding with ``[REDACTED:<kind>]`` and keeps the surrounding text
intact. It is idempotent (placeholders are never matched again), uses precompiled patterns, and
never logs content.

Kinds: ``private_key``, ``url_credentials``, ``auth_header``, ``jwt``, ``api_key``, ``secret``,
``email``, ``credit_card`` and (optional) ``ip_address``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from re import Match
from typing import Any

PLACEHOLDER = "[REDACTED:{}]"
_PH_PREFIX = "[REDACTED"

KINDS = (
    "private_key",
    "url_credentials",
    "auth_header",
    "jwt",
    "api_key",
    "secret",
    "email",
    "credit_card",
    "ip_address",
)


@dataclass
class RedactionResult:
    text: str
    findings: dict[str, int] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return sum(self.findings.values())


def _ph(kind: str) -> str:
    return PLACEHOLDER.format(kind)


# ---- patterns -------------------------------------------------------------------------------

_PK_LABEL = r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?"
_PRIVATE_KEY = re.compile(
    rf"-----BEGIN {_PK_LABEL}-----.*?(?:-----END {_PK_LABEL}-----|\Z)", re.DOTALL
)

_URL_CREDS = re.compile(
    r"(?P<scheme>\b[a-zA-Z][a-zA-Z0-9+.-]*://)(?!\[REDACTED)(?P<ui>[^\s/@:?#]+:[^\s/@?#]+)@"
)

_AUTH_HEADER = re.compile(
    r"""(?P<pre>\bauthorization["']?\s*[:=]\s*["']?)(?P<scheme>(?:bearer|basic|token|bot|digest)\s+)?(?P<val>[^\s"',;]+)""",
    re.IGNORECASE,
)

_BEARER = re.compile(
    r"\b(?P<pre>bearer\s+)(?P<val>(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{8,}|[A-Za-z0-9._~+/=-]{24,})",
    re.IGNORECASE,
)

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")

_API_KEYS = re.compile(
    r"""
    (?<![A-Za-z0-9])(?:
        sk-(?:proj-|live-|svcacct-|admin-|ant-[a-z0-9]+-)?[A-Za-z0-9_-]{20,}
      | gh[pousr]_[A-Za-z0-9]{30,}
      | github_pat_[A-Za-z0-9_]{22,}
      | xox[abprs]-[A-Za-z0-9-]{10,}
      | xapp-[A-Za-z0-9-]{10,}
      | (?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{16}
      | AIza[0-9A-Za-z_-]{35}
      | (?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}
      | glpat-[A-Za-z0-9_-]{20,}
      | npm_[A-Za-z0-9]{36}
      | SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}
      | https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}
    )(?![A-Za-z0-9])
    """,
    re.VERBOSE,
)

_SECRET_WORDS = (
    r"(?:password|passwd|passphrase|secret(?:[_-]?access)?[_-]?key|secret|token|"
    r"api[_-]?key|apikey|access[_-]?key|private[_-]?key|signing[_-]?key|"
    r"encryption[_-]?key|client[_-]?secret|credentials?)"
)
_SECRET_ASSIGN = re.compile(
    r"""(?<![\w.-])(?P<key>[\w.-]*?""" + _SECRET_WORDS + r"""["']?)"""
    r"""(?P<sep>\s*(?::|=>|=)\s*)"""
    r"""(?P<val>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|[^\s,;&"'{}()\[\]<>$%`][^\s,;&"'{}()\[\]<>]*)""",
    re.IGNORECASE,
)
_NOT_SECRET_VALUES = frozenset({"true", "false", "null", "none", "nil", "undefined", "required"})

_EMAIL = re.compile(
    r"(?<![\w.%+-])(?P<local>[A-Za-z0-9._%+-]+)@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)

_CARD = re.compile(
    r"(?<![\w-])(?:\d{13,19}|\d{4}([ -])\d{4}\1\d{4}\1\d{1,7}|\d{4}([ -])\d{6}\2\d{5})(?![\w-])"
)

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4 = re.compile(rf"(?<![\w.])(?:{_OCTET}\.){{3}}{_OCTET}(?![\w]|\.\d)")
_H = r"[0-9A-Fa-f]{1,4}"
_IPV6 = re.compile(
    rf"(?<![\w:])(?:(?:{_H}:){{7}}{_H}|(?:{_H}:){{1,7}}:(?:{_H}(?::{_H}){{0,6}})?|:(?::{_H}){{1,7}})(?![\w:])"
)


def _luhn(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if flip:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        flip = not flip
    return total % 10 == 0


# ---- engine ---------------------------------------------------------------------------------


class _Counter:
    __slots__ = ("counts",)

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def hit(self, kind: str) -> str:
        self.counts[kind] = self.counts.get(kind, 0) + 1
        return _ph(kind)


def _sub(pattern: re.Pattern[str], text: str, fn: Callable[[Match[str]], str]) -> str:
    return pattern.sub(fn, text)


def redact(text: str, *, ips: bool = False) -> RedactionResult:
    """Redact ``text``. ``ips=True`` also redacts IPv4 / IPv6 addresses."""
    if not text:
        return RedactionResult(text or "")
    c = _Counter()

    text = _PRIVATE_KEY.sub(lambda m: c.hit("private_key"), text)

    def url_creds(m: Match[str]) -> str:
        return f"{m['scheme']}{c.hit('url_credentials')}@"

    text = _URL_CREDS.sub(url_creds, text)

    def auth(m: Match[str]) -> str:
        if m["val"].startswith(_PH_PREFIX):
            return m[0]
        return f"{m['pre']}{m['scheme'] or ''}{c.hit('auth_header')}"

    text = _AUTH_HEADER.sub(auth, text)

    def bearer(m: Match[str]) -> str:
        if m["val"].startswith(_PH_PREFIX):
            return m[0]
        return f"{m['pre']}{c.hit('auth_header')}"

    text = _BEARER.sub(bearer, text)
    text = _JWT.sub(lambda m: c.hit("jwt"), text)
    text = _API_KEYS.sub(lambda m: c.hit("api_key"), text)

    def secret(m: Match[str]) -> str:
        val = m["val"]
        bare = val.strip("\"'")
        if not bare or bare.startswith(_PH_PREFIX) or bare.lower() in _NOT_SECRET_VALUES:
            return m[0]
        if val[0] in "\"'":
            return f"{m['key']}{m['sep']}{val[0]}{c.hit('secret')}{val[-1]}"
        return f"{m['key']}{m['sep']}{c.hit('secret')}"

    text = _SECRET_ASSIGN.sub(secret, text)

    def email(m: Match[str]) -> str:
        if m["local"].lower() == "git":  # git@github.com:org/repo.git is an address, not PII
            return m[0]
        return c.hit("email")

    text = _EMAIL.sub(email, text)

    def card(m: Match[str]) -> str:
        digits = re.sub(r"\D", "", m[0])
        if 13 <= len(digits) <= 19 and digits[0] in "23456" and _luhn(digits):
            return c.hit("credit_card")
        return m[0]

    text = _CARD.sub(card, text)

    if ips:
        text = _IPV4.sub(lambda m: c.hit("ip_address"), text)
        text = _IPV6.sub(lambda m: c.hit("ip_address"), text)
    return RedactionResult(text, c.counts)


_SENSITIVE_KEY = re.compile(_SECRET_WORDS + r"$", re.IGNORECASE)


@dataclass
class ObjRedaction:
    value: Any
    findings: dict[str, int] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return sum(self.findings.values())


def redact_obj(obj: Any, *, ips: bool = False) -> ObjRedaction:
    """Redact every string in a nested JSON-able structure (dict keys are kept).

    Values stored under a sensitive key (``password``, ``api_key`` …) are replaced entirely.
    """
    findings: dict[str, int] = {}

    def add(more: dict[str, int]) -> None:
        for k, n in more.items():
            findings[k] = findings.get(k, 0) + n

    def walk(o: Any) -> Any:
        if isinstance(o, str):
            r = redact(o, ips=ips)
            add(r.findings)
            return r.text
        if isinstance(o, dict):
            out: dict[Any, Any] = {}
            for k, v in o.items():
                if (
                    isinstance(k, str)
                    and _SENSITIVE_KEY.search(k)
                    and isinstance(v, str | int | float)
                    and not isinstance(v, bool)
                    and str(v)
                    and not str(v).startswith(_PH_PREFIX)
                    and str(v).lower() not in _NOT_SECRET_VALUES
                ):
                    add({"secret": 1})
                    out[k] = _ph("secret")
                else:
                    out[k] = walk(v)
            return out
        if isinstance(o, list | tuple):
            return [walk(v) for v in o]
        return o

    return ObjRedaction(walk(obj), findings)

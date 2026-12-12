"""Redaction corpus: real-looking positives and false-positive negatives."""

from __future__ import annotations

import json
import time

import pytest

from autoops.redact import redact, redact_obj

PRIVATE_KEY = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun\n"
    "VTLw7onLRnrq0/IzW7yWR7QkrmBL7jTKEn5u+qKhbwKfBstIs+bMY2Zkp18gnTxK\n"
    "-----END RSA PRIVATE KEY-----"
)
JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ."
    "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
)

# (text, kind, secret substring that must disappear)
POSITIVES = [
    ("key sk-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCD in env", "api_key", "sk-proj-abcdef"),
    ("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456", "api_key", "sk-abcdefghijkl"),
    ("token ghp_abcdefghijklmnopqrstuvwxyz0123456789 leaked", "api_key", "ghp_abcdef"),
    ("github_pat_11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz0123456789ABCDEFG", "api_key", "github_pat_"),
    ("slack xoxb-123456789012-1234567890123-AbCdEfGhIjKlMnOpQrStUvWx", "api_key", "xoxb-1234"),
    ("aws AKIAIOSFODNN7EXAMPLE in config", "api_key", "AKIAIOSFODNN7EXAMPLE"),
    ("curl -H 'Authorization: Bearer abc123def456ghi789' https://x", "auth_header", "abc123def456"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "auth_header", "dXNlcjpwYXNz"),
    ("request failed with Bearer 9f8e7d6c5b4a39281706 expired", "auth_header", "9f8e7d6c5b4a"),
    (f"jwt={JWT}", "jwt", "eyJhbGciOiJIUzI1NiIs"),
    (f"got {JWT} from idp", "jwt", "SflKxwRJSMeKKF2QT4fw"),
    (f"before\n{PRIVATE_KEY}\nafter", "private_key", "MIIEowIBAAKCAQEA"),
    ("DB_PASSWORD=hunter2hunter2", "secret", "hunter2"),
    ("password: 'p@ss w0rd!'", "secret", "p@ss w0rd"),
    ('{"password": "s3cr3t-value", "user": "bob"}', "secret", "s3cr3t-value"),
    ("GET /cb?code=1&access_token=abc.def-ghi&state=x", "secret", "abc.def-ghi"),
    ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "secret", "wJalrXUtnFEMI"),
    ("{'api_key': 'zzzz-1111-2222'}", "secret", "zzzz-1111"),
    ("postgresql://app:Sup3rS3cret@db.internal:5432/app", "url_credentials", "Sup3rS3cret"),
    ("https://user:tok_123@example.com/path", "url_credentials", "tok_123"),
    ("contact alice.smith+ops@example.co.uk now", "email", "alice.smith"),
    ("card 4111 1111 1111 1111 charged", "credit_card", "4111 1111"),
    ("card=5500005555555559 declined", "credit_card", "5500005555555559"),
    ("amex 378282246310005", "credit_card", "378282246310005"),
    (
        "webhook https://hooks.slack.com/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX",
        "api_key",
        "T00000000",
    ),
]

NEGATIVES = [
    "commit 9fceb02d0ae598e95dc970b74767f19372d61af8 on main",
    "sha256:2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
    "request id 550e8400-e29b-41d4-a716-446655440000 handled",
    "upgraded to v1.24.3 and 2.0.0-rc.1 (build 20240115)",
    "2024-01-15T10:23:45.123Z INFO started worker 12:30:45",
    "epoch 1700000000000 and 1700000000",
    "max_tokens=4096 token_count: 12 tokens=77",
    "disk-usage-monitoring-alert-name task-runner-queue",
    "Authentication failed for user; bearer authentication is required",
    "git@github.com:acme/repo.git",
    "the token expired, please retry; password policy: 12 chars",
    "image redis@sha256:abcdef0123456789",
    "password=${DB_PASSWORD} secret: <redacted> token=%s",
    "order 4111111111111112 total 1234-5678-9012",
    "cpu=93.2% mem=1.5GiB uptime 12d3h version 10.2.3",
    "price 12345678901234 units",
    "id 12345678-1234-1234-1234-123456789012",
    "enabled: true secret: false token: null",
    "std::vector<int> and ns::Foo",
]


@pytest.mark.parametrize(("text", "kind", "secret"), POSITIVES)
def test_positives(text: str, kind: str, secret: str) -> None:
    r = redact(text)
    assert secret not in r.text, r.text
    assert f"[REDACTED:{kind}]" in r.text, r.text
    assert r.findings.get(kind, 0) >= 1


@pytest.mark.parametrize("text", NEGATIVES)
def test_negatives_unchanged(text: str) -> None:
    r = redact(text, ips=False)
    assert r.text == text
    assert r.findings == {}


@pytest.mark.parametrize("text", [p[0] for p in POSITIVES])
def test_idempotent(text: str) -> None:
    once = redact(text)
    twice = redact(once.text)
    assert twice.text == once.text
    assert twice.findings == {}


def test_surrounding_text_intact() -> None:
    r = redact("before DB_PASSWORD=hunter2 after")
    assert r.text == "before DB_PASSWORD=[REDACTED:secret] after"
    r = redact('{"password": "abc", "user": "bob"}')
    assert r.text == '{"password": "[REDACTED:secret]", "user": "bob"}'
    r = redact("postgres://app:pw@db:5432/x")
    assert r.text == "postgres://[REDACTED:url_credentials]@db:5432/x"
    r = redact("Authorization: Bearer abc123def456ghi789")
    assert r.text == "Authorization: Bearer [REDACTED:auth_header]"


def test_counts() -> None:
    r = redact("a@b.io c@d.io password=x1 password=x2")
    assert r.findings == {"email": 2, "secret": 2}
    assert r.count == 4


def test_ips_optional() -> None:
    text = "peer 10.1.2.3 and 2001:db8::1 and fe80::1ff:fe23:4567:890a; ts 12:30:45; v1.2.3"
    assert redact(text).text == text
    r = redact(text, ips=True)
    assert "10.1.2.3" not in r.text and "2001:db8::1" not in r.text
    assert "fe80::1ff" not in r.text
    assert r.findings == {"ip_address": 3}
    assert "12:30:45" in r.text and "v1.2.3" in r.text
    assert redact("version 1.2.3.400 / 999.1.1.1", ips=True).findings == {}


def test_redact_obj_nested() -> None:
    obj = {
        "labels": {"owner": "bob@example.com", "password": "abc", "n": 3},
        "lines": ["ok", "key sk-abcdefghijklmnopqrstuvwxyz123456"],
        "t": ("x", "AKIAIOSFODNN7EXAMPLE"),
        "flag": True,
        "none": None,
    }
    r = redact_obj(obj)
    dumped = json.dumps(r.value)
    for leaked in ("bob@example.com", "abc", "sk-abcdef", "AKIAIOSFODNN7EXAMPLE"):
        assert leaked not in dumped
    assert r.value["labels"]["n"] == 3 and r.value["flag"] is True and r.value["none"] is None
    assert r.value["labels"]["password"] == "[REDACTED:secret]"
    assert r.findings == {"email": 1, "secret": 1, "api_key": 2}
    assert obj["labels"]["password"] == "abc"  # input untouched
    assert redact_obj(r.value).findings == {}


def test_fast_on_large_input() -> None:
    blob = (
        "2024-01-15T10:23:45Z INFO handler ok id=550e8400-e29b-41d4-a716-446655440000 " * 3000
    ) + ("x" * 200_000)
    start = time.perf_counter()
    redact(blob, ips=True)
    assert time.perf_counter() - start < 3.0

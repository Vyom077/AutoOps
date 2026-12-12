"""Write deploy/langfuse/.env with random secrets (standard library only).

An existing file is never overwritten: the database volumes are tied to these values.
"""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def values() -> dict[str, str]:
    return {
        "NEXTAUTH_SECRET": secrets.token_hex(32),
        "SALT": secrets.token_hex(32),
        "ENCRYPTION_KEY": secrets.token_hex(32),
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "CLICKHOUSE_PASSWORD": secrets.token_hex(24),
        "REDIS_AUTH": secrets.token_hex(24),
        "MINIO_ROOT_PASSWORD": secrets.token_hex(24),
        "LANGFUSE_INIT_PROJECT_PUBLIC_KEY": f"pk-lf-{secrets.token_hex(16)}",
        "LANGFUSE_INIT_PROJECT_SECRET_KEY": f"sk-lf-{secrets.token_hex(16)}",
        "LANGFUSE_INIT_USER_PASSWORD": secrets.token_urlsafe(18),
    }


def render(template: str, generated: dict[str, str]) -> str:
    lines = []
    for line in template.splitlines():
        name = line.split("=", 1)[0]
        lines.append(f"{name}={generated[name]}" if name in generated else line)
    return "\n".join(lines) + "\n"


def main(directory: Path = HERE) -> int:
    target = directory / ".env"
    if target.exists():
        print(f"{target} already exists; left unchanged.")
        return 1
    generated = values()
    template = (HERE / ".env.example").read_text(encoding="utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(render(template, generated))
    print(f"Wrote {target}")
    print("Log in as LANGFUSE_INIT_USER_EMAIL with LANGFUSE_INIT_USER_PASSWORD from that file.")
    print("In AutoOps' own .env set AUTOOPS_TRACING=local, AUTOOPS_LANGFUSE_HOST, and copy the two")
    print("LANGFUSE_INIT_PROJECT_*_KEY values into AUTOOPS_LANGFUSE_PUBLIC_KEY / _SECRET_KEY.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

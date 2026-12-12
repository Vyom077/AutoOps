"""Slack incoming-webhook notifications (optional)."""

from __future__ import annotations

import logging
from collections.abc import Callable

import httpx

from autoops.egress import get_recorder
from autoops.settings_store import RuntimeSettings

log = logging.getLogger(__name__)


class SlackNotifier:
    def __init__(
        self,
        settings: Callable[[], RuntimeSettings],
        dashboard_url: str,
        client: httpx.AsyncClient | None = None,
    ):
        self._settings = settings
        self._dashboard_url = dashboard_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=5)
        self.sent: list[str] = []

    async def aclose(self) -> None:
        await self._client.aclose()

    @property
    def enabled(self) -> bool:
        return bool(self._settings().slack_webhook)

    async def notify(self, text: str, incident_id: str | None = None) -> bool:
        s = self._settings()
        if not s.slack_webhook:
            return False
        if incident_id:
            text += f"\n<{self._dashboard_url}/incidents/{incident_id}|Open in AutoOps>"
        rec = get_recorder()
        text, redactions = rec.scrub(text, s.llm_redact)
        payload: dict[str, str] = {"text": text}
        if s.slack_channel:
            payload["channel"] = s.slack_channel
        rec.record("slack", len(text.encode()), redactions)
        try:
            r = await self._client.post(s.slack_webhook, json=payload)
            r.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("slack notification failed: %s", exc)
            return False
        self.sent.append(text)
        return True

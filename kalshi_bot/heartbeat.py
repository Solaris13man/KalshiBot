"""healthchecks.io heartbeat (spec §9).

A heartbeat failure must never crash the bot, so every network error is
swallowed. ``ping_success`` hits the base URL; ``ping_fail`` hits ``/fail``.
"""

from __future__ import annotations

import logging

import requests

log = logging.getLogger("kalshi_bot.heartbeat")

_TIMEOUT = 5.0


class Heartbeat:
    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/") if url else ""

    def _ping(self, suffix: str = "") -> None:
        if not self.url:
            log.debug("no HEALTHCHECK_URL configured; skipping ping")
            return
        try:
            requests.get(self.url + suffix, timeout=_TIMEOUT)
        except requests.RequestException as exc:  # swallow everything
            log.warning("heartbeat ping failed", extra={"reason": str(exc), "suffix": suffix})

    def ping_success(self) -> None:
        self._ping("")

    def ping_fail(self) -> None:
        self._ping("/fail")

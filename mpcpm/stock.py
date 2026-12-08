"""Stock (official) firmware monitoring: what Akai's newest build is, per model.

The MPC Sample's firmware is separate from the MPC 3.x line, so it needs its own
tracker. mpcfirmware.com publishes a machine-readable map on its firmware page
(`{"name":"MPC Sample","fw":"1.4.0"}`); Akai's own download page is JS-rendered
and only covers the MPC 3 line.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from .source import CACHE, DEFAULT_TTL, SourceError, compare_versions

DEFAULT_URL = "https://mpcfirmware.com/firmware/"
# Where a reader goes to update, which is not where the version above is read from.
# mpcfirmware.com is machine-readable and covers the MPC Sample; Akai's own page is
# rendered in JavaScript, so it cannot be read here, but it is the page that offers
# the download a person actually needs.
UPDATE_PAGE = "https://www.akaipro.com/downloads-and-support/downloads/firmware/mpc/sample/"
ENTRY = re.compile(r'"([a-z0-9-]+)":\s*\{"name":"([^"]+)","fw":"([^"]+)"\}')

# The firmware page is one small request; 30 s of it is a frozen first paint.
TIMEOUT = httpx.Timeout(8.0, connect=3.0)


@dataclass
class StockFirmware:
    slug: str
    name: str
    version: str

    @property
    def series(self) -> str:
        return series(self.version)


def series(version: str) -> str:
    """'1.4.0.8' and '1.4.0' are the same release series."""
    parts = re.findall(r"\d+", version or "")
    return ".".join(parts[:3]) if parts else ""


def parse(html: str) -> dict[str, StockFirmware]:
    out: dict[str, StockFirmware] = {}
    for slug, name, version in ENTRY.findall(html):
        out[slug] = StockFirmware(slug=slug, name=name, version=version)
    return out


def fetch(url: str = DEFAULT_URL, ttl: int | None = None) -> dict[str, StockFirmware]:
    ttl = DEFAULT_TTL if ttl is None else ttl
    cache_path = CACHE / "stock.json"
    try:
        cache = json.loads(cache_path.read_text())
    except (OSError, ValueError):
        cache = {}
    hit = cache.get(url)
    if hit and time.time() - hit.get("at", 0) < ttl:
        return {k: StockFirmware(**v) for k, v in hit["models"].items()}

    try:
        r = httpx.get(url, timeout=TIMEOUT, follow_redirects=True,
                      headers={"User-Agent": "mpcpm/0.1"})
    except httpx.HTTPError as exc:
        raise SourceError(f"stock firmware: {exc}") from None
    if r.status_code >= 400:
        raise SourceError(f"stock firmware: HTTP {r.status_code}")

    models = parse(r.text)
    if not models:
        raise SourceError(f"stock firmware: nothing recognised at {url}")
    cache[url] = {"at": time.time(),
                  "models": {k: vars(v) for k, v in models.items()}}
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, indent=1, sort_keys=True))
        tmp.replace(cache_path)
    except OSError:
        pass
    return models


def cached(url: str = DEFAULT_URL) -> dict[str, StockFirmware] | None:
    """The last published list, whatever its age. Never makes a request."""
    try:
        cache = json.loads((CACHE / "stock.json").read_text())
    except (OSError, ValueError):
        return None
    hit = cache.get(url)
    if not hit or not hit.get("models"):
        return None
    return {k: StockFirmware(**v) for k, v in hit["models"].items()}


def relation(card_version: str | None, published: str) -> str:
    """How the card's stock firmware compares with what Akai publishes."""
    if not card_version:
        return "unknown"
    if series(card_version) == series(published):
        return "current"
    return ("newer available"
            if compare_versions(series(card_version), series(published)) < 0
            else "card is newer than the published list")

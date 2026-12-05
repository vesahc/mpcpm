"""Where releases come from: GitHub, cached locally, hash-verified."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

API = "https://api.github.com"
CACHE = Path(os.environ.get("MPCPM_CACHE", Path.home() / ".cache" / "mpcpm"))


class SourceError(Exception):
    pass


def normalize_version(tag: str) -> str:
    v = tag.strip()
    v = re.sub(r"^[vV](?=\d)", "", v)
    return v


def version_key(v: str) -> tuple:
    nums = re.findall(r"\d+", v)
    words = re.findall(r"[A-Za-z]+", v)
    return (tuple(int(n) for n in nums), tuple(w.lower() for w in words))


def compare_versions(a: str, b: str) -> int:
    ka, kb = version_key(a), version_key(b)
    if ka == kb:
        return 0
    return 1 if ka > kb else -1


@dataclass
class Asset:
    name: str
    url: str
    size: int


@dataclass
class Release:
    repo: str
    tag: str
    version: str
    assets: list[Asset]
    published: str | None = None


class GitHub:
    def __init__(self, token: str | None = None, timeout: float = 30.0):
        self.token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        self.timeout = timeout
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "mpcpm/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self._headers = headers

    def _get(self, url: str) -> httpx.Response:
        try:
            r = httpx.get(url, headers=self._headers, timeout=self.timeout, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise SourceError(f"{url}: {exc}") from None
        if r.status_code == 404:
            raise SourceError(f"{url}: not found")
        if r.status_code == 403 and "rate limit" in r.text.lower():
            raise SourceError("GitHub rate limit hit — set GITHUB_TOKEN")
        r.raise_for_status()
        return r

    def latest_release(self, repo: str) -> Release:
        data = self._get(f"{API}/repos/{repo}/releases?per_page=5").json()
        if not data:
            raise SourceError(f"{repo}: no releases published")
        rel = data[0]
        return Release(
            repo=repo,
            tag=rel["tag_name"],
            version=normalize_version(rel["tag_name"]),
            assets=[
                Asset(name=a["name"], url=a["browser_download_url"], size=a["size"])
                for a in rel.get("assets", [])
            ],
            published=rel.get("published_at"),
        )

    def pick_asset(self, release: Release, pattern: str) -> Asset:
        hits = [a for a in release.assets if re.search(pattern, a.name)]
        if not hits:
            raise SourceError(
                f"{release.repo} {release.tag}: no asset matches /{pattern}/ "
                f"(have: {[a.name for a in release.assets] or 'none'})"
            )
        return min(hits, key=lambda a: len(a.name))

    def published_sha256(self, release: Release, pattern: str | None, asset: Asset) -> str | None:
        """Read the author's own checksum file when they publish one."""
        if not pattern:
            return None
        hits = [a for a in release.assets if re.search(pattern, a.name)]
        if not hits:
            return None
        text = self._get(hits[0].url).text
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].lstrip("*") == asset.name:
                return parts[0].lower()
        for line in text.splitlines():
            m = re.match(r"^([0-9a-f]{64})\s+\*?(\S+)", line.strip())
            if m:
                return m.group(1)
        return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(asset: Asset, expect: str | None = None, dest_dir: Path | None = None) -> tuple[Path, str]:
    """Download to the cache, verify, and return (path, sha256)."""
    dest_dir = dest_dir or (CACHE / "assets")
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / asset.name
    if target.is_file() and target.stat().st_size == asset.size:
        digest = sha256_file(target)
        if not expect or digest == expect:
            return target, digest
    tmp = target.with_suffix(target.suffix + ".part")
    try:
        with httpx.stream("GET", asset.url, timeout=None, follow_redirects=True,
                          headers={"User-Agent": "mpcpm/0.1"}) as r:
            r.raise_for_status()
            with tmp.open("wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    fh.write(chunk)
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise SourceError(f"download {asset.name}: {exc}") from None
    digest = sha256_file(tmp)
    if expect and digest != expect:
        tmp.unlink(missing_ok=True)
        raise SourceError(f"{asset.name}: checksum mismatch (expected {expect[:12]}…, got {digest[:12]}…)")
    tmp.replace(target)
    return target, digest

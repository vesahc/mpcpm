"""Where releases come from: GitHub, cached locally, hash-verified.

Three layers of politeness, because this is polled rather than run once:
an on-disk release cache with a TTL, proper rate-limit errors instead of raw
httpx exceptions, and an Atom fallback that still reports the newest tag when
the REST API is exhausted (the feed is not rate limited).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import httpx

API = "https://api.github.com"
WEB = "https://github.com"
CACHE = Path(os.environ.get("MPCPM_CACHE", Path.home() / ".cache" / "mpcpm"))
DEFAULT_TTL = int(os.environ.get("MPCPM_CACHE_TTL", "900"))

# A watched shop page is a single request on a page we already know is slow or
# dead half the time; 25 s of stalling per page is a UI freeze, not patience.
WATCH_TIMEOUT = httpx.Timeout(8.0, connect=3.0)
# Failures are cached briefly too. Without this every `mpcpm serve` state request
# re-pays the timeout for the same dead page; with it, one failure costs one wait.
WATCH_FAIL_TTL = int(os.environ.get("MPCPM_WATCH_FAIL_TTL", "60"))

# The release inventory (`registry/releases.json`, rebuilt by CI): a pre-filled base
# layer under the local release cache. Entries carry the snapshot's generated time
# as their `at`, so the page's "release read X ago" stays honest; once the snapshot
# is older than INVENTORY_TTL it is ignored and the lookup goes to GitHub as before.
INVENTORY_TTL = int(os.environ.get("MPCPM_INVENTORY_TTL", str(8 * 3600)))
INVENTORY_URL = os.environ.get(
    "MPCPM_INVENTORY_URL",
    "https://raw.githubusercontent.com/vesahc/mpcpm/main/registry/releases.json")

# One lock for the JSON caches under CACHE. The prefetch fills them from a thread
# pool, and a read-modify-write per thread let a lookup that read the file early
# put its own snapshot back after a sibling had written a fresh entry, erasing it.
# Every writer merges under this lock instead: re-read the file, set its own key,
# replace the file atomically.
_CACHE_LOCK = threading.RLock()


def _merge_into_cache(path: Path, key: str, value: dict) -> None:
    """Set one key in a JSON cache file without dropping concurrent writers' keys."""
    try:
        with _CACHE_LOCK:
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                data = {}
            data[key] = value
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(
                f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            tmp.replace(path)
    except OSError:
        pass


# ---------------------------------------------------------------- the CI inventory
# `registry/releases.json` is written by `.github/workflows/inventory.yml` and sits
# under the local release cache: for every cache key the newer of the two wins.
_INVENTORY_MEMO: dict = {"stamp": None, "data": None}


def _file_stamp(path: Path):
    """Stat plus a hash of the first bytes.

    Inode numbers get recycled and this box's clocks are coarse enough that two
    rapid same-size atomic replaces can show identical mtime/size/inode; a stamp
    without any content is then not proof the file changed (a stale memo survived
    that way). 256 bytes is plenty to tell two snapshots apart.
    """
    st = path.stat()
    with path.open("rb") as fh:
        head = fh.read(256)
    return (st.st_mtime_ns, st.st_size, st.st_ino,
            hashlib.blake2b(head, digest_size=8).hexdigest())


def _inventory_files() -> list[Path]:
    """Where an inventory copy can be: the registry's (shipped in the wheel) and the fetched one."""
    files: list[Path] = []
    try:
        from .registry import default_registry_dir
        files.append(default_registry_dir() / "releases.json")
    except Exception:       # noqa: BLE001 - a broken registry path is not an inventory
        pass
    files.append(CACHE / "inventory.json")
    return files


def _valid_inventory(payload) -> bool:
    return (isinstance(payload, dict)
            and isinstance(payload.get("entries"), dict) and bool(payload["entries"])
            and isinstance(payload.get("generated_epoch"), (int, float)))


def load_inventory() -> dict | None:
    """The newest readable inventory, or None.

    Returns {"stamp", "generated_epoch", "entries"}; each entry is a release-cache
    entry marked `inventory: True` with `at` set to the snapshot's generated time
    (so a row built from it says how old the reading really is). The registry copy
    ages like the recipes it ships with; the fetched copy (`CACHE/inventory.json`,
    see `GitHub.fetch_inventory`) is refreshed on demand. The newer generation wins,
    and the parse is memoised per file change.
    """
    found: list[tuple[Path, tuple]] = []
    for path in _inventory_files():
        try:
            found.append((path, _file_stamp(path)))
        except OSError:
            continue
    stamp = tuple((str(p), s) for p, s in found)
    if _INVENTORY_MEMO["stamp"] == stamp:
        return _INVENTORY_MEMO["data"]
    best = None
    for path, _ in found:
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not _valid_inventory(payload):
            continue
        if best is None or float(payload["generated_epoch"]) > float(best["generated_epoch"]):
            best = payload
    data = None
    if best is not None:
        generated = float(best["generated_epoch"])
        entries = {}
        for key, entry in best["entries"].items():
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            item["at"] = generated
            item["inventory"] = True
            entries[key] = item
        data = {"stamp": stamp, "generated_epoch": generated, "entries": entries}
    _INVENTORY_MEMO["stamp"] = stamp
    _INVENTORY_MEMO["data"] = data
    return data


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
    degraded: bool = False  # version known from the Atom feed, assets unknown
    # When this value was read from the network, not when it was published. The
    # cache outlives the request that filled it, so a row that shows a version has
    # to be able to say how old the reading is; otherwise a cached release reads as
    # current however long ago it was read.
    cached_at: float | None = None
    # Published sha256 by asset name, when it is known without a request: the CI
    # inventory records the checksum files' contents, so an unauthenticated client
    # gets the author's hash without spending a request of its own.
    sha256: dict = field(default_factory=dict)

    def as_cache(self) -> dict:
        self.cached_at = time.time()
        out = {
            "at": self.cached_at,
            "tag": self.tag,
            "version": self.version,
            "published": self.published,
            "degraded": self.degraded,
            "assets": [{"name": a.name, "url": a.url, "size": a.size} for a in self.assets],
        }
        if self.sha256:
            out["sha256"] = dict(self.sha256)
        return out

    @classmethod
    def from_cache(cls, repo: str, hit: dict) -> "Release":
        return cls(
            repo=repo,
            tag=hit["tag"],
            version=hit["version"],
            published=hit.get("published"),
            degraded=hit.get("degraded", False),
            assets=[Asset(a["name"], a["url"], a["size"]) for a in hit.get("assets", [])],
            cached_at=hit.get("at"),
            sha256=dict(hit.get("sha256") or {}),
        )


# A token kept for mpcpm alone. The anonymous limit is 60 requests an hour, which one
# `serve` session of prefetched releases can spend, so every command needs one; an
# environment variable only lasts as long as the shell that exported it.
TOKEN_FILE = Path(os.environ.get("MPCPM_TOKEN_FILE",
                                 Path.home() / ".config" / "mpcpm" / "token"))


def token_from_file() -> str | None:
    try:
        text = TOKEN_FILE.read_text().strip()
    except OSError:
        return None
    return text or None


def token_source() -> str:
    """Where a token would come from, for `mpcpm auth` to report. Never the token."""
    if os.environ.get("GITHUB_TOKEN"):
        return "GITHUB_TOKEN"
    if os.environ.get("GH_TOKEN"):
        return "GH_TOKEN"
    if token_from_file():
        return str(TOKEN_FILE)
    return ""


class GitHub:
    def __init__(self, token: str | None = None, timeout: float = 30.0, ttl: int | None = None):
        self.token = (token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
                      or token_from_file())
        self.timeout = timeout
        self.ttl = DEFAULT_TTL if ttl is None else ttl
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "mpcpm/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self._headers = headers

    # ---- HTTP ---------------------------------------------------------
    def _get(self, url: str) -> httpx.Response:
        try:
            r = httpx.get(url, headers=self._headers, timeout=self.timeout, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise SourceError(f"{url}: {exc}") from None
        if r.status_code == 404:
            raise SourceError(f"{url}: not found")
        if r.status_code in (403, 429) and (
                "rate limit" in r.text.lower() or r.status_code == 429):
            raise SourceError("GitHub rate limit hit - set GITHUB_TOKEN, or wait for the hourly reset")
        if r.status_code >= 400:
            raise SourceError(f"{url}: HTTP {r.status_code}")
        return r

    # ---- release cache -------------------------------------------------
    @property
    def _cache_path(self) -> Path:
        return CACHE / "releases.json"

    def _cache_read(self) -> dict:
        """The release cache merged over the CI inventory, parsed once per change.

        One page load asks this for every recipe in the registry; parsing the same
        JSON a hundred times was most of a warm page load. For each key the newer
        entry wins: a fresh snapshot fills in what this machine has not read, a
        local read beats an older snapshot, and a newer snapshot beats a stale read.
        """
        try:
            local_stamp = _file_stamp(self._cache_path)
        except OSError:
            local_stamp = None
        inventory = load_inventory()
        stamp = (local_stamp, inventory["stamp"] if inventory else None)
        if getattr(self, "_cache_stamp", None) != stamp:
            local: dict = {}
            if local_stamp is not None:
                try:
                    local = json.loads(self._cache_path.read_text())
                except (OSError, ValueError):
                    local = {}
            merged = dict(inventory["entries"]) if inventory else {}
            for key, value in local.items():
                previous = merged.get(key)
                if (previous is None or not isinstance(value, dict)
                        or value.get("at", 0) >= previous.get("at", 0)):
                    merged[key] = value
            self._cache_parsed = merged
            self._cache_stamp = stamp
        return self._cache_parsed

    def _fresh_hit(self, hit: dict | None, refresh: bool) -> bool:
        """Whether a cache entry answers without a request.

        A local entry is good for `self.ttl` seconds; an inventory entry (stamped at
        the snapshot's generated time) for INVENTORY_TTL, longer, because the
        snapshot only moves when CI rebuilds it. A stale entry is not a refusal:
        the caller asks GitHub as before.
        """
        if not hit or refresh or hit.get("degraded"):
            return False
        age = time.time() - hit.get("at", 0)
        if age < self.ttl:
            return True
        return bool(hit.get("inventory")) and age < INVENTORY_TTL

    def _cache_put(self, key: str, value: dict) -> None:
        """Write one release cache entry, merging with what is on disk now.

        `cache[key] = ...; _cache_write(cache)` let two pool threads that read the
        same snapshot keep only the last writer's key. A refreshed pinned tag
        (HS Boot's v0.1.0-preview.6) was dropped that way sweep after sweep and
        the row kept its six-day-old "release read" age.
        """
        _merge_into_cache(self._cache_path, key, value)
        self._cache_stamp = None      # the next _cache_read parses the merged file

    def repo_stats(self, repo: str) -> dict:
        """Stars, last push, archived - cached for six hours. Empty on failure."""
        path = CACHE / "stats.json"
        try:
            cache = json.loads(path.read_text())
        except (OSError, ValueError):
            cache = {}
        hit = cache.get(repo)
        if hit and time.time() - hit.get("at", 0) < 6 * 3600:
            return hit
        try:
            data = self._get(f"{API}/repos/{repo}").json()
        except SourceError:
            return {}
        stats = {
            "at": time.time(),
            "stars": data.get("stargazers_count") or 0,
            "pushed": data.get("pushed_at"),
            "archived": bool(data.get("archived")),
        }
        _merge_into_cache(path, repo, stats)
        return stats

    def cached_release(self, repo: str) -> "Release | None":
        """A release from the on-disk cache, or None. Never makes a request.

        Listing a catalogue of 140 packages must not mean 140 round trips: the
        warm-up fills this cache, `Check app updates` refreshes it, and the page
        reads whatever is there.
        """
        hit = self._cache_read().get(repo)
        if hit and not hit.get("degraded"):
            return Release.from_cache(repo, hit)
        return None

    def cached_stats(self, repo: str) -> dict:
        """Stars and last push from the cache, whatever its age. Never a request."""
        try:
            cache = json.loads((CACHE / "stats.json").read_text())
        except (OSError, ValueError):
            return {}
        return cache.get(repo) or {}

    # One package can pin a build per firmware line (MPC 600 S: 1.6D for 1.3,
    # 2.1A for 1.4), so a tag is a second cache key beside the repo. `repo@tag`
    # cannot collide with a repo entry, which never contains '@'.
    def cached_release_at(self, repo: str, tag: str) -> "Release | None":
        """A named release from the cache. Never makes a request."""
        hit = self._cache_read().get(f"{repo}@{tag}")
        if hit and not hit.get("degraded"):
            return Release.from_cache(repo, hit)
        return None

    def release_at(self, repo: str, tag: str, refresh: bool = False) -> Release:
        """One named release, for a package that pins a build per firmware line.

        `GET /releases/tags/{tag}` asks for exactly that release, so the gate is
        answered by the build a card can actually run rather than by the newest
        one. The tag is tried as written and then in its other spelling, because
        recipes name it the way the release page does and GitHub is exact.
        """
        key = f"{repo}@{tag}"
        cache = self._cache_read()
        hit = cache.get(key)
        if self._fresh_hit(hit, refresh):
            return Release.from_cache(repo, hit)
        try:
            release = self._api_release_at(repo, tag)
        except SourceError:
            alternate = tag[1:] if tag[:1] in "vV" else f"v{tag}"
            release = self._api_release_at(repo, alternate)
        self._cache_put(key, release.as_cache())
        return release

    def _api_release_at(self, repo: str, tag: str) -> Release:
        rel = self._get(f"{API}/repos/{repo}/releases/tags/{tag}").json()
        return Release(
            repo=repo,
            tag=rel.get("tag_name") or tag,
            version=normalize_version(rel.get("tag_name") or tag),
            assets=[
                Asset(name=a["name"], url=a["browser_download_url"], size=a["size"])
                for a in rel.get("assets", [])
            ],
            published=rel.get("published_at"),
        )

    def latest_release(self, repo: str, refresh: bool = False) -> Release:
        cache = self._cache_read()
        hit = cache.get(repo)
        if self._fresh_hit(hit, refresh):
            return Release.from_cache(repo, hit)

        try:
            release = self._api_release(repo)
        except SourceError as exc:
            if "rate limit" not in str(exc).lower():
                raise
            release = self._atom_release(repo)

        self._cache_put(repo, release.as_cache())
        return release

    def _api_release(self, repo: str) -> Release:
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

    # ---- the release list, for a line whose build is not the newest tag --------
    # A tag that publishes only another platform's build (SP-16, desktop) must not
    # read as "upstream has moved on" for a line its assets do not match. Answering
    # that needs the list, not just the newest release, so it is one request per
    # repo, cached beside the single-release entries under a key that cannot
    # collide with a repo or a repo@tag.
    def releases(self, repo: str, refresh: bool = False, per_page: int = 30) -> list["Release"]:
        """Recent published releases with their assets, in GitHub's order."""
        key = f"{repo}~releases"
        cache = self._cache_read()
        hit = cache.get(key)
        if self._fresh_hit(hit, refresh):
            return [Release.from_cache(repo, item) for item in hit.get("releases", [])]
        data = self._get(f"{API}/repos/{repo}/releases?per_page={per_page}").json()
        if not isinstance(data, list):
            raise SourceError(f"{repo}: unexpected release list")
        rels = [
            Release(
                repo=repo,
                tag=rel.get("tag_name") or "",
                version=normalize_version(rel.get("tag_name") or ""),
                assets=[
                    Asset(name=a["name"], url=a["browser_download_url"], size=a["size"])
                    for a in rel.get("assets", [])
                ],
                published=rel.get("published_at"),
            )
            for rel in data
            if isinstance(rel, dict) and not rel.get("draft")
        ]
        self._cache_put(key, {"at": time.time(), "releases": [r.as_cache() for r in rels]})
        return rels

    def fetch_inventory(self, refresh: bool = False) -> bool:
        """Fetch the repository's inventory into CACHE/inventory.json; True when written.

        The copy in the registry ships with the wheel and ages with it, so a client
        asks raw.githubusercontent for the current file once the newest copy it has
        is older than half of INVENTORY_TTL. Raw fetches do not spend the API's 60
        requests an hour; a failure keeps the existing copy and normal lookups.
        """
        current = load_inventory()
        if (not refresh and current is not None
                and time.time() - current["generated_epoch"] < INVENTORY_TTL / 2):
            return False
        try:
            r = httpx.get(INVENTORY_URL, timeout=httpx.Timeout(8.0, connect=3.0),
                          follow_redirects=True, headers={"User-Agent": "mpcpm/0.1"})
        except httpx.HTTPError:
            return False
        if r.status_code >= 400:
            return False
        try:
            payload = r.json()
        except ValueError:
            return False
        if not _valid_inventory(payload):
            return False
        dest = CACHE / "inventory.json"
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(payload, indent=1, sort_keys=True))
            tmp.replace(dest)
        except OSError:
            return False
        return True

    def newest_matching_release(self, repo: str, pattern: str,
                                refresh: bool = False) -> "Release | None":
        """The newest release that publishes an asset matching `pattern`.

        Highest version wins rather than first in the list, because a re-tagged
        build can be published after a newer tag. None when no recent release
        carries a matching asset: the repo ships another platform's zip, or the
        pattern names nothing it publishes.
        """
        try:
            compiled = re.compile(pattern)
        except re.error:
            raise SourceError(f"unusable asset pattern /{pattern}/") from None
        best: Release | None = None
        for rel in self.releases(repo, refresh=refresh):
            if rel.degraded or not any(compiled.search(a.name) for a in rel.assets):
                continue
            if best is None or compare_versions(rel.version, best.version) > 0:
                best = rel
        return best

    def cached_newest_matching(self, repo: str, pattern: str) -> "Release | None":
        """`newest_matching_release` from the cache only. Never makes a request."""
        hit = self._cache_read().get(f"{repo}~releases")
        if not hit:
            return None
        try:
            compiled = re.compile(pattern)
        except re.error:
            return None
        best: Release | None = None
        for item in hit.get("releases", []):
            rel = Release.from_cache(repo, item)
            if rel.degraded or not any(compiled.search(a.name) for a in rel.assets):
                continue
            if best is None or compare_versions(rel.version, best.version) > 0:
                best = rel
        return best

    def _atom_release(self, repo: str) -> Release:
        """Newest tag from the releases feed - no quota, no asset list.

        The feed's <title> is the release *name* ("SampleBoot 1.0.6 Firmware 1.4 …"),
        so the tag has to come from the link href, not the title.
        """
        text = self._get(f"{WEB}/{repo}/releases.atom").text
        root = ET.fromstring(text)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entry = root.find("a:entry", ns)
        if entry is None:
            raise SourceError(f"{repo}: no releases in feed")
        link = entry.find("a:link", ns)
        href = link.get("href", "") if link is not None else ""
        tag = href.rsplit("/tag/", 1)[-1] if "/tag/" in href else ""
        if not tag:
            tag = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
        updated = entry.findtext("a:updated", default=None, namespaces=ns)
        release = Release(repo=repo, tag=tag, version=normalize_version(tag),
                          assets=[], published=updated, degraded=True)
        # The release page's asset list is served from an unauthenticated endpoint
        # that is not rate limited, so degraded mode can still resolve downloads.
        release.assets = self._assets_from_page(repo, tag)
        release.degraded = not release.assets
        return release

    def _assets_from_page(self, repo: str, tag: str) -> list[Asset]:
        try:
            html = self._get(f"{WEB}/{repo}/releases/expanded_assets/{tag}").text
        except SourceError:
            return []
        from urllib.parse import unquote

        seen: dict[str, Asset] = {}
        for path in re.findall(r'href="(/[^"]+?/releases/download/[^"]+)"', html):
            url = WEB + path
            name = unquote(path.rsplit("/", 1)[-1])
            seen.setdefault(name, Asset(name=name, url=url, size=0))
        return list(seen.values())

    def pick_asset(self, release: Release, pattern: str) -> Asset:
        if release.degraded:
            raise SourceError(
                f"{release.repo}: only the version is known (API rate limited); "
                f"set GITHUB_TOKEN to resolve {release.tag}'s assets"
            )
        hits = [a for a in release.assets if re.search(pattern, a.name)]
        if not hits:
            raise SourceError(
                f"{release.repo} {release.tag}: no asset matches /{pattern}/ "
                f"(have: {[a.name for a in release.assets] or 'none'})"
            )
        return min(hits, key=lambda a: len(a.name))

    def published_sha256(self, release: Release, pattern: str | None, asset: Asset) -> str | None:
        """Read the author's own checksum file when they publish one.

        A checksum the CI inventory recorded answers without a request; otherwise
        the checksum file is fetched once and every pair it lists is kept on the
        release object for the other assets of the same release.
        """
        if not pattern or release.degraded:
            return None
        if asset.name in release.sha256:
            return release.sha256[asset.name]
        hits = [a for a in release.assets if re.search(pattern, a.name)]
        if not hits:
            return None
        text = self._get(hits[0].url).text
        for line in text.splitlines():
            parts = line.split()
            if (len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0])):
                release.sha256[parts[1].lstrip("*")] = parts[0].lower()
        if asset.name in release.sha256:
            return release.sha256[asset.name]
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


# ------------------------------------------------------------ watched pages
# Some projects publish no releases and no repo - only a shop page that changes
# when a new build lands. Poll the page, reduce it to one token, and compare.
# Without a pattern the whole body is hashed, which still answers "did it change".

def _read_watch_cache(cache_path: Path) -> dict:
    try:
        return json.loads(cache_path.read_text())
    except (OSError, ValueError):
        return {}


def cached_watch(url: str) -> tuple[str, str] | None:
    """The last token read for a watched page, whatever its age. No request.

    A page that answered an hour ago is worth showing while the refresh runs; the
    alternative was a first paint waiting out a connect timeout for nothing.
    """
    hit = _read_watch_cache(CACHE / "watch.json").get(url)
    if not hit or hit.get("error") or not hit.get("token"):
        return None
    return hit["token"], hit.get("display", hit["token"])


def watch_read(url: str) -> float | None:
    """When the watched page was last read from the network, or None.

    The companion to `cached_watch` for the row: a value read hours ago is a cached
    reading, not a live one, and the page says how old it is.
    """
    hit = _read_watch_cache(CACHE / "watch.json").get(url)
    if not hit or hit.get("error"):
        return None
    return hit.get("at")


def watch_token(url: str, pattern: str | None = None,
                ttl: int | None = None) -> tuple[str, str]:
    """Return (token, display) for a watched page, cached for `ttl` seconds."""
    ttl = DEFAULT_TTL if ttl is None else ttl
    cache_path = CACHE / "watch.json"
    cache = _read_watch_cache(cache_path)
    hit = cache.get(url)
    if hit:
        age = time.time() - hit.get("at", 0)
        # A remembered failure is served back rather than retried: the page was
        # down a moment ago, and asking again on every UI refresh buys nothing.
        if hit.get("error"):
            if age < WATCH_FAIL_TTL:
                raise SourceError(hit["error"])
        elif age < ttl:
            return hit["token"], hit.get("display", hit["token"])

    if url.startswith("file://") or Path(url).exists():
        body = Path(url.replace("file://", "")).read_text(errors="replace")
    else:
        try:
            r = httpx.get(url, timeout=WATCH_TIMEOUT, follow_redirects=True,
                          headers={"User-Agent": "mpcpm/0.1"})
        except httpx.HTTPError as exc:
            _merge_into_cache(cache_path, url,
                              {"at": time.time(), "error": f"watch {url}: {exc}"})
            raise SourceError(f"watch {url}: {exc}") from None
        if r.status_code >= 400:
            msg = f"watch {url}: HTTP {r.status_code}"
            _merge_into_cache(cache_path, url, {"at": time.time(), "error": msg})
            raise SourceError(msg)
        body = r.text

    display = ""
    if pattern:
        m = re.search(pattern, body)
        if not m:
            raise SourceError(f"watch {url}: pattern /{pattern}/ found nothing")
        token = m.group(1) if m.groups() else m.group(0)
        display = token.strip()
    else:
        token = hashlib.sha256(body.encode()).hexdigest()[:12]
        display = token

    _merge_into_cache(cache_path, url,
                      {"at": time.time(), "token": token, "display": display})
    return token, display


# --------------------------------------------------- remote zip inspection
# Writing a recipe needs the archive's layout, not the archive. For a multi-hundred
# megabyte release, read the central directory with range requests instead.

def _discover_size(url: str) -> int:
    """The object's total size, from a one-byte ranged request.

    A release resolved through the Atom feed has no asset sizes, so `asset.size` is
    0 and the reader asked for `bytes=0--1`, which the CDN refuses with `501
    Unsupported client range`. `Content-Range` carries the real total; `HEAD` does
    not answer this, so ask for one byte and read only the headers.
    """
    headers = {"Range": "bytes=0-0", "User-Agent": "mpcpm/0.1"}
    with httpx.stream("GET", url, headers=headers, timeout=60,
                      follow_redirects=True) as r:
        r.raise_for_status()
        total = r.headers.get("content-range", "").rpartition("/")[2].strip()
        if total.isdigit():
            return int(total)
        length = r.headers.get("content-length", "")
        return int(length) if length.isdigit() else 0


class _RangeFile:
    def __init__(self, url: str, size: int, block: int = 1 << 16):
        self.url = url
        self.size = size if size and size > 0 else _discover_size(url)
        self.block = block
        self.pos = 0
        self._cache: dict[int, bytes] = {}

    def _block(self, start: int) -> bytes:
        idx = start // self.block
        if idx not in self._cache:
            a = idx * self.block
            b = min(a + self.block - 1, self.size - 1)
            with httpx.stream("GET", self.url, headers={"Range": f"bytes={a}-{b}",
                                                        "User-Agent": "mpcpm/0.1"},
                              timeout=60, follow_redirects=True) as r:
                r.raise_for_status()
                self._cache[idx] = b"".join(r.iter_bytes())
        return self._cache[idx]

    def seek(self, off: int, whence: int = 0) -> int:
        self.pos = (off if whence == 0 else self.pos + off if whence == 1
                    else self.size + off)
        return self.pos

    def tell(self) -> int:
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            n = self.size - self.pos
        out = b""
        while len(out) < n and self.pos < self.size:
            off = self.pos % self.block
            chunk = self._block(self.pos)[off:off + (n - len(out))]
            if not chunk:
                break
            out += chunk
            self.pos += len(chunk)
        return out

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True


def peek_namelist(asset: Asset) -> list[str]:
    """List an archive's entries without downloading it."""
    import zipfile

    try:
        reader = _RangeFile(asset.url, asset.size)
        if not reader.size:
            raise SourceError(f"could not read {asset.name} remotely: the release reports "
                              "no size and the server answered no Content-Range")
        with zipfile.ZipFile(reader) as zf:
            return zf.namelist()
    except (zipfile.BadZipFile, httpx.HTTPError) as exc:
        raise SourceError(f"could not read {asset.name} remotely: {exc}") from None

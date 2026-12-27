"""Local web UI: the card dashboard, on 127.0.0.1.

Deliberately a local HTTP server and one static page: no packaging, no signing,
no Electron, and it behaves the same on macOS and Windows. It calls the same
resolver as the CLI - there is one source of truth for what is installable.
"""

from __future__ import annotations

import json
import os
import platform
import queue
import re
import urllib.parse
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from concurrent.futures import Future, wait

from . import catalog, install, park, recognise, resolve, stock
from . import __version__
from .card import (STATE_DIR, Card, CardError, find_mounted_cards, forget_card,
                   remember_card, remembered_cards)
from .cli import _host_asset, install_row, report_block
from .registry import Registry, RegistryError, is_series, series_of
from .resolve import HOST_ALIASES as _HOST_ALIASES
from .source import (TOKEN_FILE, GitHub, SourceError, cached_watch, compare_versions,
                     download, version_key, watch_read, watch_token)

UI_PATH = Path(__file__).parent / "ui" / "index.html"


def _is_newer(latest: str, installed: str) -> bool:
    """True only when the two versions order: an unordered pair is not an update."""
    try:
        return compare_versions(latest, installed) > 0
    except Exception:  # noqa: BLE001 - a version we cannot order is not an update
        return False


def HOST_ALIAS_GET(host: str) -> str:
    """Catalogue host id → registry id, so dependence can be checked."""
    return _HOST_ALIASES.get(host, host)


def _reveal(path: Path) -> str:
    """Show a carried file where it lives, without running it.

    A carried installer is a file on the card, and "open" on a zip unpacks it, which
    is not what someone who wants to look at what is on the card means. This shows
    the file in the platform's file manager instead.
    """
    system = platform.system()
    try:
        if system == "Darwin":
            # The folder, not the file: `open -R` selects the archive, and what the
            # reader wants to see is everything the tool left beside it, including
            # anything it unpacked there.
            subprocess.Popen(["open", str(path.parent)])
            return "opened its folder in Finder"
        if system == "Windows":
            subprocess.Popen(["explorer", str(path.parent)])
            return "opened its folder in Explorer"
        subprocess.Popen(["xdg-open", str(path.parent)])
        return "opened its folder"
    except OSError as exc:
        # No file manager on this machine is not a card problem; say which failed.
        raise RegistryError(f"could not open a file manager: {exc}") from None


def _launch(path: Path) -> str:
    """Open a carried file with the platform's own opener.

    Only ever handed a path this tool staged itself, inside _mpcpm/tools, never a
    path from the request.
    """
    system = platform.system()
    if system == "Darwin":
        subprocess.Popen(["open", str(path)])
        return "opened with open"
    if system == "Windows":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return "opened with startfile"
    if path.suffix.lower() == ".appimage":
        path.chmod(path.stat().st_mode | 0o111)
        subprocess.Popen([str(path)])
        return "ran the AppImage"
    subprocess.Popen(["xdg-open", str(path)])
    return "opened with xdg-open"


class _DaemonPool:
    """A ThreadPoolExecutor-shaped pool whose workers are daemon threads.

    concurrent.futures' workers are non-daemon and its exit hook joins them, so a
    Ctrl-C during a cold sweep (~57 lookups, each up to a 30 s timeout) hung the
    terminal until a second Ctrl-C broke the join with a KeyboardInterrupt traceback.
    These workers die with the process. Every cache write is a temp file plus an
    atomic replace, so leaving one lookup on the wire loses nothing that finished.

    submit() returns a real Future, so `wait(jobs)`, result() and exceptions keep
    their usual meaning; shutdown() wakes idle workers so a finished sweep leaves no
    threads behind.
    """

    def __init__(self, max_workers: int = 8):
        self._queue: queue.Queue = queue.Queue()
        self._workers = [threading.Thread(target=self._work, daemon=True)
                         for _ in range(max(1, max_workers))]
        for worker in self._workers:
            worker.start()

    def _work(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            fn, args, kwargs, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as exc:      # noqa: BLE001 - carried by the future
                future.set_exception(exc)

    def submit(self, fn, *args, **kwargs) -> Future:
        future: Future = Future()
        self._queue.put((fn, args, kwargs, future))
        return future

    def map(self, fn, iterable):
        futures = [self.submit(fn, item) for item in iterable]
        return [f.result() for f in futures]

    def shutdown(self, wait: bool = True) -> None:
        """Retire the workers; running jobs finish, idle ones exit."""
        for _ in self._workers:
            self._queue.put(None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.shutdown(wait=False)
        return False


class App:
    def __init__(self, registry: Registry, card: Card, github=None):
        self.registry = registry
        self.card = card
        self.github = github or GitHub()
        self._lock = threading.Lock()
        self._import_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._prefetch_lock = threading.Lock()
        self._prefetching = False
        self._prefetched_at = 0.0
        self._scan_lock = threading.Lock()
        self._scanning = False
        self._scan_at: float | None = None
        # None until this process scans something: writes that happened before it
        # started are already in the snapshot the last run left behind.
        self._scanned_at_write: int | None = None
        # The first request of a run refreshes the snapshot behind the page even
        # when it is young, so a card swapped into the same slot corrects itself.
        self._scan_fresh = False
        # A rescan is queued or running: the snapshot is being reconciled, so a
        # request serves it rather than walking the card a second time.
        self._scan_pending = False
        self.last_scan = {"ms": None, "at": None}
        self.started_at = time.time()
        self.import_job = {"running": False, "started": None, "done_at": None,
                           "written": 0, "kept_local": 0, "error": None}
        self.sync_job = {"running": False, "started": None, "done_at": None,
                         "total": 0, "done": 0, "current": "", "results": [],
                         "error": None, "dry_run": False}

    def _note_progress(self, n: int, total: int, rid: str) -> None:
        """Called just before item n of `total` starts installing."""
        self.sync_job["current"] = rid
        self.sync_job["done"] = n - 1

    def start_import(self) -> dict:
        """Fetch the community catalogue in the background; the page polls state.

        Cloning a repo and writing ~120 files takes long enough that doing it
        inside the request would look like a hung page, so this only starts it.
        """
        with self._import_lock:
            if self.import_job["running"]:
                return dict(self.import_job)
            self.import_job = {"running": True, "started": time.time(),
                               "done_at": None, "written": 0, "error": None}
        threading.Thread(target=self._run_import, daemon=True).start()
        return dict(self.import_job)

    def _run_import(self) -> None:
        job = self.import_job
        try:
            result = catalog.import_samples(
                self.registry,
                progress=lambda n, rid: job.__setitem__("written", n))
            job["written"] = len(result["written"])
            job["kept_local"] = len(result.get("skipped_local") or [])
            # The recipes on disk just changed; a stale registry would keep
            # serving six packages until the server was restarted.
            self.registry = Registry.load(self.registry.root)
        except Exception as exc:  # noqa: BLE001 - surfaced to the page
            job["error"] = str(exc)
        finally:
            job["running"] = False
            job["done_at"] = time.time()

    # After a sweep, every state request in this window is pure cache: the caches
    # themselves have their own TTLs, so re-sweeping sooner buys nothing.
    PREFETCH_EVERY = 60.0

    def _self_update(self) -> str:
        """The newest published mpcpm from the cache, when it beats this build."""
        cached = getattr(self.github, "cached_release", None)
        if cached is None:          # a test double has no cache to read
            return ""
        release = cached(catalog.SELF_REPO)
        if not release:
            return ""
        try:
            return release.version if compare_versions(release.version, __version__) > 0 else ""
        except Exception:           # noqa: BLE001 - an unorderable tag is not an update
            return ""

    def _prefetch(self, force: bool = False) -> None:
        """Warm the disk caches in the background, and return at once.

        The page used to wait for a dozen GitHub lookups, two watched shop pages and
        Akai's firmware page one after another: 22 seconds on a cold cache. They are
        independent, so they go out together, and the request that starts them does
        not wait for any of them: it paints whatever the cache holds, with rows that
        have nothing yet reading "not read yet", and the page asks again in a couple
        of seconds. The first paint of a run no longer pays a timeout budget.

        The sweep keeps its single-flight flag until every job has finished, so a
        second request arriving mid-sweep starts nothing; the next sweep waits for
        the window below. `force` (Check app updates) ignores the window and the
        per-repo TTL, so pressing the button after a recent sweep asks GitHub again.
        """
        with self._prefetch_lock:
            if self._prefetching or (not force
                                     and time.time() - self._prefetched_at < self.PREFETCH_EVERY):
                return
            self._prefetching = True
            self._prefetched_at = time.time()
        pool = _DaemonPool(max_workers=8)
        jobs = []
        for recipe in self.registry:
            if recipe.verified and recipe.repo:
                if force:
                    jobs.append(pool.submit(_quiet, self.github.latest_release,
                                            recipe.repo, True))
                else:
                    jobs.append(pool.submit(_quiet, self.github.latest_release,
                                            recipe.repo))
                # A pinned build (one release per firmware line) is a cache
                # entry of its own, and the page reads only what is cached.
                # The release list answers whether upstream has moved past the
                # pin with a build for that line, so it is warmed here too.
                pinned = getattr(self.github, "release_at", None)
                if callable(pinned):
                    for tag in recipe.pinned_tags:
                        jobs.append(pool.submit(_quiet, pinned, recipe.repo, tag,
                                                *([True] if force else [])))
                    lister = getattr(self.github, "releases", None)
                    if callable(lister):
                        jobs.append(pool.submit(_quiet, lister, recipe.repo,
                                                *([True] if force else [])))
            if recipe.watch_url:
                jobs.append(pool.submit(_quiet, watch_token, recipe.watch_url,
                                        recipe.watch_pattern,
                                        *([0] if force else [])))
        fetcher = getattr(self.github, "fetch_inventory", None)
        if callable(fetcher):
            jobs.append(pool.submit(_quiet, fetcher))
        jobs.append(pool.submit(_quiet, stock.fetch))
        # The tool's own release, so the header can say when a newer one exists.
        # Without this the page reads an empty cache and stays quiet forever.
        jobs.append(pool.submit(_quiet, self.github.latest_release, catalog.SELF_REPO,
                                *([True] if force else [])))

        def finish() -> None:
            try:
                wait(jobs)
            finally:
                pool.shutdown(wait=False)
                with self._prefetch_lock:
                    self._prefetching = False

        threading.Thread(target=finish, daemon=True).start()

    def refresh_releases(self) -> None:
        """Start a release sweep that ignores the TTL: Check app updates' press.

        The ordinary prefetch honours a 15-minute TTL per repo, so pressing the button
        right after a sweep changed nothing for card packages. This asks again for every
        verified recipe, its pinned releases and its release list; the page polls the
        sweep flag and repaints when it lands.
        """
        self._prefetch(force=True)

    # A snapshot older than this is refreshed behind the page rather than in front
    # of it. A scan is one directory and a few files, so redoing it is cheap when
    # the card is awake, and it is not worth a second of the reader's time to be
    # sure of it when it is not.
    SCAN_REFRESH = 30.0
    # Past this, the page says how old the reading is instead of showing it bare.
    SCAN_STALE = 120.0

    def _scan(self) -> list:
        """Walk the card, and keep the reading on the card for the next start.

        The lock spans the walk: a request that decides it must scan and a background
        refresh can both arrive, and two walks would fight over the same temp file for
        no gain. The second one waits and finds the snapshot it wanted.
        """
        with self._scan_lock:
            # Taken before the walk: a write that lands mid-scan is not reflected in
            # what the scan saw, so the counter stays mismatched and the next request
            # scans again rather than serving a reading that raced it.
            written = self.card.writes
            started = time.perf_counter()
            found = recognise.scan(self.card, self.registry)
            self._scan_at = recognise.save_snapshot(self.card, found)
            self._scanned_at_write = written
            self._scan_fresh = True
            self.last_scan = {"ms": round((time.perf_counter() - started) * 1000, 1),
                              "at": self._scan_at}
        return found

    def _refresh_scan(self) -> None:
        """Rescan behind the page: one at a time, and never inside a request."""
        with self._scan_lock:
            if self._scanning:
                return
            self._scanning = True
        try:
            self._scan()
        except Exception:  # noqa: BLE001 - a failed rescan leaves the last one in place
            pass
        finally:
            with self._scan_lock:
                self._scanning = False
                self._scan_pending = False

    def _found(self) -> tuple[list, dict]:
        """What is on the card, from the snapshot, and how old that reading is.

        The snapshot is one small file in `.mpcpm/` beside the state file, so a
        request reads two files instead of walking the card: a volume that has gone to
        sleep, or a card behind a slow USB reader, no longer pays for a directory walk
        on every paint. A stale reading is still a reading, so it is served and
        labelled with its age while a fresh scan runs behind it.
        """
        found, at = recognise.snapshot(self.card, self.registry)
        # A write by this process is not in the snapshot, and a stale reading would
        # offer an install on top of something that just landed. A reconciliation
        # already in flight counts as covered: the write's own entries were dropped
        # from the snapshot when it happened.
        wrote = (self._scanned_at_write is not None
                 and self.card.writes != self._scanned_at_write
                 and not self._scan_pending)
        if found is None or wrote:
            # Either this card has never been scanned, or something wrote to it since
            # the last scan. There is nothing honest to paint, so this request walks
            # it once; every later one reads the snapshot.
            found = self._scan()
            return found, {"at": self._scan_at, "age": 0.0, "stale": False,
                           "ms": self.last_scan["ms"]}
        age = max(0.0, time.time() - (at or 0.0))
        if age > self.SCAN_REFRESH or not self._scan_fresh:
            threading.Thread(target=self._refresh_scan, daemon=True).start()
        return found, {"at": at, "age": round(age, 1), "stale": age > self.SCAN_STALE,
                       "ms": self.last_scan["ms"]}

    def state(self, fresh_scan: bool = False) -> dict:
        if not self.card.root.is_dir():
            raise CardError(f"the card at {self.card.root} is not mounted any more; "
                            f"choose another one with 'change'")
        # Everything below reads the cache. A cold cache shows "not read yet" in the
        # spots it has nothing for, and the next fetch fills them in.
        started = time.perf_counter()
        self._prefetch()
        rows = resolve.evaluate_all(self.registry, self.card, self.github,
                                   cached_only=True)
        # What a launcher left on the card that this tool never installed. Applied
        # before anything is rendered so those rows stop reading as installable.
        if fresh_scan:
            found = self._scan()
            scan = {"at": self._scan_at, "age": 0.0, "stale": False,
                    "ms": self.last_scan["ms"]}
        else:
            found, scan = self._found()
        rows = recognise.mark(rows, found)
        rows = resolve.annotate_reinstalls(rows, self.card)
        for row in rows:
            if not row.actionable:
                continue
            # Only the row's own clashes: conflicts audits the whole card, and the
            # same pre-existing fight was being printed on every installable row.
            line = resolve.clash_line_for(rows, self.card, row.recipe.id)
            if line:
                row.clash = True
                row.reason += " (blocks install: " + line + ")"
        # The card view answers "what can this card run"; a watched shop page with
        # no install steps is a catalogue entry, not a card item. It stays visible
        # there (and in search) without pretending it belongs on the card. A package
        # recognised on the card is card content whether or not we have steps for it.
        visible = [r for r in rows
                   if r.recipe.verified or r.installed or r.state == resolve.FOUND]
        adoptable_ids = {e.id for e in found if e.adoptable}
        # Parking is computed once and read twice: the banner batches it and each
        # row offers it, and a row that disagrees with the banner would park the
        # wrong thing. Nothing is written here.
        park_info = self.park_state()
        parkable = {cand["id"] for cand in park_info["ready"]}
        models = stock.cached()
        if models is None:
            stock_info = {"pending": True}
        else:
            sample = models.get("mpc-sample")
            stock_info = ({"version": sample.version,
                           "relation": stock.relation(self.card.firmware, sample.version),
                           # Where to get it, for the "newer available" line to link.
                           # The page the number is read from is a tracker; this is
                           # Akai's own, and it is sent with the version so the link
                           # and the claim beside it cannot drift.
                           "update_page": stock.UPDATE_PAGE}
                          if sample else None)

        launcher = self.card.detect_launcher() or ""
        return {
            "card": {"path": str(self.card.root), "name": self.card.root.name,
                     "firmware": self.card.firmware,
                     # What the selector selects. The card keeps saying which point
                     # build it is on; the list it is compared against is a series.
                     "series": series_of(self.card.firmware),
                     "firmware_source": self.card.firmware_source,
                     "launcher": launcher,
                     # The id is what the code joins on; the page shows the recipe's
                     # name, because the rest of the page calls this a boot menu.
                     "launcher_name": (self.registry.get(launcher).name
                                       if launcher in self.registry else "")},
            "stock": stock_info,
            "firmware_options": self.firmware_options(stock_info),
            # What is on the card that has no record: the page cannot offer install
            # actions for something that is already there.
            "found": [entry.as_dict() for entry in found],
            # When the card was last read, and whether the page should say so. A
            # snapshot is painted at any age: the alternative is a blank page behind
            # a sleeping volume.
            "scan": scan,
            "kinds": sorted({r.recipe.kind for r in visible}),
            "catalogue": self.catalogue(found, rows),
            "catalogue_hint": self.catalogue_hint(),
            # What parking would do, computed here and written nowhere: the page
            # shows it and the button acts on it, so both read the same list.
            "park": park_info,
            "build": {
                "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started_at)),
                # How long this request took to answer, measured by the server rather
                # than by the browser. The page prints it, because the prefetch and
                # scan constants are guesses until they are tuned against real numbers.
                "ms": round((time.perf_counter() - started) * 1000, 1),
                # A warm sweep is running behind this response. The page keeps asking
                # while this is true, so rows it filled update without a reload.
                "prefetching": bool(self._prefetching),
                # Which mpcpm this page is being served by. The page draws it in the
                # header, because a checkout and a wheel look identical otherwise.
                "version": __version__,
                # The newest published mpcpm, when it is newer than this one. Read
                # from the cache only: the page must never wait on the network, and
                # a tool that reports stale packages should report itself stale.
                "update": self._self_update(),
                # Python and the page change under a running server constantly
                # while this is being built; saying so beats "nothing happens".
                "restart_needed": UI_PATH.exists()
                                    and UI_PATH.stat().st_mtime > self.started_at,
                "registry": str(self.registry.root),
                "recipes": sum(1 for _ in self.registry),
                "drafts": (self.registry.root / "drafts").is_dir(),
                "launcher": self.card.detect_launcher() or "",
                "card": str(self.card.root),
            },
            "import_job": dict(self.import_job),
            "sync_job": dict(self.sync_job),
            "trash": self.trash_summary(),
            "hidden": len(rows) - len(visible),
            "rows": [{
                "id": r.recipe.id,
                "name": r.recipe.name,
                "kind": r.recipe.kind,
                "state": r.state.value if hasattr(r.state, "value") else str(r.state),
                "installed": r.installed,
                "latest": r.latest,
                # A parked build still tracks its release: 0.2.0 being out is
                # information even when 0.2.0 will not run here either.
                "newer": r.latest if (r.installed and r.latest and _is_newer(r.latest, r.installed)) else None,
                # Unix time the release was last read from the network, so the page
                # can say "read 40 minutes ago" instead of implying it is live.
                "release_read_at": r.cached_at,
                # Same for a watched shop page: its token is also a cached reading.
                "watch_read_at": r.watch_read_at,
                "parked": r.recipe.id in self.card.parked,
                # Is this thing on this card at all? The Card view answers that
                # question and nothing else; what could be installed here is the
                # Catalogue's job, with its own firmware filter. A tombstone whose
                # build this card refuses resolves as held, and a held row is not on
                # the card, so it belongs in the Catalogue like any other refusal.
                "on_card": bool(r.recipe.id in self.card.installed
                                or r.state in (resolve.FOUND, resolve.REMOVED)),
                "not_compatible": r.not_compatible,
                # What the recipe claims, so the row can name the firmware it wants
                # instead of saying "not compatible" and leaving the reader to guess.
                "firmware": [str(req) for req in r.recipe.firmware_claims],
                "variant": r.variant,
                # The recipe's pin shape, stated on the row: which line is pinned
                # to which tag, and the upstream release it now trails, if any.
                "pin": resolve.pin_summary(r.recipe, r.pin_behind),
                "pin_behind": r.pin_behind,
                # A tombstone whose build this card refuses has nothing to offer.
                "reinstallable": r.reinstallable,
                # Adopted records were read off the card, not installed by us: the
                # row can be forgotten without touching a file.
                "adopted": bool((self.card.installed.get(r.recipe.id) or {}).get("found")),
                # Has mpcpm written a record of its own for this? Only then does
                # Remove know which files are its to take.
                "recorded": r.recipe.id in self.card.installed,
                # One click records this one; a handful is the same call with more
                # ids, so the page can offer both without a second code path.
                "adoptable": r.recipe.id in adoptable_ids,
                "parkable": r.recipe.id in parkable,
                "checksum": r.checksum,
                "reason": r.reason,
                # The recipe's one-line description, so the Card view can say what a
                # thing is instead of only what state it is in.
                "summary": r.recipe.summary or "",
                "paid": r.recipe.paid,
                "clash": r.clash,
                "verified": r.recipe.verified,
                "manual": not r.recipe.repo,
                "watch": bool(r.recipe.watch_url),
                "stock": "stock" in {h.lower() for h in r.recipe.hosts},
                "hosts": r.recipe.hosts,
                # Runs with no boot menu: claims the boot slot itself.
                "standalone": self._standalone(r.recipe),
                "stars": r.stars,
                "pushed": r.pushed,
                "released": r.released,
                "claims": sorted(r.recipe.claims_for(self.card.detect_launcher(), self.card.firmware)),
                "tags": r.recipe.tags,
                "device_action": r.recipe.device_action,
                "notes": r.recipe.notes or "",
                "usage": r.recipe.usage or "",
                "hazards": r.recipe.hazards,
                "forced": (self.card.installed.get(r.recipe.id) or {}).get("forced"),
                "tested": r.recipe.tested,
                "repo_url": f"https://github.com/{r.recipe.repo}" if r.recipe.repo else "",
                "homepage": r.recipe.homepage or "",
            } for r in visible],
        }

    def catalogue_hint(self) -> str | None:
        """Say so when the community catalogue was never imported.

        The repository ships only hand-verified recipes on purpose; the ~130
        drafts come from `mpcpm import`, which clones the samplemods catalogue.
        Without this the first run looks like the entire product is six items.
        """
        root = self.registry.root
        if (root / "drafts").is_dir() or (root / "drafts-runmpc").is_dir():
            return None
        count = sum(1 for _ in self.registry)
        return (f"{count} hand-verified packages are here. Run `mpcpm import` to add "
                f"the community catalogue from samplemods.com (about 130 more, "
                f"unverified, install steps still missing).")

    def _standalone(self, recipe) -> bool:
        """Whether this recipe would own the boot slot with no menu on the card.

        The launcherless option: a verified card package that claims the boot
        slot when no boot menu is present. A launcher is excluded because it is
        the menu itself, and a package that only nests under a menu has no
        @boot claim to make.
        """
        if not recipe.verified or not recipe.card_installable or recipe.kind == "launcher":
            return False
        return "@boot" in recipe.claims_for(None, self.card.firmware)

    def _inventoried(self) -> dict:
        """`registry/layouts.json` - shapes checked in CI, not in this file.

        Cached on the file's mtime: a scheduled Action rewrites it, but a page
        load should not re-read it 141 times.
        """
        path = self.registry.root / "layouts.json"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {}
        cached = getattr(self, "_inventory_cache", None)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            data = {k: v.get("layout", "")
                    for k, v in json.loads(path.read_text()).items()}
        except (OSError, ValueError, AttributeError):
            return {}
        self._inventory_cache = (mtime, data)
        return data

    def _release_cached(self, recipe):
        """The release this card would install, from cache only.

        `variants:` can pin a build per firmware line, so for those the answer is
        the pinned tag when it is cached and the newest release otherwise; a
        cache miss on the pin is not worth a request per catalogue row.
        """
        cached = getattr(self.github, "cached_release", None)
        if not callable(cached):        # test doubles do not implement the cache read
            return None
        pin = recipe.release_pin_for(self.card.firmware)
        if pin:
            cached_at = getattr(self.github, "cached_release_at", None)
            if callable(cached_at):
                pinned = cached_at(recipe.repo, pin)
                if pinned is not None:
                    return pinned
        return cached(recipe.repo)

    def _latest_read_at(self, recipe) -> float | None:
        """When the release `_latest` names was read from the network, from cache only."""
        release = self._release_cached(recipe)
        return release.cached_at if release is not None else None

    def _pin_behind(self, recipe) -> str | None:
        """The upstream version a pinned line trails, read from the cache only.

        A pinned variant is compared against its own tag, so the newest release
        passing it by is invisible unless the recipe is read against upstream.
        `cached_newest_matching` answers with the newest release that actually
        publishes a build for this line; the release list it reads is warmed by
        the prefetch for every pinned recipe, beside latest_release and each tag.
        """
        pin = recipe.release_pin_for(self.card.firmware)
        if not pin:
            return None
        cached_at = getattr(self.github, "cached_release_at", None)
        cached = getattr(self.github, "cached_release", None)
        if not (callable(cached_at) and callable(cached)):
            return None
        pinned = cached_at(recipe.repo, pin)
        if pinned is None:
            return None
        pattern = recipe.asset_for(self.card.firmware)
        finder = getattr(self.github, "cached_newest_matching", None)
        if callable(finder):
            newest = finder(recipe.repo, pattern)
        else:
            newest = cached(recipe.repo)
            if newest is None:
                return None
            try:
                if not any(re.search(pattern, a.name) for a in newest.assets):
                    return None
            except re.error:
                pass
        if newest is None:
            return None
        try:
            return (newest.version
                    if compare_versions(newest.version, pinned.version) > 0 else None)
        except Exception:           # noqa: BLE001 - an unorderable tag is not a claim
            return None

    def _latest(self, recipe) -> str:
        """Newest known release version, from cache only - no request per row."""
        if not recipe.repo:
            return ""
        release = self._release_cached(recipe)
        return release.version if release else ""

    def _newer_version(self, recipe, current: str | None = None) -> str | None:
        """The newest release, but only when it really is newer than the card.

        Reads the release cache and never requests: this runs for every recipe in
        the catalogue, and a page load cannot wait on that. `current` is what is on
        the card, recorded or merely recognised.
        """
        current = current or (self.card.installed.get(recipe.id) or {}).get("version")
        if not current or not recipe.repo:
            return None
        cached = getattr(self.github, "cached_release", None)
        try:
            release = self._release_cached(recipe) if callable(cached) \
                else self.github.latest_release(recipe.repo)
        except SourceError:
            return None
        if release is None:
            return None
        try:
            return release.version if compare_versions(release.version, current) > 0 else None
        except Exception:  # noqa: BLE001 - a version we cannot order is not an update
            return None

    def catalogue(self, found: list | None = None, rows: list | None = None) -> list[dict]:
        """Everything known for this card's device family, installable or not."""
        stats = {}
        releases: dict = {}
        try:
            import json as _json

            from .source import CACHE as _CACHE

            stats = _json.loads((_CACHE / "stats.json").read_text())
        except (OSError, ValueError):
            pass
        try:
            releases = _json.loads((_CACHE / "releases.json").read_text())
        except (OSError, ValueError):
            pass
        out = []
        inventory = self._inventoried()
        staged = (self.card.state().get("staged") or {})
        # What a launcher left on the card without a record. The catalogue has to
        # know, because "install" over a working copy is the wrong offer. It is the
        # same reading the rows were marked from: `state()` has already scanned or
        # read the snapshot, and scanning twice per page load was the old cost.
        scanned = {e.id: e for e in (found if found is not None else self._found()[0])
                   if e.id}
        for recipe in self.registry:
            if recipe.is_reference or "mpc-sample" not in recipe.devices:
                continue
            target = "card" if "device" in recipe.runs_on else next(
                (t for t in recipe.runs_on if t in ("desktop", "browser", "docs")), "other")
            # A watched shop page has no release to read: its row carries when the
            # page was last read, so a cached reading is not painted as fresh. Cache
            # only: the prefetch already asked, and a catalogue row never waits.
            watch_read_at = None
            if recipe.watch_url and not recipe.repo and cached_watch(recipe.watch_url):
                watch_read_at = watch_read(recipe.watch_url)
            clash_reason = ""
            if rows is not None and recipe.verified and target == "card":
                clash_reason = resolve.clash_line_for(rows, self.card, recipe.id)
            pin_behind = self._pin_behind(recipe)
            out.append({
                "id": recipe.id,
                "name": recipe.name,
                "kind": recipe.kind,
                "verified": recipe.verified,
                "manual": not recipe.repo,
                "paid": recipe.paid,
                "stock": "stock" in {h.lower() for h in recipe.hosts},
                "hosts": recipe.hosts,
                "standalone": self._standalone(recipe),
                "tags": recipe.tags,
                "firmware": [str(f) for f in recipe.firmware_claims],
                "target": target,
                "installed": (self.card.installed.get(recipe.id) or {}).get("version"),
                "checksum": (self.card.installed.get(recipe.id) or {}).get("checksum_source"),
                "newer": self._newer_version(
                    recipe,
                    (scanned[recipe.id].version if recipe.id in scanned else None)),
                "latest": self._latest(recipe),
                "latest_read_at": self._latest_read_at(recipe),
                "pin": resolve.pin_summary(recipe, pin_behind),
                "pin_behind": pin_behind,
                "homepage": recipe.homepage or "",
                "repo_url": f"https://github.com/{recipe.repo}" if recipe.repo else "",
                "stars": int(stats.get(recipe.repo, {}).get("stars") or 0),
                "pushed": stats.get(recipe.repo, {}).get("pushed"),
                "released": (releases.get(recipe.repo) or {}).get("published"),
                "summary": (recipe.summary or "")[:140],
                "usage": recipe.usage or "",
                "hazards": recipe.hazards,
                "watch": bool(recipe.watch_url),
                "watch_read_at": watch_read_at,
                "layout": recipe.layout or inventory.get(recipe.id, ""),
                "tested": recipe.tested,
                "parked": recipe.id in self.card.parked,
                # A carried installer is a record too: mpcpm put it on the card, so
                # "hide installed" ("the catalogue already knows about this") has
                # nothing to tell you about it. Leaving it out offered Carry again
                # for something already carried, and kept the row in the list.
                "recorded": recipe.id in self.card.installed or recipe.id in staged,
                "adopted": bool((self.card.installed.get(recipe.id) or {}).get("found")),
                "on_card": bool(recipe.id in self.card.installed or recipe.id in scanned),
                "adoptable": bool(scanned.get(recipe.id) and scanned[recipe.id].adoptable),
                "found_version": (scanned[recipe.id].version if recipe.id in scanned else None),
                "staged": (staged.get(recipe.id) or {}).get("version"),
                "clash": bool(clash_reason),
                "clash_reason": clash_reason,
            })
        out.sort(key=lambda r: (r["kind"], -r["stars"], r["name"].lower()))
        return out

    def tools(self, only_installed: bool = False) -> list[dict]:
        """Desktop/browser items with their newest release, for update checking.

        Deliberately separate from /api/state: polling ~30 repos on every page
        load would burn the API budget, so the page asks for this on demand.

        The lookups are independent HTTP calls, so they run together: sequential
        they were 33 round trips of waiting, which is why this felt broken.
        """
        entries = []
        staged = self.card.state().get("staged") or {}
        for recipe in self.registry:
            if recipe.is_reference or "device" in recipe.runs_on or not recipe.repo:
                continue
            entries.append({"id": recipe.id, "name": recipe.name, "kind": recipe.kind,
                            "repo_url": f"https://github.com/{recipe.repo}",
                            "homepage": recipe.homepage or "", "latest": None,
                            "no_release": False, "error": "",
                            "carried": bool(staged.get(recipe.id))})
        if only_installed:
            entries = [e for e in entries if e["carried"]]

        def look(entry):
            try:
                entry["latest"] = self.github.latest_release(
                    self.registry.get(entry["id"]).repo).version
            except SourceError as exc:
                # A repo that never published a release is a fact about the tool,
                # not a failed lookup: GitHub answered. Counting it as unread made
                # a normal sweep look broken (22 of 33 "could not be read").
                if "no releases published" in str(exc).lower():
                    entry["no_release"] = True
                else:
                    entry["error"] = str(exc)
            return entry

        if not entries:
            return []
        with _DaemonPool(max_workers=8) as pool:
            return list(pool.map(look, entries))

    def firmware_builds(self, stock_info: dict | None = None) -> list[str]:
        """Every point build anything here knows about, newest first.

        Three sources, because each one alone leaves a hole: what the recipes state,
        what Akai publishes, and what this card says it is on. A card records what
        it is on, so this is the list a series is resolved against - not a list
        anything is offered to install from.
        """
        seen: set[str] = set()
        for recipe in self.registry:
            for req in recipe.firmware_claims:
                if req.version.count(".") >= 2:
                    seen.add(req.version)
        if stock_info and stock_info.get("version"):
            version = stock_info["version"]
            if version.count(".") >= 2:
                seen.add(version)
        if self.card.firmware:
            seen.add(self.card.firmware)
        return sorted(seen, key=version_key, reverse=True)

    def firmware_options(self, stock_info: dict | None) -> list[str]:
        """The stock-firmware selector: one entry per stock line, newest first.

        Akai ships point builds, but MP Selector speaks one API per major line, so
        listing 1.3.0.12 and 1.3.0.13 side by side would offer a choice that does
        not change anything. The build a card is actually on stays visible on the
        line below the selector.
        """
        return sorted({series_of(v) for v in self.firmware_builds(stock_info)},
                      key=version_key, reverse=True)

    def resolve_firmware(self, value: str) -> str:
        """The build to record for a value picked in the selector.

        A series is what gets picked, a point build is what gets recorded: the
        newest known build in that line, or the card's own build when it is already
        there - so re-picking the current line is a no-op rather than an upgrade.
        A line nothing states a build for (Akai has published one, no recipe yet)
        is recorded as the series itself; the gate answers for that too.
        """
        if not is_series(value):
            return value
        if self.card.firmware and series_of(self.card.firmware) == value:
            return self.card.firmware
        builds = [v for v in self.firmware_builds() if series_of(v) == value]
        return builds[0] if builds else value

    def sync(self, ids: list[str], dry_run: bool = False) -> dict:
        with self._lock:
            return self._sync(ids, dry_run)

    def start_sync(self, ids: list[str], dry_run: bool = False) -> dict:
        """Install in a background thread so the page can show progress.

        An install is a download plus a card write per package - minutes for a
        batch - and a single POST that returns at the end looks like a hang.
        """
        # Reject nonsense before starting a job: an unknown id is a caller bug,
        # not something to report from inside a thread.
        known = {r.id for r in self.registry}
        unknown = [i for i in ids if i not in known]
        if unknown:
            return {"ok": False,
                    "errors": [f"unknown package(s): {', '.join(unknown)}"],
                    "results": []}
        with self._sync_lock:
            if self.sync_job["running"]:
                return dict(self.sync_job)
            self.sync_job = {"running": True, "started": time.time(), "done_at": None,
                             "total": len(ids), "done": 0, "current": "",
                             "results": [], "error": None, "dry_run": dry_run}
        threading.Thread(target=self._run_sync, args=(list(ids), dry_run),
                         daemon=True).start()
        return dict(self.sync_job)

    def _card_changed(self, *ids: str) -> None:
        """A write landed: update the reading now, and reconcile it behind the page.

        The action knows what it touched, so the page does not have to wait for a
        walk: the entries for those ids are dropped in place (what they said is no
        longer true, whether the write installed something or took it off), and a
        real scan reconciles the rest in a background thread. On a warm card that
        scan is about a tenth of a second; on a slow one it is nobody's problem.
        """
        if ids:
            recognise.drop_snapshot(self.card, set(ids))
        with self._scan_lock:
            self._scan_pending = True
        threading.Thread(target=self._refresh_scan, daemon=True).start()

    def _run_sync(self, ids: list[str], dry_run: bool) -> None:
        job = self.sync_job
        try:
            with self._lock:
                out = self._sync(ids, dry_run, on_item=self._note_progress)
            job["results"] = out.get("results", [])
            job["error"] = "; ".join(out.get("errors") or []) or None
        except Exception as exc:  # noqa: BLE001 - surfaced to the page
            job["error"] = str(exc)
        finally:
            if not dry_run:
                self._card_changed(*[r.get("id") for r in job["results"]
                                     if r.get("ok") and r.get("id")])
            job["done"] = job["total"]
            job["current"] = ""
            job["running"] = False
            job["done_at"] = time.time()

    def _sync(self, ids: list[str], dry_run: bool = False, on_item=None) -> dict:
        rows = resolve.evaluate_all(self.registry, self.card, self.github)
        by_id = {r.recipe.id: r for r in rows}
        unknown = [i for i in ids if i not in by_id]
        if unknown:
            return {"ok": False, "errors": [f"unknown package(s): {', '.join(unknown)}"],
                    "results": []}
        # A boot menu owns the card root; everything else only nests under it
        # once it is there. Judging the whole batch up front therefore refuses the
        # normal first run ("the menu, plus one system"), so menus install first
        # and every item is re-checked against the card as it stands at that
        # moment - after the menu has landed, the system nests and passes.
        ordered = sorted(ids, key=lambda i: (by_id[i].recipe.kind != "launcher",
                                             ids.index(i)))
        results = []
        planned_launcher = self.card.detect_launcher()
        accepted: set[str] = set()
        for n, rid in enumerate(ordered, 1):
            if on_item:
                on_item(n, len(ordered), rid)
            row = by_id[rid]
            # An explicitly named REMOVED row is a reinstall - that is what the
            # Reinstall button is for. `actionable` stays narrow so "install all"
            # never resurrects something the user took off.
            if not row.actionable and row.state != resolve.REMOVED:
                results.append({"id": rid, "ok": False,
                                "message": f"nothing to do ({row.state})"})
                continue
            fresh = resolve.evaluate(row.recipe, self.card, self.github)
            if fresh.actionable:
                row = fresh
            # A menu in this batch owns the root for everything that follows, even
            # on a dry run where it is never actually written.
            if row.recipe.kind == "launcher" and not row.installed:
                planned_launcher = row.recipe.id
            # judged together with what this batch already accepted: a menu and a
            # root OS look fine one at a time and impossible together
            problems = resolve.conflicts(rows, self.card, accepted | {rid},
                                         launcher=planned_launcher)
            if problems:
                message = problems[0].replace(" - only one can own it", "")
                holders = [r.recipe.name for r in rows
                           if r.installed and r.recipe.id != rid
                           and r.recipe.id in message]
                if holders:
                    message += f" - remove {holders[0]} first"
                results.append({"id": rid, "ok": False, "message": message})
                continue
            if row.not_compatible:
                results.append({"id": rid, "ok": False,
                                "message": row.reason + " - install it with 'mpcpm sync "
                                           f"--only {rid} --force-firmware' to record the override"})
                continue
            try:
                # A parked build sits in `_<name>` - off the menu but still on the
                # card. An update writes the claimed paths, so the folder has to
                # come back first, or the card keeps the hidden copy and gains a
                # live one beside it.
                was_parked = rid in self.card.parked
                if was_parked and not dry_run:
                    park.unpark(self.card, [rid])
                out = install_row(row, self.card, self.github, dry_run=dry_run)
                if was_parked:
                    out["unparked"] = True
                results.append(out)
                accepted.add(rid)
            except (SourceError, install.InstallError) as exc:
                if was_parked and not dry_run:
                    self._repark(rid)   # leave the card as it was
                results.append({"id": rid, "ok": False, "message": str(exc)})
        return {"ok": all(r.get("ok") for r in results), "results": results, "errors": []}

    def _repark(self, rid: str) -> None:
        """Put a build back behind `_` when the install that unpacked it failed."""
        target = self.card.firmware or ""
        ready, _ = park.candidates(self.registry, self.card, target)
        again = [cand for cand in ready if cand.id == rid]
        if again:
            park.park(self.card, again, target)

    def remove(self, rid: str) -> dict:
        with self._lock:
            recipe = self.registry.get(rid)
            dependents = [r.name for r in self.registry
                          if rid in {HOST_ALIAS_GET(h) for h in r.hosts}]
            # Systems installed under a launcher live inside it: taking the
            # launcher away leaves them on the card but unbootable.
            stranded = install.stranded_by_removing(self.card, recipe)
            entry = install.uninstall(recipe, self.card)
            self._card_changed(rid)
            return {"ok": True, "id": rid, "removed": entry, "dependents": dependents,
                    "stranded": stranded}

    def adopt(self, ids: list[str]) -> dict:
        """Record packages a launcher already put on the card. Writes a record only."""
        with self._lock:
            found = {e.id: e for e in recognise.scan(self.card, self.registry) if e.id}
            unknown = [rid for rid in ids if rid not in found]
            if unknown:
                return {"ok": False, "errors": ["not on this card: " + ", ".join(unknown)]}
            stamp = self.card.firmware
            if self.card.firmware_recorded is None and stamp:
                self.card.record_firmware(stamp)
            done, refused, kept = [], [], {}
            for rid in ids:
                entry = found[rid]
                if not entry.adoptable:
                    refused.append(f"{entry.recipe.name}: {entry.reason or entry.status}")
                    continue
                record = recognise.adopt(entry, self.card)
                done.append({"id": rid, "name": entry.recipe.name,
                             "version": record["version"],
                             "files": len(record["files"]), "path": entry.path})
                left = recognise.data_left_alone(entry, self.card)
                if left:
                    kept[rid] = left
            if done:
                self._card_changed(*[d["id"] for d in done])
            return {"ok": True, "adopted": done, "refused": refused, "kept": kept,
                    "firmware": self.card.firmware_recorded}

    def forget(self, ids: list[str]) -> dict:
        """Drop adopted records, or a removal record with no trash copy left.

        A removed row whose copy is gone has only its tombstone; forgetting that
        clears the row and nothing else. A removal whose copy is still in the trash
        is refused here: Restore or Delete is the choice that row offers.
        """
        with self._lock:
            state = self.card.state()
            installed = state.get("installed", {})
            removed = state.get("removed", {}) or {}
            dropped, refused = [], []
            for rid in ids:
                entry = installed.get(rid)
                if entry is not None:
                    if not entry.get("found"):
                        refused.append(f"{rid}: installed by mpcpm, so its record is "
                                       f"what remove works from")
                    else:
                        dropped.append(rid)
                        installed.pop(rid, None)
                    continue
                tomb = removed.get(rid)
                if tomb is None:
                    refused.append(f"{rid}: no record on this card")
                    continue
                rel = tomb.get("trash")
                if rel and (self.card.root / rel).is_dir():
                    refused.append(f"{rid}: its trash copy is still on the card - "
                                   f"Restore or Delete it first")
                    continue
                dropped.append(rid)
                removed.pop(rid, None)
            if dropped:
                self.card.save_state(state)
                self._card_changed(*dropped)
            return {"ok": True, "forgotten": dropped, "refused": refused}

    def trash_summary(self) -> dict:
        items = install.trashed(self.card)
        return {"items": len(items),
                "bytes": sum(i["bytes"] for i in items),
                "names": [i["id"] for i in items],
                # The page lists them under the card, so an id alone is not enough
                # to recognise what was taken off.
                "entries": [{"id": i["id"],
                             "name": (self.registry.get(i["id"]).name
                                      if i["id"] in self.registry else i["id"]),
                             "version": i.get("version"),
                             "bytes": i["bytes"],
                             "removed_at": i.get("removed_at") or 0,
                             "kind": i.get("kind") or "removed",
                             "trash": i["trash"],
                             "path": i.get("path") or ""} for i in items]}

    def trash_delete(self, key: str) -> dict:
        """Delete one row of the trash for good, by the folder it lists.

        One row, named: `empty-trash --all` stays the only bulk irreversible step, so
        nothing here takes a list or a wildcard.
        """
        with self._lock:
            try:
                out = install.delete_trashed(self.card, key)
            except install.InstallError as exc:
                return {"ok": False, "errors": [str(exc)]}
            return {"ok": True, **out}

    def restore(self, rid: str) -> dict:
        """Put a removed package back from the trash - the undo for `remove`."""
        with self._lock:
            try:
                out = install.restore(self.card, rid)
            except install.InstallError as exc:
                return {"ok": False, "errors": [str(exc)]}
            self._card_changed(rid)
            return {"ok": True, **out}

    def stage(self, rid: str) -> dict:
        """Download a computer-side tool's release and keep it on the card."""
        with self._lock:
            recipe = self.registry.get(rid)
            if not recipe.repo:
                raise RegistryError(f"{rid} has no public release to download")
            release = self.github.latest_release(recipe.repo)
            try:
                asset = self.github.pick_asset(release, recipe.asset)
            except SourceError:
                asset = _host_asset(release.assets)
                if asset is None:
                    raise SourceError(
                        f"{rid}: nothing to download for this platform "
                        f"(have: {[a.name for a in release.assets]})") from None
            expect = self.github.published_sha256(release, recipe.sha256_asset, asset)
            path, digest = download(asset, expect)
            entry = install.stage(recipe, path, self.card, release.version, digest)
            self._card_changed(rid)
            return {"ok": True, "id": rid, "version": release.version,
                    "file": entry["file"], "sha256": digest}

    def _carried_file(self, rid: str) -> tuple[Path, dict]:
        """The file a carried tool lives in, checked to be inside the tools folder."""
        entry = (self.card.state().get("staged") or {}).get(rid)
        if not entry:
            raise RegistryError(f"{rid} is not carried on this card - 'mpcpm stage {rid}'")
        base = (self.card.root / "_mpcpm" / "tools").resolve()
        target = (self.card.root / str(entry.get("file") or "")).resolve()
        # Never trust a stored path either: it must live under the tools folder.
        if base not in target.parents:
            raise RegistryError(f"{rid}: carried file is outside the tools folder")
        if not target.is_file():
            raise RegistryError(f"{rid}: the carried file is gone ({entry.get('file')})")
        return target, entry

    def open_tool(self, rid: str) -> dict:
        """Launch a file that `mpcpm stage` put on the card."""
        target, entry = self._carried_file(rid)
        return {"ok": True, "id": rid, "how": _launch(target),
                "file": entry.get("file"), "version": entry.get("version")}

    def uncarry(self, rid: str) -> dict:
        """Take a carried installer off the card, into the trash like anything else."""
        with self._lock:
            return install.uncarry(rid, self.card)

    def reveal_tool(self, rid: str) -> dict:
        """Show the carried file in the file manager, without running it."""
        target, entry = self._carried_file(rid)
        return {"ok": True, "id": rid, "how": _reveal(target),
                "file": entry.get("file"), "version": entry.get("version")}

    # ---- which card ---------------------------------------------------
    # A folder is offered as a card when it carries one of these. The same test
    # `find_mounted_cards` uses, so the list and a typed path agree.
    CARD_MARKERS = ("autorun", "firmware", STATE_DIR)

    def _ask_for_folder(self) -> tuple[str | None, str]:
        """Ask the desktop for a folder, the way the Finder does. macOS only.

        Returns (path, reason). A dismissed dialog is (None, "cancelled"); no
        desktop session is (None, "no desktop session"), because a server started
        over SSH cannot open a window on the machine that is looking at the page.
        """
        if sys.platform != "darwin":
            return None, "no desktop session"
        if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
            return None, "no desktop session"
        script = ('POSIX path of (choose folder with prompt '
                  '"Choose the MPC Sample card")')
        try:
            done = subprocess.run(["osascript", "-e", script], capture_output=True,
                                  text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            return None, "the folder dialog did not answer"
        if done.returncode != 0:
            # osascript exits non-zero when the dialog is cancelled; that is a
            # choice, not an error, and the page should say so quietly.
            return None, "cancelled"
        return (done.stdout.strip() or None), "cancelled"

    def ask_for_card(self) -> dict:
        """Switch to whatever the user picks in the Finder's folder dialog."""
        path, reason = self._ask_for_folder()
        if not path:
            if reason == "cancelled":
                return {"ok": False, "cancelled": True}
            return {"ok": False, "errors": [f"{reason}: type the path instead"]}
        return {"ok": True, **self.choose_card(path)}

    def cards(self) -> dict:
        """The cards this server can act on, and which one it is showing.

        The card being served, then whatever is mounted, then the cards used before.
        The last group is the point: a volume has a name while it is mounted and none
        while it is not, so yesterday's card cannot be found by scanning, and the page
        is where you go to pick it without walking the Finder again.
        """
        current = self.card.root
        mounted = [Path(p).resolve() for p in find_mounted_cards()]
        # The same card under another volume name: the id in its state file says so,
        # so the memory is re-pointed at the new path instead of growing a dead row
        # every time macOS mounts it as MPC4GB-1.
        for root in mounted:
            try:
                cid = Card(root).card_id
            except CardError:
                continue
            if not cid:
                continue
            for entry in remembered_cards():
                if entry["id"] == cid and entry["path"] != root:
                    remember_card(root, cid)

        out: list[dict] = []

        def add(root: Path, remembered: bool) -> None:
            if any(entry["path"] == str(root) for entry in out):
                return
            out.append({**self._card_entry(root, current), "remembered": remembered})

        # Only cards that are actually there are offered. A remembered card that is
        # unplugged is not a dead row: it simply is not a choice right now, and it
        # comes back the moment its volume is mounted again.
        if current.is_dir():
            add(current, False)
        for root in mounted:
            add(root, False)
        for entry in remembered_cards():
            path = entry["path"]
            if not path.is_dir():
                continue
            if not any((path / marker).exists() for marker in self.CARD_MARKERS):
                # The folder is there and holds no autorun/, firmware/ or .mpcpm/:
                # formatted or emptied, so it is not a card any more.
                forget_card(path)
                continue
            add(path, True)
        return {"cards": out, "current": str(current)}

    def token_info(self) -> dict:
        """Where a GitHub token is coming from, never the token itself."""
        from .source import token_source
        return {"source": token_source()}

    def save_token(self, token: str) -> dict:
        """Keep a GitHub token for every command, the same file `mpcpm auth` writes."""
        token = (token or "").strip()
        if not token:
            return {"ok": False, "errors": ["no token given"]}
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(token + "\n")
        try:
            TOKEN_FILE.chmod(0o600)
        except OSError:
            pass
        # This server keeps running with what it had; pick the new token up now so the
        # next request does not need a restart. A test double is left alone.
        if hasattr(self.github, "token"):
            self.github = GitHub()
        return {"ok": True, "source": str(TOKEN_FILE)}

    def forget_card(self, path: str) -> dict:
        """Drop one card from the remembered list. Nothing on the card changes."""
        target = Path(path).expanduser().resolve()
        if target == self.card.root:
            return {"ok": False, "errors": ["that is the card being shown"]}
        if not forget_card(target):
            return {"ok": False, "errors": [f"{target} is not in the remembered list"]}
        return {"ok": True, "forgot": str(target)}

    def _card_entry(self, root: Path, current: Path) -> dict:
        if not root.is_dir():
            # A card that was unplugged: list it as gone rather than failing the
            # whole listing, so the page can offer the ones that are still there.
            return {"path": str(root), "name": root.name, "current": root == current,
                    "mounted": False, "firmware": "", "launcher": "", "id": None,
                    "initialised": False}
        card = Card(root)
        return {"path": str(root), "name": root.name,
                "current": root == current,
                # The name the card carries in its own state file, when it has one.
                "id": card.card_id,
                # A card that was unmounted while the page was open still lists,
                # so the page can say so instead of failing on a dead path.
                "mounted": root.is_dir(),
                "firmware": card.firmware or "",
                "launcher": card.detect_launcher() or "",
                "initialised": card.state_path.is_file()}

    def choose_card(self, path: str) -> dict:
        """Point the page at another card, without restarting the server.

        Swapping the slot and restarting was the only way to manage a second card,
        which reads as a crash to anyone who has not memorised the command line.
        No record is touched here. The next state request scans the card it finds,
        and that scan writes the card's own `.mpcpm/scan.json` the way every scan
        does, so switching costs one write on the card being switched to.
        """
        if self.sync_job.get("running"):
            return {"ok": False, "errors": ["an install is running; wait for it to finish"]}
        target = Path(path).expanduser()
        if not target.is_dir():
            return {"ok": False, "errors": [f"no folder at {target}"]}
        if not any((target / marker).exists() for marker in self.CARD_MARKERS):
            return {"ok": False, "errors": [
                f"{target} holds no autorun/, firmware/ or {STATE_DIR}/, so it does not "
                f"look like a card"]}
        with self._lock:
            self.card = Card(target)
            # so the page can offer it next time, and by id so a remount is the
            # same card rather than a second entry
            remember_card(self.card.root, self.card.ensure_card_id())
            # A different card is a different reading: drop what was cached about
            # the old one so the next request walks it instead of painting it.
            self._scan_at = None
            self._scan_fresh = True
            self._scanned_at_write = None
            self.last_scan = {"ms": None, "at": None}
        return {"ok": True, "card": self._card_entry(self.card.root, self.card.root)}

    def set_firmware(self, firmware: str) -> dict:
        value = self.resolve_firmware(firmware.strip())
        # The selector is the control that starts a card being managed, so it has to
        # work on a card that has never been initialised. Refusing there made the
        # dropdown look dead on exactly the card it matters most for.
        self.card.record_firmware(value)
        return {"ok": True, "firmware": value, "series": series_of(value)}

    # ---- parking -----------------------------------------------------
    def park_state(self) -> dict:
        """What parking would do here, computed without writing anything."""
        problem = park.launcher_problem(self.card)
        target = self.card.firmware
        ready, unclear = ([], []) if problem else park.candidates(self.registry, self.card, target)
        return {
            "firmware": target,
            "problem": problem,
            "ready": [cand.as_dict() for cand in ready],
            "unclear": unclear,
            # The name rides along: the page shows this list, and an id is not
            # something to read on a page that otherwise says MPCTRACKER.
            "parked": [{"id": rid,
                        "name": (self.registry.get(rid).name if rid in self.registry else rid),
                        **info}
                       for rid, info in sorted(self.card.parked.items())],
        }

    def park(self, firmware: str | None = None, ids: list[str] | None = None,
             dry_run: bool = False) -> dict:
        problem = park.launcher_problem(self.card)
        if problem:
            return {"ok": False, "errors": [problem]}
        target = (firmware or self.card.firmware or "").strip()
        ready, unclear = park.candidates(self.registry, self.card, target)
        if ids:
            wanted = set(ids)
            missing = wanted - {cand.id for cand in ready}
            if missing:
                return {"ok": False, "unclear": unclear,
                        "errors": [f"cannot park {', '.join(sorted(missing))} here"]}
            ready = [cand for cand in ready if cand.id in wanted]
        if not ready:
            return {"ok": True, "parked": [], "unclear": unclear, "dry_run": dry_run}
        done, refused = park.park(self.card, ready, target, dry_run=dry_run)
        return {"ok": not refused, "parked": done, "unclear": unclear,
                "errors": refused, "dry_run": dry_run}

    def unpark(self, ids: list[str] | None = None, dry_run: bool = False) -> dict:
        done, missing = park.unpark(self.card, ids or None, dry_run=dry_run)
        return {"ok": not missing, "restored": done, "errors": missing}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "mpcpm"

        def log_message(self, *args):  # quiet by default
            pass

        def _send(self, body: bytes, ctype: str, code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(json.dumps(obj).encode(), "application/json", code)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(UI_PATH.read_bytes(), "text/html; charset=utf-8")
            elif self.path.split("?")[0] == "/api/state":
                # ?fresh=1 is the Rescan button: it walks the card instead of reading
                # the snapshot. Nothing else should, because that is the wait.
                fresh = "fresh=1" in (self.path.split("?")[1] if "?" in self.path else "")
                try:
                    self._json(app.state(fresh_scan=fresh))
                except Exception as exc:  # noqa: BLE001 - surface it to the page
                    self._json({"error": str(exc)}, 500)
            elif self.path.startswith("/api/report"):
                rid = (self.path.split("?")[1] if "?" in self.path else "").split("&")
                rid = next((p.split("=", 1)[1] for p in rid if p.startswith("id=")), "")
                try:
                    recipe = app.registry.get(rid)
                    block = report_block(recipe, app.github)
                    title = (f"[verify] {recipe.id} "
                             f"{(app.card.installed.get(recipe.id) or {}).get('version', '')}"
                             f" on {app.card.firmware or 'unknown'}")
                    url = ("https://github.com/vesahc/mpcpm/issues/new"
                           "?template=verification.yml&title=" + urllib.parse.quote(title))
                    self._json({"id": rid, "block": block, "url": url})
                except RegistryError as exc:
                    self._json({"error": str(exc)}, 404)
            elif self.path.split("?")[0] == "/api/token":
                self._json(app.token_info())
            elif self.path.split("?")[0] == "/api/cards":
                try:
                    self._json(app.cards())
                except Exception as exc:  # noqa: BLE001
                    self._json({"error": str(exc)}, 500)
            elif self.path.startswith("/api/tools"):
                # ?scope=carried checks only what is already on this card: the
                # full sweep is ~33 repos, which is not what you want every time.
                carried_only = "scope=carried" in (self.path.split("?")[1] if "?" in self.path else "")
                try:
                    self._json({"tools": app.tools(only_installed=carried_only)})
                except Exception as exc:  # noqa: BLE001
                    self._json({"error": str(exc)}, 500)
            else:
                self._send(b"not found", "text/plain", 404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json({"ok": False, "errors": ["bad JSON"]}, 400)
                return
            try:
                if self.path == "/api/sync":
                    ids = [str(i) for i in body.get("ids") or []]
                    if not ids:
                        self._json({"ok": False, "errors": ["no ids"]}, 400)
                        return
                    self._json(app.start_sync(ids, bool(body.get("dry_run"))))
                elif self.path == "/api/card":
                    self._json(app.choose_card(str(body.get("path") or "")))
                elif self.path == "/api/card/forget":
                    self._json(app.forget_card(str(body.get("path") or "")))
                elif self.path == "/api/token":
                    self._json(app.save_token(str(body.get("token") or "")))
                elif self.path == "/api/card/ask":
                    self._json(app.ask_for_card())
                elif self.path == "/api/refresh":
                    # Check app updates: re-ask GitHub for the card packages too, not
                    # only the tools /api/tools refreshed. The page polls build.prefetching.
                    app.refresh_releases()
                    self._json({"ok": True, "prefetching": bool(app._prefetching)})
                elif self.path == "/api/firmware":
                    value = str(body.get("firmware") or "")
                    if not value:
                        self._json({"ok": False, "errors": ["no firmware"]}, 400)
                        return
                    self._json(app.set_firmware(value))
                elif self.path == "/api/park":
                    self._json(app.park(
                        firmware=(str(body.get("firmware")).strip() or None)
                        if body.get("firmware") else None,
                        ids=[str(i) for i in body.get("ids") or []] or None,
                        dry_run=bool(body.get("dry_run"))))
                elif self.path == "/api/unpark":
                    self._json(app.unpark([str(i) for i in body.get("ids") or []] or None,
                                          bool(body.get("dry_run"))))
                elif self.path == "/api/remove":
                    rid = str(body.get("id") or "")
                    if not rid:
                        self._json({"ok": False, "errors": ["no id"]}, 400)
                        return
                    self._json(app.remove(rid))
                elif self.path == "/api/adopt":
                    ids = [str(i) for i in body.get("ids") or []]
                    if not ids:
                        self._json({"ok": False, "errors": ["no ids"]}, 400)
                        return
                    self._json(app.adopt(ids))
                elif self.path == "/api/forget":
                    ids = [str(i) for i in body.get("ids") or []]
                    if not ids:
                        self._json({"ok": False, "errors": ["no ids"]}, 400)
                        return
                    self._json(app.forget(ids))
                elif self.path == "/api/restore":
                    rid = str(body.get("id") or "")
                    if not rid:
                        self._json({"ok": False, "errors": ["no id"]}, 400)
                        return
                    self._json(app.restore(rid))
                elif self.path == "/api/trash-delete":
                    key = str(body.get("trash") or "").strip()
                    if not key:
                        self._json({"ok": False, "errors": ["no trash folder"]}, 400)
                        return
                    self._json(app.trash_delete(key))
                elif self.path == "/api/reveal":
                    rid = str(body.get("id") or "")
                    if not rid:
                        self._json({"ok": False, "errors": ["no id"]}, 400)
                        return
                    self._json(app.reveal_tool(rid))
                elif self.path == "/api/uncarry":
                    rid = str(body.get("id") or "")
                    if not rid:
                        self._json({"ok": False, "errors": ["no id"]}, 400)
                        return
                    self._json(app.uncarry(rid))
                elif self.path == "/api/open":
                    rid = str(body.get("id") or "")
                    if not rid:
                        self._json({"ok": False, "errors": ["no id"]}, 400)
                        return
                    self._json(app.open_tool(rid))
                elif self.path == "/api/import":
                    self._json(app.start_import())
                elif self.path == "/api/stage":
                    rid = str(body.get("id") or "")
                    if not rid:
                        self._json({"ok": False, "errors": ["no id"]}, 400)
                        return
                    self._json(app.stage(rid))
                else:
                    self._send(b"not found", "text/plain", 404)
            except Exception as exc:  # noqa: BLE001
                # The page has nowhere to put a traceback, so the terminal is the only
                # place it can land. Without this a 500 reads as "failed" and the
                # reason is gone the moment the response is written.
                traceback.print_exc()
                self._json({"ok": False, "errors": [str(exc)]}, 500)

    return Handler


def _quiet(fn, *args):
    """Run a cache-filling call and swallow its failure: none of them is fatal."""
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - one dead host must not cost the page a paint
        return None


def _warm_caches(app: "App") -> None:
    """Fill the stock and release caches before the first page load asks for them.

    A cold `serve` otherwise pays one slow HTTP call for the firmware map and one
    GitHub round trip per recipe while the browser waits on /api/state. Failing
    here is fine - the page falls back to "unknown" and retries on the TTL.
    """
    try:
        stock.fetch()
    except Exception:  # noqa: BLE001 - best effort
        pass
    # Only what the page actually resolves. Drafts never reach the API (they have
    # no install steps), so warming them was ~130 requests the first paint waited
    # behind. Everything else refreshes on demand from Check app updates.
    for recipe in app.registry:
        if not recipe.repo or not recipe.verified or not recipe.card_installable:
            continue
        try:
            app.github.latest_release(recipe.repo)
            app.github.repo_stats(recipe.repo)
        except Exception:  # noqa: BLE001
            continue


def serve(registry: Registry, card: Card, port: int = 8765,
          open_browser: bool = True, github=None) -> None:
    app = App(registry, card, github=github)
    # The card the server started on is one to remember too, so the page can offer it
    # after a restart onto a different volume.
    remember_card(card.root, card.ensure_card_id())
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    url = f"http://127.0.0.1:{port}/"
    print(f"  {url}  - {card.root}")
    print("  Ctrl-C to stop")
    threading.Thread(target=_warm_caches, args=(app,), daemon=True).start()
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()

"""Resolve the card against the registry: what is current, what is gated, what clashes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
import time

from .card import Card
from .registry import Recipe, Registry, series_of, version_key
from .source import (Release, SourceError, cached_watch, compare_versions,
                     watch_read, watch_token)

CURRENT = "current"
UPDATE = "update"
NEW = "new"
HELD = "held"
REVIEW = "review"
REMOVED = "removed"
UNKNOWN = "unknown"
ERROR = "error"
# On the card and in the registry, with no record of how it got there. Deliberately
# not actionable: install must not write over something that is already there.
FOUND = "found"


class State(str, Enum):
    CURRENT = CURRENT
    UPDATE = UPDATE
    NEW = NEW
    HELD = HELD
    REVIEW = REVIEW
    REMOVED = REMOVED
    UNKNOWN = UNKNOWN
    ERROR = ERROR
    FOUND = FOUND


@dataclass
class Row:
    recipe: Recipe
    state: State
    installed: str | None = None
    latest: str | None = None
    reason: str = ""
    detail: str = ""
    clash: bool = False
    stars: int = 0
    pushed: str | None = None
    released: str | None = None
    # Where the checksum of the installed archive came from: "upstream" (the
    # release publishes one), "none" (it does not, so the bytes were accepted
    # unverified), or None for anything installed before this was recorded.
    checksum: str | None = None
    # When the release this row names was read from the network. The page says how
    # old that reading is rather than painting a cached value as current.
    cached_at: float | None = None
    # When a watched shop page was last read from the network. Same reason: the row
    # names what the page said, so it also has to say how old that reading is.
    watch_read_at: float | None = None
    # The firmware gate refused this build. For a launcher that is critical (no
    # boot menu); for anything else it is a warning: the build will not start and
    # the menu falls back to stock, which is a nuisance, not a broken card.
    not_compatible: bool = False
    # A tombstone normally offers Reinstall. When the gate would refuse the current
    # release there is nothing to reinstate, so the row says why instead of offering
    # a button that answers "nothing to do".
    reinstallable: bool = True
    # The command that does what this row needs, for the CLI. The page has the
    # button, so it must not be pasted into the row's own sentence.
    hint: str = ""
    # Which build of this package the card can run: the asset pattern and, when
    # the recipe pins one, the release tag. Carried on the row because install
    # has to fetch the same build the resolver judged, including for a preview
    # (`--firmware`) where the card's own firmware is not the one being asked about.
    asset: str = ""
    release_tag: str | None = None
    # What that build is called by the recipe ("1.3 build"), when it says.
    variant: str | None = None
    # Where the pin leaves this row: a pinned line is compared against its own
    # tag, so a newer upstream release is invisible until the recipe moves the
    # pin. Naming the tag and the version upstream has reached is the honest
    # difference between "pinned" and "up to date".
    pin: str | None = None
    pin_behind: str | None = None

    @property
    def actionable(self) -> bool:
        # Deliberately excludes REMOVED: "install everything" must not resurrect
        # things the user took off. Reinstall names its id explicitly instead.
        return self.state in (State.UPDATE, State.NEW)


# Catalogue ids that mean the same package in this registry.
HOST_ALIASES = {"melodee-sample": "melodee", "mpselector": "mpselector",
                "sampleboot": "sampleboot", "sampqol-os": "sampqol",
                "mpc-sample-tracker": "mpctracker"}


def _names_newer(display: str, installed_version: str) -> bool:
    """Does the version a watched page displays beat what the card has?

    Used only when no baseline token was recorded (an adopted copy): the page's
    text may carry a version ("1.0-Beta-17") or a filename containing one, and
    version_key reads the digits out of either. A bare hash token names no version.
    """
    text = (display or "").strip()
    if not text or not re.search(r"\d", text) or len(text) > 120:
        return False
    if re.fullmatch(r"[0-9a-f]{8,}", text):
        return False
    try:
        return compare_versions(text, installed_version) > 0
    except Exception:               # noqa: BLE001 - an unorderable string is not a claim
        return False


def _manual_row(recipe: Recipe, installed: dict | None, installed_version: str | None,
                cached_only: bool = False) -> Row:
    """A project with no repo: installable by hand, trackable through a page."""
    add_hint = f"'mpcpm add {recipe.id} <archive>'"
    if not recipe.watch_url:
        if installed_version:
            return Row(recipe, State.CURRENT, installed_version, None,
                       "no page to watch")
        tail = f" - {recipe.known_version}" if recipe.known_version else ""
        return Row(recipe, State.REVIEW, installed_version, None,
                   f"manual download{tail}; install with {add_hint}")

    cached = cached_watch(recipe.watch_url) if cached_only else None
    if cached_only and cached is None:
        # Nothing read yet, and the page is not the place to find out: say so and
        # let the background refresh fill it in.
        label = "watched page not read yet" if installed_version else \
                f"manual download - page not read yet; install with {add_hint}"
        return Row(recipe, State.UNKNOWN if not installed_version else State.CURRENT,
                   installed_version, None, label)

    try:
        token, display = cached if cached else watch_token(recipe.watch_url,
                                                           recipe.watch_pattern)
    except SourceError as exc:
        return Row(recipe, State.ERROR, installed_version, None, str(exc))

    seen = (installed or {}).get("watch")
    read_at = watch_read(recipe.watch_url)
    if not installed_version:
        row = Row(recipe, State.REVIEW, None, None,
                  f"manual download; install with {add_hint}")
        row.detail = token
        row.watch_read_at = read_at
        return row
    if not seen and _names_newer(display, installed_version):
        # Adopted before a baseline token was recorded: compare what the page
        # names with the label the menu showed, so an adopted older copy (MPC
        # Simple 1.0b5 while the feed names 1.0-Beta-17) still reports the update.
        row = Row(recipe, State.UPDATE, installed_version, None,
                  "watched page names a newer build - grab it")
        row.detail = token
        row.watch_read_at = read_at
        return row
    if seen and token != seen:
        row = Row(recipe, State.UPDATE, installed_version, None,
                  "watched page changed - grab the new build")
        row.detail = token
        row.watch_read_at = read_at
        return row
    row = Row(recipe, State.CURRENT, installed_version, None, "")
    row.detail = token
    row.watch_read_at = read_at
    return row


def evaluate(recipe: Recipe, card: Card, github, firmware: str | None = None,
             cached_only: bool = False) -> Row:
    """What this recipe looks like on the card - or on the firmware you name.

    `firmware` is the read-only preview: the card keeps its recorded version, and
    the gate is asked about the one you are considering. Nothing is written, which
    is the whole point - a downgrade should be a look before it is a flash.

    `cached_only` is for a caller that must not wait on a network: every value comes
    from what is already on disk, and a package with nothing cached resolves as
    unknown rather than stalling the page behind a timeout.
    """
    preview = firmware is not None
    row = _evaluate(recipe, card, github, firmware or card.firmware, preview=preview,
                    cached_only=cached_only)
    entry = card.installed.get(recipe.id) or {}
    row.checksum = entry.get("checksum_source")
    return row


def release_for(row: Row, github) -> Release:
    """The release the row was judged against.

    A recipe with `variants:` can pin a tag per firmware line, and install has to
    fetch that same build; without a pin this is the newest release, as before.
    """
    tag = getattr(row, "release_tag", None)
    if tag:
        getter = getattr(github, "release_at", None)
        if not callable(getter):
            raise SourceError(f"{row.recipe.repo}: this client cannot read the "
                              f"pinned release {tag}")
        return getter(row.recipe.repo, tag)
    return github.latest_release(row.recipe.repo)


def cached_release_for(row: Row, github) -> Release | None:
    """`release_for` without a request: whatever is already on disk, or None."""
    tag = getattr(row, "release_tag", None)
    if tag:
        getter = getattr(github, "cached_release_at", None)
        return getter(row.recipe.repo, tag) if callable(getter) else None
    cached = getattr(github, "cached_release", None)
    return cached(row.recipe.repo) if callable(cached) else \
        github.latest_release(row.recipe.repo)


def newest_offer(recipe: Recipe, row: Row, github, cached_only: bool) -> Release | None:
    """The newest release that publishes a build for this row's line.

    A pinned line is compared against its own tag, and the newest release is
    often somebody else's build: HS Boot's preview.7 carries only a checksum
    file while preview.6 ships the zips, and the hdslave repos publish SP-16 and
    desktop zips beside the MPC Sample one. Only a release whose assets match
    this line's pattern is upstream passing the pin by.

    The release list is the honest answer when the client can give it. A client
    that only knows `latest_release` (the test doubles) is asked for its newest
    release and the same pattern test is applied to it.
    """
    pattern = row.asset or recipe.asset
    finder = getattr(github, "cached_newest_matching" if cached_only
                     else "newest_matching_release", None)
    if callable(finder):
        return finder(recipe.repo, pattern)
    if cached_only:
        cached = getattr(github, "cached_release", None)
        newest = cached(recipe.repo) if callable(cached) else None
    else:
        newest = github.latest_release(recipe.repo)
    if newest is None:
        return None
    try:
        offers = any(re.search(pattern, a.name) for a in newest.assets)
    except re.error:
        offers = True
    return newest if offers else None


def _evaluate(recipe: Recipe, card: Card, github, firmware: str | None,
              preview: bool = False, cached_only: bool = False) -> Row:
    installed = card.installed.get(recipe.id)
    installed_version = installed["version"] if installed else None

    # Reference entries identify compatibility; they are never installed by this
    # tool (JJOS-era machines take an OS image, not an SD-card autorun folder).
    if recipe.is_reference:
        return Row(recipe, State.REVIEW, installed_version, None,
                   recipe.notes or "reference only")

    # A watched manual project is trackable even before its install steps exist:
    # you still want to know a new build landed.
    if not recipe.repo and recipe.watch_url:
        return _manual_row(recipe, installed, installed_version, cached_only)

    # A draft has no install steps and can never be installed, so it is not worth
    # a GitHub request - with a large registry that is the difference between a
    # handful of API calls and hitting the hourly limit.
    if not recipe.verified:
        launcher = card.detect_launcher()
        known = (recipe.compat or {}).get(launcher or "") or {}
        if str(known.get("status", "")).lower().startswith("work"):
            tested = known.get("checked_by") or "reported"
            return Row(recipe, State.REVIEW, installed_version, None,
                       f"draft - no install steps yet, but {launcher} lists it as "
                       f"working ({tested})")
        if recipe.layout == "plugin-installer":
            # Not "yet": this one installs itself, as root, and copying its files
            # would leave a plug-in the app never registered.
            return Row(recipe, State.REVIEW, installed_version, None,
                       "draft - ships its own installer script, which mpcpm will not "
                       "run in its place")
        return Row(recipe, State.REVIEW, installed_version, None,
                   "draft - no install steps yet, layout needs verifying")

    # Nothing that runs on a desktop or in a browser belongs on a card.
    if not recipe.card_installable:
        return Row(recipe, State.REVIEW, installed_version, None,
                   f"runs on {', '.join(recipe.runs_on)} - not an SD-card install")

    # No repo: a hand-downloaded copy plus an optional watched page.
    if not recipe.repo:
        return _manual_row(recipe, installed, installed_version, cached_only)

    # Which build this card can run. A `variants:` recipe names one per firmware
    # line, and MPC 600 S pins a whole release per line, so the gate has to be
    # answered by that build rather than by the newest release - otherwise a 1.3
    # card is told the newest release is a 1.4 build and that is the end of it.
    variant = recipe.variant_for(firmware)
    row = Row(
        recipe, State.UNKNOWN, installed_version, None,
        asset=recipe.asset_for(firmware),
        release_tag=variant.release if variant else None,
        variant=variant.label if variant else None,
    )

    if cached_only:
        try:
            release = cached_release_for(row, github)
        except SourceError as exc:
            row.state = State.ERROR
            row.reason = str(exc)
            return row
    else:
        try:
            release = release_for(row, github)
        except SourceError as exc:
            row.state = State.ERROR
            row.reason = str(exc)
            return row
    if release is None:
        # Only a cache read can answer None: nothing has been fetched yet.
        row.reason = "release not read yet; it fills in on the next refresh"
        return row
    latest = release.version

    row.latest = latest
    row.released = release.published
    row.cached_at = release.cached_at
    if row.release_tag:
        row.pin = row.release_tag
        # The newest release is the one the other line follows; when a pinned
        # line trails it, say so. Read from cache when asked to stay offline.
        try:
            newest = newest_offer(recipe, row, github, cached_only)
        except SourceError:
            newest = None
        if newest is not None:
            try:
                if compare_versions(newest.version, latest) > 0:
                    row.pin_behind = newest.version
            except Exception:   # noqa: BLE001 - an unorderable tag is not a claim
                pass
    if cached_only:
        stats_of = getattr(github, "cached_stats", None) or getattr(
            github, "repo_stats", lambda r: {})
        stats = stats_of(recipe.repo)
    else:
        stats = getattr(github, "repo_stats", lambda r: {})(recipe.repo)
    row.stars = int(stats.get("stars") or 0)
    row.pushed = stats.get("pushed")

    # 1. Card identity. Without a firmware we cannot judge anything safely.
    if firmware is None:
        row.state = State.HELD
        row.reason = "card firmware unknown - run 'mpcpm card init --firmware X'"
        return row

    # 2. Firmware gate - the whole point. Gated on the release that would be
    # installed, because support can arrive mid-series (Melodee 0.8.0+ for 1.4.0.8).
    ok, why = recipe.check_firmware(firmware, latest, on_card=not preview)
    if not ok:
        row.state = State.HELD
        # A refused build that is nevertheless sitting on the card is the one case
        # where the gate alone is misleading: name the release that is refused and say
        # that the copy on the card is not it. "built for 1.4.0.8; 1.6D is on the card
        # anyway" read as "your 1.6D does not work here", which is the opposite.
        if installed_version:
            allowed = ", ".join(str(req) for req in recipe.firmware_claims) or "another firmware"
            row.reason = f"{latest} needs {allowed}; your {installed_version} stays"
        else:
            row.reason = why
        row.not_compatible = True
        return row

    # 3. Host gate: a plug-in runs inside something, and that something has to be
    # on the card. This is the "compatible with the MPC software" question.
    if recipe.hosts:
        present = card.hosts_present()
        wanted = {HOST_ALIASES.get(h, h) for h in recipe.hosts}
        if not (wanted & present):
            row.state = State.HELD
            row.reason = f"runs inside {', '.join(recipe.hosts)} - not on this card"
            return row

    # 4. Version comparison, with the tombstone first: something you took off is
    # reported as removed, not as never-installed.
    tomb = card.removed.get(recipe.id)
    if installed_version is None and tomb:
        when = time.strftime("%Y-%m-%d", time.localtime(tomb.get("removed_at") or 0))
        row.state = State.REMOVED
        was = tomb.get("version") or "unknown"
        # Emptying the trash clears the pointer and drops the copy, so a tombstone
        # with no `trash` has nothing to restore from. Say what happened instead of
        # promising a restore that answers "nothing there" (#70).
        tail = (" - install again to restore" if tomb.get("trash")
                else " - the copy in the trash is gone")
        row.reason = f"removed {when} (was {was}){tail}"
        return row

    # Something installed under a launcher that has since gone is still on the
    # card, but nothing will boot it.
    installed_launcher = (installed or {}).get("launcher")
    if installed_version and installed_launcher and installed_launcher != card.detect_launcher():
        row.state = State.HELD
        row.reason = (f"installed under {installed_launcher}, which is no longer on the "
                      f"card - reinstall it to make this bootable again")
        return row

    if installed_version is None:
        row.state = State.NEW
        build = f"{row.variant} - " if row.variant else ""
        row.reason = f"{build}not installed"
        return row

    # Adopted packages were read off the card, so there may be no version to
    # compare. Reporting the latest as an update forever would be a lie the user
    # cannot clear without reinstalling, so say what is true instead.
    origin = (installed or {}).get("found") or {}
    where = f" from {origin['path']}" if origin else ""
    if installed_version == "unknown":
        row.state = State.CURRENT
        row.reason = f"on the card{where}, version not stated; nothing to compare"
        return row
    if compare_versions(latest, installed_version) > 0:
        row.state = State.UPDATE
        row.reason = (f"adopted{where}, newer release available" if origin
                      else "newer release available")
        return row
    if compare_versions(latest, installed_version) == 0:
        row.state = State.CURRENT
        row.reason = (f"adopted{where}; matches the latest release" if origin
                      else "up to date")
        return row
    row.state = State.HELD
    row.reason = f"installed {installed_version} is newer than published {latest}"
    return row


def pin_summary(recipe: Recipe, behind: str | None = None) -> str | None:
    """Which firmware lines this recipe pins, and whether the pin trails upstream.

    "1.4.x follows latest, 1.3.x pinned to v1.6D" is the recipe's whole pin
    shape, stated once, so a pinned line does not read as merely "up to date".
    `behind` names the newest release upstream when it is newer than the pin.
    """
    if not recipe.pinned_tags:
        return None
    # Every line on the same tag reads as one sentence: HS Boot pins both its lines
    # to the same preview, and "1.3.x pinned to X, 1.4.x pinned to X" is just noise.
    if (all(v.release for v in recipe.variants)
            and len({v.release for v in recipe.variants}) == 1):
        # Every line on one tag: the row's version column already names it, so say
        # nothing unless a usable upstream build is passing the pin by.
        if not behind:
            return None
        return f"pinned to {recipe.variants[0].release} (upstream is at {behind})"
    parts: list[str] = []
    seen: set[str] = set()
    for variant in recipe.variants:
        lines = sorted({series_of(req.version) for req in variant.firmware},
                       key=version_key, reverse=True)
        for line in lines:
            if line in seen:
                continue
            seen.add(line)
            if variant.release:
                text = f"{line} pinned to {variant.release}"
                if behind:
                    text += f" (upstream is at {behind})"
            else:
                text = f"{line} follows latest"
            parts.append(text)
    return ", ".join(parts) or None


def evaluate_all(registry: Registry, card: Card, github,
                 firmware: str | None = None, cached_only: bool = False) -> list[Row]:
    return [evaluate(r, card, github, firmware, cached_only=cached_only)
            for r in registry]


def annotate_reinstalls(rows: list[Row], card: Card) -> list[Row]:
    """Stop a tombstone offering a Reinstall that would be refused.

    A removed row used to say "install again to restore" whatever the card looked
    like, and the button next to it answered with a clash: the menu already owns the
    boot slot, GRIDZILLA wants the card root, Melodee wants an adapter folder. The
    obstacle is a path claim, so it is asked for here rather than in the resolver,
    which only sees one recipe at a time.
    """
    names = {r.recipe.id: r.recipe.name for r in rows}
    for row in rows:
        if row.state != State.REMOVED:
            continue
        line = clash_line_for(rows, card, row.recipe.id)
        if not line:
            continue
        row.reinstallable = False
        row.reason += "; a reinstall would be refused: " + line
    return rows


def clash_line_for(rows: list[Row], card: Card, rid: str) -> str:
    """A blocking clash line for one package, naming the installed package to remove.

    The way out belongs on the line: `mpselector and gridzilla both claim the boot
    slot` sends a reader looking for a path when the answer is one Remove away.
    Empty string when nothing blocks it.
    """
    pairs = [p for p in conflict_pairs(rows, card, {rid}) if rid in (p[0], p[1])]
    if not pairs:
        return ""
    owner, other, path = pairs[0]
    line = _clash_line(owner, other, path).replace(" - only one can own it", "")
    blocker = other if owner == rid else owner
    if blocker in card.installed:
        names = {r.recipe.id: r.recipe.name for r in rows}
        line += f" - remove {names.get(blocker, blocker)} first"
    return line


def conflict_pairs(rows: list[Row], card: Card, selected: set[str] | None = None,
                   launcher: str | None = None) -> list[tuple[str, str, str]]:
    """Every path two packages both claim, as (owner, other, path).

    Structured, because a caller that reports a clash needs to know whether *its*
    row is one of the two: the same clash was being printed on every actionable row,
    including ones that had nothing to do with it.
    """
    pairs: list[tuple[str, str, str]] = []
    owners: dict[str, str] = {}
    if launcher is None:
        launcher = card.detect_launcher()

    for row in rows:
        wanted = row.recipe.id in selected if selected is not None else False
        if not (row.installed or wanted):
            continue
        # An installed package's claims are whatever they were when it was written;
        # recomputing them from the launcher present *now* invents conflicts.
        recorded = (card.installed.get(row.recipe.id) or {}).get("claims")
        claims = set(recorded) if recorded else row.recipe.claims_for(launcher, card.firmware)
        for path in sorted(claims):
            if path in owners:
                pairs.append((owners[path], row.recipe.id, path))
            else:
                owners[path] = row.recipe.id
    return pairs


def _clash_line(owner: str, other: str, path: str) -> str:
    label = ("the boot slot (autorun.sh / autorun/)" if path == "@boot"
             else f"'{path}'")
    return f"{owner} and {other} both claim {label} - only one can own it"


def conflicts(rows: list[Row], card: Card, selected: set[str] | None = None,
              launcher: str | None = None) -> list[str]:
    """Path claims across everything that would be on the card at once.

    With `selected=None` this audits the card as it stands. With a selection it
    audits the card as it would stand after installing those packages - which is
    the check that stops a launcher and a root-level system being written together.

    `launcher` overrides what the card currently reports: a batch that installs a
    menu changes the layout of everything after it, and a dry run never actually
    writes the menu, so the caller has to be able to say what the card will be.
    """
    return [_clash_line(a, b, path)
            for a, b, path in conflict_pairs(rows, card, selected, launcher)]

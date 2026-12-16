"""Recognise what is already on a card, including what mpcpm never installed.

A card can arrive carrying a launcher and a dozen systems this tool has never
seen. Until it can read them, the card looks empty, every package is offered for
install on top of itself, and there is nowhere to attach evidence for something
mpcpm did not put there.

Everything here is read from files the launcher itself writes, never inferred
from the registry:

- ``autorun/sampleboot/detected-firmware.txt``, the stock firmware the device reported
  (SampleBoot 1.0.7 and newer), or the boot log's ``stock binary sha256 ..., firmware
  <version>`` line on older releases.
- ``<menu folder>/sampleboot.txt``, the one line the menu shows for an entry,
  ``<name> <version>``.
- the folder name, which by SampleBoot's convention often ends in the version
  (``Melodee-0.5.1``, ``SampQOL-0.3.0``).

Matching is by name and never fuzzy across the catalogue: a recipe declares the
names its menu entry may carry (``names:``, defaulting to ``name:``), and a label
that matches none of them is reported as unrecognised rather than attached to the
nearest id. Half a match would make ``remove`` act on the wrong package.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .card import MENU_DIRS, STATE_DIR, Card, CardError
from .registry import Recipe, Registry, RegistryError
from .source import compare_versions

# What a scan found, and what mpcpm can do about it.
# The file a 1.4 card boots from, which a launcher installs at the card root.
ROOT_ENTRY = "autorun.sh"

MANAGED = "managed"          # on the card with a record: the resolver's job
FOUND = "found"              # on the card, in the registry, no record
DRAFT = "draft"              # on the card, catalogue only: no install steps
UNRECOGNISED = "unrecognised"  # on the card, in no recipe at all

_VERSIONISH = re.compile(r"^[vV]?\d[\w.]*$")


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+", text)


def _alias_pattern(alias: str) -> re.Pattern:
    """A name, tolerant of the separators people and menus put in it.

    ``MPC 600 S`` has to match ``MPC-600-S-1.6D`` and ``MPC600S`` without also
    matching ``MPC 600 Super``: the rest of the label is captured so the caller
    can insist it looks like a version or is empty.
    """
    body = r"[\s\-_]*".join(re.escape(word) for word in _words(alias))
    return re.compile(rf"^{body}[\s\-_]*(?P<rest>.*)$", re.I)


def _index(registry: Registry) -> list[tuple[int, re.Pattern, Recipe]]:
    """Every menu name in the registry, longest first so the best match wins.

    Built once per registry: a page load scans twice (the rows and the catalogue)
    and compiling a pattern per menu name per scan was a visible share of it.
    """
    cached = getattr(registry, "_menu_index", None)
    if cached is not None:
        return cached
    out: list[tuple[int, re.Pattern, Recipe]] = []
    for recipe in registry:
        for alias in recipe.menu_names:
            out.append((len("".join(_words(alias))), _alias_pattern(alias), recipe))
    out.sort(key=lambda item: item[0], reverse=True)
    registry._menu_index = out
    return out


def _match(label: str, index) -> tuple[Recipe | None, str | None]:
    """The recipe a menu label names, and the version the label carries."""
    for _size, pattern, recipe in index:
        hit = pattern.match(label)
        if not hit:
            continue
        rest = hit.group("rest").strip(" -_")
        # A name is only a prefix: "MPC Simple" must not swallow "MPC Simplest
        # Tool". Whatever follows has to be a version, or there has to be nothing.
        if rest and not _VERSIONISH.match(rest):
            continue
        return recipe, (rest or None)
    return None, None


@dataclass
class Found:
    """One thing on the card, and what the registry says about it."""

    path: str                      # relative to the card root
    label: str                     # what the menu shows
    status: str
    version: str | None = None
    evidence: str = ""
    recipe: Recipe | None = None
    reason: str = ""
    adoptable: bool = False

    @property
    def id(self) -> str | None:
        return self.recipe.id if self.recipe else None

    @property
    def name(self) -> str:
        return self.recipe.name if self.recipe else self.label

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "label": self.label,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "status": self.status,
            "evidence": self.evidence,
            "reason": self.reason,
            "adoptable": self.adoptable,
        }


def _firmware_list(recipe: Recipe) -> str:
    """The stock firmwares a recipe claims, for a line that has to name them."""
    return ", ".join(str(req) for req in recipe.firmware_claims) or "no stock firmware"


def _label(folder: Path, label_file: str | None) -> tuple[str, str]:
    """The line the menu shows for this folder, and where it was read."""
    if label_file:
        path = folder / label_file
        if path.is_file():
            for line in path.read_text(errors="replace").splitlines():
                line = line.strip()
                if line:
                    return line, path.name
    return folder.name, "folder name"


def _menu_folders(card: Card) -> list[Path]:
    base = card.menu_dir()
    if base is None:
        return []
    out = []
    for folder in sorted(base.iterdir()):
        if not folder.is_dir():
            continue
        # SampleBoot hides a folder from the menu with a leading `_`, and its own
        # `_template` is scaffolding rather than a system.
        if folder.name.startswith(("_", ".")):
            continue
        out.append(folder)
    return out


def scan(card: Card, registry: Registry) -> list[Found]:
    """Everything on the card that a launcher put there, recognised or not."""
    index = _index(registry)
    installed = card.installed
    out: list[Found] = []

    # The launcher itself. Its files span the card root and the menu folder, so it
    # is reported but not adoptable: one path cannot honestly claim it.
    launcher = card.detect_launcher()
    if launcher and launcher in registry:
        recipe = registry.get(launcher)
        path = card.launcher_path() or ""
        if recipe.id in installed:
            out.append(Found(path=path, label=recipe.name, status=MANAGED,
                             version=installed[recipe.id].get("version"),
                             evidence="record", recipe=recipe))
        else:
            # A launcher can be recorded too: its own folder and its boot entry are
            # its files, and the menu directory is not. Reinstalling a working menu
            # just to get a record was a worse trade than reading it.
            out.append(Found(
                path=path, label=recipe.name, status=FOUND, evidence="launcher marker",
                recipe=recipe, adoptable=recipe.verified and recipe.card_installable,
                reason=(f"records the menu's own files; the systems under its menu are "
                        f"left alone"),
            ))

    label_file = card.menu_label_file()
    for folder in _menu_folders(card):
        label, evidence = _label(folder, label_file)
        recipe, version = _match(label, index)
        if recipe is None:
            recipe, version = _match(folder.name, index)
            evidence = "folder name"
        elif version is None:
            # A label with no version is common ("MPCTRACKER"), and the folder
            # name often has one. Only take it from the same recipe.
            other, other_version = _match(folder.name, index)
            if other is recipe and other_version:
                version, evidence = other_version, "folder name"

        rel = f"{card.menu_dir().relative_to(card.root)}/{folder.name}"
        if recipe is None:
            out.append(Found(path=rel, label=folder.name, status=UNRECOGNISED,
                             evidence="folder name",
                             reason="no recipe in the registry matches this name"))
            continue
        if recipe.id in installed:
            out.append(Found(path=rel, label=label, status=MANAGED, version=version,
                             evidence=evidence, recipe=recipe))
            continue
        if not recipe.verified:
            out.append(Found(
                path=rel, label=label, status=DRAFT, version=version,
                evidence=evidence, recipe=recipe,
                reason="catalogue only, no install steps yet",
            ))
            continue
        if not recipe.card_installable:
            out.append(Found(
                path=rel, label=label, status=DRAFT, version=version,
                evidence=evidence, recipe=recipe,
                reason=f"runs on {', '.join(recipe.runs_on)}, not from a card",
            ))
            continue
        out.append(Found(
            path=rel, label=label, status=FOUND, version=version, evidence=evidence,
            recipe=recipe, adoptable=True,
            reason=f"'mpcpm adopt {recipe.id}' records what is already there",
        ))
    return out


def data_left_alone(entry: Found, card: Card) -> list[dict]:
    """What adopt deliberately does not take, and why.

    Two kinds. A package that writes its own folder at the card root (MPCTRACKER's
    `tracker/`) keeps user material in it, so the record names the menu folder only.
    A launcher's menu directory is made of other packages, so it is never claimed
    either.
    """
    if entry.recipe is None:
        return []
    base = card.root / entry.path
    out: list[dict] = []
    menu_rel = MENU_DIRS.get(card.detect_launcher() or "")
    if entry.recipe.kind == "launcher" and menu_rel and (card.root / menu_rel).is_dir():
        out.append({"path": menu_rel,
                    "why": "it holds the systems the menu runs, so removing the menu "
                           "will not take them"})
    for rel in entry.recipe.install_destinations:
        path = card.root / rel
        if not path.exists():
            continue
        if path == base or path in base.parents or base in path.parents:
            continue
        out.append({"path": rel,
                    "why": "it is where the package keeps your work, so a remove will "
                           "not touch it"})
    return out


def _adopted_claims(entry: Found, card: Card, launcher: str | None) -> list[str]:
    """What an adopted package owns, read from where it actually is.

    `claims_for` answers "what would this recipe write", and for a package with no
    `hosted:` entry under this launcher that is the card root: MPC 600 S says it
    claims `autorun` and the boot slot, while on a real card it sits in
    `autorun/mods/MPC-600-S-1.6D` and owns neither. Recording the recipe's answer
    made two packages look like they were fighting over a slot neither was in.
    """
    if entry.recipe is None:
        return [entry.path]
    if entry.recipe.kind == "launcher":
        return sorted({entry.path, "@boot"})
    menu_rel = MENU_DIRS.get(launcher or "")
    if menu_rel and entry.path.startswith(menu_rel + "/"):
        return [entry.path]
    return sorted(entry.recipe.claims_for(launcher, card.firmware))


def adopt(entry: Found, card: Card) -> dict:
    """Write a record for something already on the card.

    The record carries the files inside the menu folder, the version the menu
    showed, and a `found:` block naming where it was read. There is no archive, so
    there is no hash and no checksum claim to make: `checksum_source` stays None,
    which the page and `check` already render as "checksum unrecorded".
    """
    if not entry.adoptable or entry.recipe is None:
        raise CardError(f"{entry.label} is not something adopt can record "
                        f"({entry.reason or entry.status})")
    base = card.root / entry.path
    if not base.is_dir():
        raise CardError(f"nothing at {entry.path} on this card")

    files = [str(path.relative_to(card.root))
             for path in sorted(base.rglob("*")) if path.is_file()]
    if entry.recipe.kind == "launcher":
        # The entry files sit beside the menu folder (`autorun/autorun.sh`), and on a
        # 1.4 card the boot entry is at the card root. The menu directory is made of
        # other packages' folders, so it is never part of the launcher's record.
        for path in sorted(base.parent.iterdir()):
            if path.is_file():
                files.append(str(path.relative_to(card.root)))
        root_entry = card.root / ROOT_ENTRY
        if root_entry.is_file() and any(
                step.dst.strip("/") == ROOT_ENTRY for step in entry.recipe.install
                + [s for v in entry.recipe.variants for s in v.steps]):
            files.append(ROOT_ENTRY)
    launcher = card.detect_launcher()
    state = card.state()
    state.setdefault("installed", {})[entry.recipe.id] = {
        "version": entry.version or "unknown",
        # Adopted, not installed: mpcpm never saw the archive that put this here.
        "sha256": "",
        "checksum_source": None,
        "files": files,
        "claims": _adopted_claims(entry, card, launcher),
        "launcher": launcher,
        "installed_at": time.time(),
        "source_url": None,
        "found": {"path": entry.path, "label": entry.label, "evidence": entry.evidence},
    }
    state.get("removed", {}).pop(entry.recipe.id, None)
    state.get("parked", {}).pop(entry.recipe.id, None)
    card.save_state(state)
    return state["installed"][entry.recipe.id]


def mark(rows: list, found: list[Found]) -> list:
    """Turn the resolver's rows for unrecorded packages into `found` rows.

    The resolver only knows the state file, so without this a package sitting on
    the card is reported as new and offered for install on top of itself. A row
    marked FOUND is deliberately not actionable: `sync` must not touch it.
    """
    from . import resolve

    by_id = {row.recipe.id: row for row in rows}
    for entry in found:
        if entry.status not in (FOUND, DRAFT) or entry.recipe is None:
            continue
        row = by_id.get(entry.recipe.id)
        if row is None:
            continue
        if row.state == resolve.State.REMOVED:
            # A removal record and a folder that is still there is a card
            # contradicting itself. The record wins, because that is what was
            # asked for, but the leftover has to be said out loud.
            row.reason += f"; the folder is still at {entry.path}"
            continue
        row.state = resolve.State.FOUND
        row.installed = entry.version
        # The gate answers "would mpcpm install this here", and the package is
        # already here. Leaving the warning on turned a working system into
        # "not compatible" with its own presence, which reads as a contradiction.
        claim = ""
        if row.not_compatible:
            claim = (f"; the recipe claims {_firmware_list(entry.recipe)}, "
                     f"so this build is outside it")
            row.not_compatible = False
        seen = entry.version or "version unknown"
        newer = ""
        if entry.version and row.latest and compare_versions(row.latest, entry.version) > 0:
            newer = f", latest {row.latest}"
        if entry.adoptable:
            row.reason = f"on the card ({seen}{newer}){claim}"
            row.hint = f"mpcpm adopt {entry.recipe.id}"
        else:
            row.reason = f"on the card ({seen}); {entry.reason}{claim}"
    return rows
# ------------------------------------------------------------------ snapshot
# A scan is a walk of the card: a marker check per launcher, one directory listing
# per menu, one label file per entry, and the state file. On a warm card that is a
# millisecond. Over USB, or with the volume asleep, every one of those is a wake-up
# and the page waits for all of them before it paints anything.
#
# The answer only changes when the card does, so the last one is kept beside the
# state file in `.mpcpm/` and drawn while a fresh scan runs behind the page. It lives
# on the card rather than in this machine's cache for the reason the state file does:
# it describes this card, it travels with it, and a second machine reading the card
# starts from what the first one saw. It costs one file read, and every request
# already reads the state file in the same directory.
SNAPSHOT_FILE = "scan.json"

# Parsed once per file change: the page asks for the snapshot on every request.
# Keyed by the file, because one process can be reading a card either side of a
# card being swapped.
_snapshot_cache: dict[str, tuple] = {}


def snapshot_path(card: Card) -> Path:
    return card.root / STATE_DIR / SNAPSHOT_FILE


def _record(card: Card) -> dict | None:
    """The stored reading of this card, parsed once per file change."""
    path = snapshot_path(card)
    try:
        info = path.stat()
    except OSError:
        return None
    stamp = (info.st_mtime_ns, info.st_size)
    hit = _snapshot_cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    _snapshot_cache[str(path)] = (stamp, data)
    return data


def _entry_dict(entry: Found) -> dict:
    return {"path": entry.path, "label": entry.label, "status": entry.status,
            "version": entry.version, "evidence": entry.evidence,
            "recipe": entry.id, "reason": entry.reason,
            "adoptable": bool(entry.adoptable)}


def _entry_from(data: dict, registry: Registry) -> Found:
    """A stored entry, with its recipe looked up again.

    A recipe that has left the registry does not delete the folder it described:
    the entry stays on the card and is reported as unrecognised, because that is
    what it now is.
    """
    rid = data.get("recipe")
    recipe = None
    if rid:
        try:
            recipe = registry.get(rid)
        except RegistryError:
            return Found(path=data.get("path") or "", label=data.get("label") or "",
                         status=UNRECOGNISED, version=data.get("version"),
                         evidence=data.get("evidence") or "",
                         reason=f"'{rid}' is no longer in the registry")
    return Found(path=data.get("path") or "", label=data.get("label") or "",
                 status=data.get("status") or UNRECOGNISED,
                 version=data.get("version"), evidence=data.get("evidence") or "",
                 recipe=recipe, reason=data.get("reason") or "",
                 adoptable=bool(data.get("adoptable")))


def snapshot(card: Card, registry: Registry) -> tuple[list[Found] | None, float | None]:
    """The last reading of this card and when it was taken. None means never read."""
    record = _record(card)
    if not record:
        return None, None
    entries = record.get("entries")
    if not isinstance(entries, list):
        return None, None
    at = record.get("at")
    return ([_entry_from(e, registry) for e in entries if isinstance(e, dict)],
            float(at) if isinstance(at, (int, float)) else None)


def save_snapshot(card: Card, found: list[Found]) -> float:
    """Keep this reading on the card. Returns when it was taken."""
    at = time.time()
    path = snapshot_path(card)
    data = {"at": at, "generator": f"mpcpm {__version__}", "entries": [_entry_dict(e) for e in found]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        tmp.replace(path)
    except OSError:
        # A card that will not take the file costs the next start a scan, which is
        # what happened before there was a snapshot at all.
        pass
    return at


def drop_snapshot(card: Card, ids: set[str]) -> bool:
    """Take these ids out of the stored reading, keeping when it was taken.

    A write knows what it touched, so the page does not have to wait for a walk to
    stop showing the old entry. The timestamp is left alone: this is the same
    reading with one fact removed, and saying it was taken just now would be a lie.
    """
    record = _record(card)
    if not record or not isinstance(record.get("entries"), list):
        return False
    kept = [e for e in record["entries"]
            if not (isinstance(e, dict) and e.get("recipe") in ids)]
    if len(kept) == len(record["entries"]):
        return False
    record = {**record, "entries": kept}
    path = snapshot_path(card)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, indent=1, sort_keys=True))
        tmp.replace(path)
    except OSError:
        return False
    return True

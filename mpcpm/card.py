"""The card: what is on it, what it claims to be, and its state file."""

from __future__ import annotations

import copy
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__

STATE_DIR = ".mpcpm"
STATE_FILE = "state.json"

# Markers used to identify a launcher from the card alone. Each launcher lists
# alternative marker sets: a launcher (HS Boot) lays its files out differently on
# 1.3 and 1.4, so either set being present identifies it.
LAUNCHER_MARKERS = {
    "sampleboot": [("autorun/sampleboot/sampleboot.sh",)],
    "mpselector": [("autorun/mpc-select",)],
    "hs-boot": [("boot/hsboot", "autorun.json"),
                ("autorun/boot/hsboot", "autorun/autorun.json")],
}
# The line a menu shows for one of its entries: a name, then usually a version.
MENU_LABEL_FILES = {"sampleboot": "sampleboot.txt", "mpselector": "name"}
# Where each launcher keeps the systems it runs.
MENU_DIRS = {"sampleboot": "autorun/mods", "mpselector": "firmware"}
# A launcher's own record of the stock firmware the device reported. The card
# carries no firmware image (that lives in the machine), but SampleBoot writes
# what it saw at boot, which is the closest thing to a detector that exists.
# 1.0.7 and newer write `detected-firmware.txt`; older releases only log the
# reading in `last-boot.log`, with earlier boots in `boot-history.log`.
# `firmware.txt` is deliberately absent: it is SampleBoot's list of known
# firmwares, not the one this MPC is running.
FIRMWARE_STAMPS = ("autorun/sampleboot/detected-firmware.txt",)
FIRMWARE_LOGS = ("autorun/sampleboot/last-boot.log",
                 "autorun/sampleboot/boot-history.log")
_FIRMWARE_LOG_LINE = re.compile(r"stock binary sha256 [^,\s]+, firmware (\S+)")
# A version, as a menu label or a stamp can carry it: 1.3.0.12, 1.6D, 1.0b5.
_VERSIONISH = re.compile(r"^[vV]?\d[\w.]*$")

# Directories that are user data on any card: never pruned, never counted as ours.
USER_DATA_DIRS = {"projects", "Samples", "samples", "Expansions", "LOST.DIR", ".Spotlight-V100"}


class CardError(Exception):
    pass


# Bumped by every write. Two Card objects over the same file (the API builds one
# per request, a caller holds another) cannot see each other's cache, and file
# timestamps are coarse enough that two writes can share one tick, so the stamp is
# this counter as well as the file's own.
_STATE_WRITES = [0]


@dataclass
class Installed:
    version: str
    sha256: str
    files: list[str] = field(default_factory=list)
    installed_at: float = 0.0
    source_url: str | None = None

    def as_dict(self) -> dict:
        return {
            "version": self.version,
            "sha256": self.sha256,
            "files": self.files,
            "installed_at": self.installed_at,
            "source_url": self.source_url,
        }


class Card:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise CardError(f"card not mounted at {self.root}")
        # One page load asks for the state hundreds of times, once per recipe per
        # field. Parsing the file each time was a third of a warm page load, so the
        # parse is kept and the file's mtime decides when it is stale.
        self._state_cache: dict | None = None
        self._state_stamp: int | None = None

    # ---- state -------------------------------------------------------
    @property
    def state_path(self) -> Path:
        return self.root / STATE_DIR / STATE_FILE

    def _state_view(self) -> dict:
        """The parsed state, shared. Read it, never edit it: writers use `state()`."""
        if not self.state_path.is_file():
            return {"firmware": None, "installed": {}, "created": None}
        info = self.state_path.stat()
        stamp = (_STATE_WRITES[0], info.st_mtime_ns, info.st_size)
        if self._state_cache is None or self._state_stamp != stamp:
            self._state_cache = json.loads(self.state_path.read_text())
            self._state_stamp = stamp
        return self._state_cache

    def state(self) -> dict:
        """A copy, for callers that edit what they are given and then save it back.

        The read-only properties go through `_state_view` instead: a page load asks
        for `installed` a thousand times, and copying the state that often was a
        third of a warm page load.
        """
        return copy.deepcopy(self._state_view())

    def save_state(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
        tmp.replace(self.state_path)
        _STATE_WRITES[0] += 1
        self._state_cache = None
        self._state_stamp = None

    @property
    def writes(self) -> int:
        """How many times the state file has been written in this process.

        A scan reads the state file as well as the card, so a write is a reason to
        scan again. Comparing this counter is free; stat-ing a card that has gone
        to sleep to find out the same thing is not.
        """
        return _STATE_WRITES[0]

    def init(self, firmware: str | None = None, force: bool = False) -> dict:
        state = self.state()
        if state.get("created") and not force:
            raise CardError("card already initialised (use --force to reset)")
        state.update(
            {
                "firmware": firmware,
                "installed": {},
                "created": time.time(),
                "generator": f"mpcpm {__version__}",
                # A name for this card that survives being remounted under another
                # volume name, so the page can tell "the same card, new path" from
                # "another card".
                "card_id": uuid.uuid4().hex,
            }
        )
        self.save_state(state)
        return state

    @property
    def card_id(self) -> str | None:
        """This card's own name, or None for a card mpcpm has not written yet."""
        return self._state_view().get("card_id")

    def ensure_card_id(self) -> str | None:
        """Give an already-managed card an id, once. A bare folder gets none.

        The id lives in the state file, so this writes one field on the first switch
        to a card that predates it. It refuses to create a state file for a folder
        mpcpm has never managed: that would make it look initialised.
        """
        state = self.state()
        if state.get("card_id"):
            return state["card_id"]
        if not self.state_path.is_file():
            return None
        state["card_id"] = uuid.uuid4().hex
        self.save_state(state)
        return state["card_id"]

    def set_firmware(self, firmware: str) -> dict:
        state = self.state()
        if not state.get("created"):
            raise CardError("card is not initialised; run 'mpcpm card init' first")
        state["firmware"] = firmware
        self.save_state(state)
        return state

    def record_firmware(self, firmware: str) -> dict:
        """Set the stock firmware, creating the state file if this card has none.

        The firmware selector is what starts a card being managed, so it has to work
        on a card mpcpm has never touched. This is deliberately not `init`, which
        resets `installed`: a state file someone edited should keep its contents.
        """
        state = self.state()
        state["firmware"] = firmware.strip()
        state.setdefault("installed", {})
        if not state.get("created"):
            state["created"] = time.time()
            state["generator"] = f"mpcpm {__version__}"
        self.save_state(state)
        return state

    @property
    def firmware_recorded(self) -> str | None:
        """What `card init --firmware` declared. None until someone says so."""
        return self._state_view().get("firmware")

    def detect_firmware(self) -> tuple[str | None, str | None]:
        """The stock firmware a launcher recorded, and where it was read.

        SampleBoot 1.0.7 and newer write `detected-firmware.txt` at every boot
        as `"<sha256> <version>"`, so the version is the last field. Older
        releases log the same reading as `stock binary sha256 ..., firmware
        <version>` in `last-boot.log` (or `boot-history.log` for earlier boots).
        `firmware.txt` is not read: it lists every firmware SampleBoot knows,
        not the one this card is running, so its last line was always 1.4.0.8
        since 1.0.4 and always 1.3.0.12 before that.
        This is evidence from the card, not a guess from the registry: nothing
        here infers a firmware from which packages are present.
        """
        for rel in FIRMWARE_STAMPS:
            path = self.root / rel
            if not path.is_file():
                continue
            text = path.read_text(errors="replace").strip()
            fields = text.split()
            if fields and _VERSIONISH.match(fields[-1]):
                return fields[-1], rel
            # The launcher wrote its reading and it is `unknown`: older logs on
            # the card would be a stale guess, not this card's firmware.
            return None, None
        for rel in FIRMWARE_LOGS:
            path = self.root / rel
            if not path.is_file():
                continue
            lines = path.read_text(errors="replace").splitlines()
            for line in reversed(lines):
                match = _FIRMWARE_LOG_LINE.search(line)
                if not match:
                    continue
                if _VERSIONISH.match(match.group(1)):
                    return match.group(1), rel
                return None, None
        return None, None

    @property
    def firmware_source(self) -> str | None:
        """`recorded`, the path a launcher wrote it to, or None."""
        if self.firmware_recorded:
            return "recorded"
        version, where = self.detect_firmware()
        return where if version else None

    @property
    def firmware(self) -> str | None:
        """The stock firmware the gate answers against.

        The declaration wins, because `card init --firmware` is a decision. Failing
        that, a launcher that recorded what the device reported is read: a card
        mpcpm never installed should not have to be asked a question its own menu
        already answered.
        """
        recorded = self.firmware_recorded
        if recorded:
            return recorded
        return self.detect_firmware()[0]

    @property
    def installed(self) -> dict[str, dict]:
        return self._state_view().get("installed", {})

    @property
    def removed(self) -> dict[str, dict]:
        """Tombstones: what was taken off this card, and when."""
        return self._state_view().get("removed", {})

    @property
    def parked(self) -> dict[str, dict]:
        """Systems hidden from the menu: id → the folder name to restore."""
        return self._state_view().get("parked", {})

    # ---- probing -----------------------------------------------------
    def _launcher_markers(self, launcher: str) -> tuple[str, ...] | None:
        for markers in LAUNCHER_MARKERS.get(launcher, []):
            if all((self.root / m).exists() for m in markers):
                return markers
        return None

    def detect_launcher(self) -> str | None:
        for launcher in LAUNCHER_MARKERS:
            if self._launcher_markers(launcher) is not None:
                return launcher
        return None

    def launcher_path(self) -> str | None:
        """The launcher's own folder, as the card holds it."""
        for launcher in LAUNCHER_MARKERS:
            markers = self._launcher_markers(launcher)
            if markers is not None:
                return str(Path(markers[0]).parent)
        return None

    def menu_dir(self) -> Path | None:
        """Where the launcher on this card keeps the systems it runs."""
        launcher = self.detect_launcher()
        rel = MENU_DIRS.get(launcher or "")
        if not rel:
            return None
        path = self.root / rel
        return path if path.is_dir() else None

    def menu_label_file(self) -> str | None:
        return MENU_LABEL_FILES.get(self.detect_launcher() or "")

    def has(self, rel: str) -> bool:
        return (self.root / rel).exists()

    def fingerprint(self) -> dict:
        """Cheap identity of the card, useful in logs and the lockfile."""
        total = 0
        for p in self.root.iterdir():
            if p.name in USER_DATA_DIRS:
                continue
            if p.is_dir():
                total += len(list(p.rglob("*")))
            else:
                total += 1
        return {"name": self.root.name, "entries": total, "launcher": self.detect_launcher()}

    def claims_present(self, claims: set[str]) -> bool:
        return all(self.has(c) for c in claims)

    def hosts_present(self) -> set[str]:
        """Software on the card that something else can run inside.

        Installed packages count, but so does anything recognised from the
        filesystem, because a card can arrive with a launcher or an OS the
        manager never installed.
        """
        present = set(self.installed)
        # The stock app is what a card boots without a custom OS, so it counts as
        # present: a stock plug-in needs nothing else installed.
        present.add("stock")
        launcher = self.detect_launcher()
        if launcher:
            present.add(launcher)
        for marker, host in (
            ("firmware/melodee", "melodee"),
            ("autorun/mods/Melodee", "melodee"),
            ("firmware/sampqol", "sampqol"),
        ):
            if self.has(marker):
                present.add(host)
        return present


# Cards this machine has already opened. A volume has one name while it is mounted
# and none while it is not, so the page cannot find yesterday's card by scanning;
# remembering the paths is what makes "click the card you used last time" work.
CARDS_FILE = Path(os.environ.get("MPCPM_CARDS",
                                 Path.home() / ".config" / "mpcpm" / "cards.json"))


def remembered_cards() -> list[dict]:
    """Cards used before, newest first, as {"path": Path, "id": str | None}.

    Best effort: a bad file is no cards, and the first version of this file held
    plain paths, which still read.
    """
    try:
        data = json.loads(CARDS_FILE.read_text())
    except (OSError, ValueError):
        return []
    raw = data.get("cards") if isinstance(data, dict) else None
    out: list[dict] = []
    for item in raw or []:
        if isinstance(item, str):
            out.append({"path": Path(item), "id": None})
        elif isinstance(item, dict) and isinstance(item.get("path"), str):
            out.append({"path": Path(item["path"]), "id": item.get("id") or None})
    return out


def _write_cards(entries: list[dict]) -> None:
    try:
        CARDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CARDS_FILE.with_suffix(".tmp")
        body = {"cards": [{"path": str(e["path"]), "id": e.get("id")} for e in entries]}
        tmp.write_text(json.dumps(body, indent=1))
        tmp.replace(CARDS_FILE)
    except OSError:
        pass        # a read-only home costs the shortcut, not the page


def remember_card(root: Path, card_id: str | None = None) -> None:
    """Add a card to the remembered list, newest first, without duplicates.

    `card_id` is the id in the card's own state file. It is what makes a volume that
    remounts under another name (`/Volumes/MPC4GB-1`) the same card rather than a
    second one, so it is stored beside the path and replaced whenever either matches.
    """
    root = Path(root).resolve()
    keep = [e for e in remembered_cards()
            if e["path"] != root and not (card_id and e["id"] == card_id)]
    keep.insert(0, {"path": root, "id": card_id})
    _write_cards(keep[:8])


def forget_card(root: Path) -> bool:
    """Drop a card from the remembered list. Nothing on the card is touched."""
    root = Path(root).resolve()
    entries = remembered_cards()
    keep = [e for e in entries if e["path"] != root]
    if len(keep) == len(entries):
        return False
    _write_cards(keep)
    return True


def find_mounted_cards(base: Path | None = None) -> list[Path]:
    """Best-effort: mounted volumes that look like an MPC Sample card."""
    import platform

    base = base or (Path("/Volumes") if platform.system() == "Darwin" else Path("/media"))
    out: list[Path] = []
    if not base.is_dir():
        return out
    for p in base.iterdir():
        if not p.is_dir():
            continue
        if (p / "autorun").exists() or (p / "firmware").exists() or (p / STATE_DIR).exists():
            out.append(p)
    return out

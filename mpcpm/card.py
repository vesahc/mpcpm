"""The card: what is on it, what it claims to be, and its state file."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__

STATE_DIR = ".mpcpm"
STATE_FILE = "state.json"

# Markers used to identify a launcher from the card alone.
LAUNCHER_MARKERS = {
    "sampleboot": ["autorun/sampleboot/sampleboot.sh"],
    "mpselector": ["autorun/mpc-select"],
}
# Directories that are user data on any card: never pruned, never counted as ours.
USER_DATA_DIRS = {"projects", "Samples", "samples", "Expansions", "LOST.DIR", ".Spotlight-V100"}


class CardError(Exception):
    pass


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

    # ---- state -------------------------------------------------------
    @property
    def state_path(self) -> Path:
        return self.root / STATE_DIR / STATE_FILE

    def state(self) -> dict:
        if not self.state_path.is_file():
            return {"firmware": None, "installed": {}, "created": None}
        return json.loads(self.state_path.read_text())

    def save_state(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
        tmp.replace(self.state_path)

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
            }
        )
        self.save_state(state)
        return state

    def set_firmware(self, firmware: str) -> dict:
        state = self.state()
        if not state.get("created"):
            raise CardError("card is not initialised; run 'mpcpm card init' first")
        state["firmware"] = firmware
        self.save_state(state)
        return state

    @property
    def firmware(self) -> str | None:
        return self.state().get("firmware")

    @property
    def installed(self) -> dict[str, dict]:
        return self.state().get("installed", {})

    @property
    def removed(self) -> dict[str, dict]:
        """Tombstones: what was taken off this card, and when."""
        return self.state().get("removed", {})

    @property
    def parked(self) -> dict[str, dict]:
        """Systems hidden from the menu: id → the folder name to restore."""
        return self.state().get("parked", {})

    # ---- probing -----------------------------------------------------
    def detect_launcher(self) -> str | None:
        for launcher, markers in LAUNCHER_MARKERS.items():
            if all((self.root / m).exists() for m in markers):
                return launcher
        return None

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

"""Emulator hand-off: prove a card is bootable, and bundle what the emulator needs.

The MPC Sample emulator (Phenix2417/mpc-sample-emulator) runs Akai's firmware in
Android's Linux terminal, with the microSD card as a folder — so a card's autorun
boots there exactly as on hardware. It cannot be launched from a desktop, so this
does the two useful things instead: check the card would boot, and produce a
bundle of just the bootable files to copy over.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .card import USER_DATA_DIRS, Card

EMULATOR_ID = "mpc-sample-emulator"


@dataclass
class Preflight:
    ok: bool = True
    notes: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    def note(self, text: str) -> None:
        self.notes.append(text)

    def block(self, text: str) -> None:
        self.ok = False
        self.blockers.append(text)


def preflight(card: Card) -> Preflight:
    """Would this card boot somewhere? The things a launcher needs to exist."""
    out = Preflight()
    launcher = card.detect_launcher()
    if launcher:
        out.note(f"launcher detected: {launcher}")
    elif card.has("autorun") or card.has("autorun.sh"):
        out.note("autorun present without a recognised launcher — boots the stock app "
                 "or a single system")
    else:
        out.block("no autorun/ and no autorun.sh — the card would boot stock, nothing to test")

    if not card.firmware:
        out.note("card firmware not recorded; the emulator runs its own firmware, so "
                 "this only affects which builds are offered")
    elif not card.firmware.startswith("1.3"):
        # The kit documents 1.3.0; a 1.4-only card is not a fair test there.
        out.block(f"this card is on {card.firmware}, but the emulator documents "
                  f"firmware 1.3.0 — anything 1.4-only (MP Selector, GRIDZILLA 1.4) "
                  f"will not boot in it")

    for rid, entry in card.installed.items():
        out.note(f"{rid} {entry.get('version', '')}".strip())

    if card.has("firmware") and launcher == "mpselector":
        hosted = [p.name for p in (card.root / "firmware").iterdir() if p.is_dir()]
        out.note(f"systems under firmware/: {', '.join(sorted(hosted)) or 'none'}")
    return out


def boot_paths(card: Card) -> list[str]:
    """Top-level entries the MPC boots from — not samples, projects or our own state."""
    names: set[str] = set()
    for entry in card.installed.values():
        for rel in entry.get("files", []):
            names.add(rel.split("/")[0])
    for name in ("autorun", "autorun.sh", "firmware"):
        if card.has(name):
            names.add(name)
    for skip in USER_DATA_DIRS:
        names.discard(skip)
    names.discard(".mpcpm")
    return sorted(n for n in names if card.has(n))


def build_bundle(card: Card, out: Path) -> tuple[Path, int, int]:
    """Zip the bootable subset. Returns (path, files, bytes)."""
    paths = boot_paths(card)
    files = 0
    total = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in paths:
            src = card.root / name
            if src.is_file():
                zf.write(src, name)
                files += 1
                total += src.stat().st_size
                continue
            for path in sorted(src.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(card.root).as_posix()
                if rel.split("/")[0] in USER_DATA_DIRS:
                    continue
                zf.write(path, rel)
                files += 1
                total += path.stat().st_size
    return out, files, total


def instructions(bundle: Path, card: Card) -> list[str]:
    return [
        "The emulator runs on Android (Termux), not this machine, so it cannot be "
        "started from here.",
        f"1. copy {bundle.name} to the phone (or carry it first: "
        f"'mpcpm --card {card.root} stage {EMULATOR_ID}')",
        "2. unzip it into the kit's card folder, replacing what is there",
        "3. start the kit on the phone and let the autorun boot",
        "Akai's firmware is not included: the kit unpacks the official updater you "
        "supply, on the phone only.",
    ]

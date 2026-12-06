"""Parking: take a system off the boot menu without removing it.

SampleBoot hides any folder in `autorun/mods/` whose name starts with `_`, so
renaming is the one reversible "off the menu" switch a card offers. Parking is
therefore defined against SampleBoot and refuses on any other launcher instead of
inventing a convention: nothing is deleted, the folder is renamed, and `.mpcpm`
remembers the name it had so `unpark` puts it back exactly.

This is hygiene, not safety. A system that does not run on the card's firmware
fails to start and SampleBoot falls back to the stock app either way; parking
just stops a dead entry sitting on the menu and being picked by mistake.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from .card import Card
from .registry import Registry

MODS = "autorun/mods/"
PREFIX = "_"


class ParkError(Exception):
    pass


@dataclass
class Candidate:
    id: str
    name: str
    version: str
    folder: str            # as installed: 'autorun/mods/<name>'
    reason: str            # why the target firmware refuses this build

    @property
    def hidden(self) -> str:
        path = Path(self.folder)
        return str(path.with_name(PREFIX + path.name))

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "version": self.version,
                "folder": self.folder, "hidden": self.hidden, "reason": self.reason}


def launcher_problem(card: Card) -> str | None:
    """Why parking cannot work on this card, or None when it can."""
    launcher = card.detect_launcher()
    if launcher is None:
        return ("no boot menu on this card — nothing to hide a system from; "
                "install SampleBoot first")
    if launcher != "sampleboot":
        return (f"{launcher} has no hidden-folder convention, so it cannot park. "
                f"Remove the system instead, or switch the card to SampleBoot")
    return None


def menu_folder(card: Card, rid: str) -> str | None:
    """The single `autorun/mods/<name>` folder an installed package occupies.

    Ambiguity is answered with None rather than a guess: a package spread over two
    folders, or installed at the card root, is not something a rename can hide.
    """
    entry = card.installed.get(rid) or {}
    folders = {MODS + f[len(MODS):].split("/")[0]
               for f in entry.get("files") or [] if f.startswith(MODS) and f[len(MODS):]}
    return folders.pop() if len(folders) == 1 else None


def candidates(registry: Registry, card: Card,
               firmware: str | None) -> tuple[list[Candidate], list[str]]:
    """What the target firmware refuses, split into parkable and unexplained."""
    ready: list[Candidate] = []
    unclear: list[str] = []
    problem = launcher_problem(card)
    if problem:
        # Answered here rather than by each caller: a caller that forgets to check
        # would otherwise rename folders on a menu that does not understand `_`.
        return [], [problem]
    if not firmware:
        return [], ["card firmware unknown — run 'mpcpm card init --firmware X'"]

    for rid in sorted(card.installed):
        if rid not in registry:
            continue
        recipe = registry.get(rid)
        # A launcher is the thing doing the hiding; parking it is meaningless.
        if recipe.kind == "launcher":
            continue
        entry = card.installed[rid]
        version = entry.get("version") or ""
        ok, why = recipe.check_firmware(firmware, version or None,
                                        on_card=(firmware == card.firmware))
        if ok:
            continue
        folder = menu_folder(card, rid)
        if folder is None:
            unclear.append(f"{recipe.name}: not a single menu folder — "
                           f"installed at the card root? remove it first")
            continue
        if Path(folder).name.startswith(PREFIX):
            continue  # already parked
        if not (card.root / folder).is_dir():
            unclear.append(f"{recipe.name}: {folder} is not on the card any more")
            continue
        ready.append(Candidate(id=rid, name=recipe.name, version=version,
                               folder=folder, reason=why))
    return ready, unclear


def park(card: Card, ready: list[Candidate], firmware: str,
         dry_run: bool = False) -> tuple[list[dict], list[str]]:
    """Rename each candidate's folder out of the menu and remember it."""
    state = card.state()
    parked = state.setdefault("parked", {})
    done: list[dict] = []
    refused: list[str] = []
    for cand in ready:
        src = card.root / cand.folder
        dst = card.root / cand.hidden
        if dst.exists():
            refused.append(f"{cand.name}: {cand.hidden} already exists — "
                           f"rename or remove it first")
            continue
        if not dry_run:
            try:
                src.rename(dst)
            except OSError as exc:
                refused.append(f"{cand.name}: {exc}")
                continue
            parked[cand.id] = {"folder": cand.folder, "version": cand.version,
                               "for": firmware, "at": time.time()}
        done.append({**cand.as_dict(), "dry_run": dry_run})
    if not dry_run:
        card.save_state(state)
    return done, refused


def unpark(card: Card, ids: list[str] | None = None,
           dry_run: bool = False) -> tuple[list[dict], list[str]]:
    """Put parked systems back on the menu, under the names they had."""
    state = card.state()
    parked = state.get("parked") or {}
    wanted = ids or sorted(parked)
    done: list[dict] = []
    missing: list[str] = []
    for rid in wanted:
        info = parked.get(rid)
        if not info:
            missing.append(f"{rid}: not parked on this card")
            continue
        folder = info.get("folder") or ""
        hidden = str(Path(folder).with_name(PREFIX + Path(folder).name))
        src = card.root / hidden
        dst = card.root / folder
        if not src.is_dir():
            missing.append(f"{rid}: {hidden} is not on the card — left as recorded")
            continue
        if dst.exists():
            missing.append(f"{rid}: {folder} already exists — not overwriting it")
            continue
        if not dry_run:
            try:
                src.rename(dst)
            except OSError as exc:
                missing.append(f"{rid}: {exc}")
                continue
            parked.pop(rid, None)
        done.append({"id": rid, "from": hidden, "to": folder, "dry_run": dry_run})
    if not dry_run:
        state["parked"] = parked
        card.save_state(state)
    return done, missing

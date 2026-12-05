"""Turning a release archive into files on a card — planned, then applied."""

from __future__ import annotations

import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .card import Card
from .registry import Recipe, file_entry, tree_entries


class InstallError(Exception):
    pass


@dataclass
class Change:
    action: str  # add | replace | skip
    rel: str
    bytes: int = 0

    def __str__(self) -> str:
        sign = {"add": "+", "replace": "~", "skip": "-"}[self.action]
        return f"  {sign} {self.rel}"


def _safe(name: str) -> str:
    if name.startswith("/") or ".." in Path(name).parts:
        raise InstallError(f"refusing unsafe archive path: {name}")
    return name


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def plan(recipe: Recipe, archive: Path, card: Card) -> list[Change]:
    changes: list[Change] = []
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        for step in recipe.steps_for(card.detect_launcher()):
            if step.mode == "tree":
                prefix, entries = tree_entries(names, step.src)
                if not entries:
                    changes.append(Change("add", step.dst.rstrip("/") + "/"))
                    continue
                if any(card.has(p) for p in step.skip_if_exists):
                    changes.append(Change("skip", f"{step.dst} (kept: user data already there)"))
                    continue
                for entry in entries:
                    rel = entry[len(prefix):]
                    if not rel:
                        changes.append(Change("add", step.dst.rstrip("/") + "/"))
                        continue
                    target = f"{step.dst}/{rel}".rstrip("/")
                    _safe(target)
                    info = zf.getinfo(entry)
                    if entry.endswith("/"):
                        changes.append(Change("add", target + "/"))
                    elif _is_symlink(info):
                        raise InstallError(f"{recipe.id}: archive contains a symlink ({entry}); exFAT cannot store it")
                    else:
                        action = "replace" if card.has(target) else "add"
                        changes.append(Change(action, target, info.file_size))
            elif step.mode == "file":
                entry = file_entry(names, step.src)
                target = step.dst
                _safe(target)
                info = zf.getinfo(entry)
                action = "replace" if card.has(target) else "add"
                changes.append(Change(action, target, info.file_size))
    return changes


def apply(recipe: Recipe, archive: Path, sha256: str, card: Card, version: str,
          source_url: str | None = None, backup: bool = True) -> dict:
    changes = plan(recipe, archive, card)
    files: list[str] = []

    # 1. Back up anything we are about to replace, so a bad build is one copy away.
    if backup:
        stamp = f"{recipe.id}/{version}"

        for change in changes:
            if change.action != "replace":
                continue
            src = card.root / change.rel.rstrip("/")
            if src.is_file():
                dest = card.root / ".mpcpm" / "backup" / stamp / change.rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)

    # 2. Write.
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        for step in recipe.steps_for(card.detect_launcher()):
            if step.mode == "tree":
                prefix, entries = tree_entries(names, step.src)
                if any(card.has(p) for p in step.skip_if_exists):
                    continue
                if not entries:
                    (card.root / step.dst).mkdir(parents=True, exist_ok=True)
                    continue
                for entry in entries:
                    rel = entry[len(prefix):]
                    if not rel:
                        (card.root / step.dst).mkdir(parents=True, exist_ok=True)
                        continue
                    target = card.root / f"{step.dst}/{rel}".rstrip("/")
                    if entry.endswith("/"):
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(entry) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    mode = zf.getinfo(entry).external_attr >> 16
                    if mode & 0o777:
                        target.chmod(mode & 0o777)
                    files.append(str(target.relative_to(card.root)))
            elif step.mode == "file":
                entry = file_entry(names, step.src)
                target = card.root / step.dst
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(entry) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                mode = zf.getinfo(entry).external_attr >> 16
                if mode & 0o777:
                    target.chmod(mode & 0o777)
                files.append(str(target.relative_to(card.root)))

    # 3. Record, in the card's own state file.
    state = card.state()
    state.setdefault("installed", {})[recipe.id] = {
        "version": version,
        "sha256": sha256,
        "files": files,
        "installed_at": time.time(),
        "source_url": source_url,
    }
    card.save_state(state)
    return state["installed"][recipe.id]


def uninstall(recipe: Recipe, card: Card) -> dict:
    """Remove only the files we recorded; leave user data alone."""
    state = card.state()
    entry = state.get("installed", {}).pop(recipe.id, None)
    if not entry:
        raise InstallError(f"{recipe.id} is not installed")
    for rel in sorted(entry["files"], key=len, reverse=True):
        path = card.root / rel
        if path.is_file():
            path.unlink()
    for rel in sorted({Path(f).parts[0] for f in entry["files"]}, key=len, reverse=True):
        top = card.root / rel
        if top.is_dir() and not any(top.iterdir()):
            top.rmdir()
    card.save_state(state)
    return entry

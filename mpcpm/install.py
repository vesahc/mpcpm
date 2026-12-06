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


def _try_chmod(path: Path, mode: int) -> None:
    """exFAT stores no Unix permissions: chmod may no-op or raise. Never fail on it."""
    if not mode & 0o777:
        return
    try:
        path.chmod(mode & 0o777)
    except OSError:
        pass


def _render(template: str, recipe: Recipe, version: str) -> str:
    return template.replace("{name}", recipe.name).replace("{version}", version or "")


def plan(recipe: Recipe, archive: Path, card: Card, version: str = "") -> list[Change]:
    changes: list[Change] = []
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        for step in recipe.steps_for(card.detect_launcher()):
            if step.mode == "text":
                target = step.dst
                _safe(target)
                body = _render(step.content, recipe, version)
                action = "replace" if card.has(target) else "add"
                changes.append(Change(action, target, len(body.encode())))
            elif step.mode == "touch":
                target = step.dst
                _safe(target)
                changes.append(Change("skip" if card.has(target) else "add", target))
            elif step.mode == "tree":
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
          source_url: str | None = None, backup: bool = True,
          checksum_source: str | None = None) -> dict:
    changes = plan(recipe, archive, card, version)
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
            if step.mode == "text":
                target = card.root / step.dst
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(_render(step.content, recipe, version) + "\n")
                files.append(str(target.relative_to(card.root)))
            elif step.mode == "touch":
                target = card.root / step.dst
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("")
                    files.append(str(target.relative_to(card.root)))
            elif step.mode == "tree":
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
                    _try_chmod(target, zf.getinfo(entry).external_attr >> 16)
                    files.append(str(target.relative_to(card.root)))
            elif step.mode == "file":
                entry = file_entry(names, step.src)
                target = card.root / step.dst
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(entry) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                _try_chmod(target, zf.getinfo(entry).external_attr >> 16)
                files.append(str(target.relative_to(card.root)))

    # 3. Record, in the card's own state file. Claims are stored as installed, so
    # removing a launcher later cannot rewrite where a system was put.
    launcher = card.detect_launcher()
    state = card.state()
    state.setdefault("installed", {})[recipe.id] = {
        "version": version,
        "sha256": sha256,
        # "upstream" when the release publishes a checksum, "none" when the bytes
        # were accepted without one. Recorded because the hash alone cannot say
        # whether anyone else ever agreed with it.
        "checksum_source": checksum_source,
        "files": files,
        "claims": sorted(recipe.claims_for(launcher)),
        "launcher": launcher,
        "installed_at": time.time(),
        "source_url": source_url,
    }
    card.save_state(state)
    return state["installed"][recipe.id]


def stage(recipe: Recipe, archive: Path, card: Card, version: str, sha256: str) -> dict:
    """Copy a desktop tool's release onto the card, under _mpcpm/tools/.

    The MPC cannot run these; this is a portable copy of the installer that
    travels with the card, recorded so updates can be compared later.
    """
    dest_dir = card.root / "_mpcpm" / "tools" / recipe.id
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / archive.name
    shutil.copy2(archive, dest)
    state = card.state()
    state.setdefault("staged", {})[recipe.id] = {
        "version": version,
        "sha256": sha256,
        "file": str(dest.relative_to(card.root)),
        "staged_at": time.time(),
    }
    card.save_state(state)
    return state["staged"][recipe.id]


def stranded_by_removing(card: Card, recipe: Recipe) -> list[str]:
    """Installed packages that live inside a launcher and stop booting without it."""
    if recipe.kind != "launcher":
        return []
    return [other for other, entry in card.installed.items()
            if other != recipe.id and any("/" in c for c in entry.get("claims") or [])]


def uninstall(recipe: Recipe, card: Card, trash: bool = True) -> dict:
    """Take a package off the card, moving its files to .mpcpm/trash by default.

    Deleting is the one irreversible thing this tool can do, so the default is a
    dated folder on the card that `restore` can pull back from. `trash=False` is
    for callers that have already made that decision explicit.
    """
    state = card.state()
    entry = state.get("installed", {}).pop(recipe.id, None)
    if not entry:
        raise InstallError(f"{recipe.id} is not installed")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    trash_rel = f".mpcpm/trash/{stamp}-{recipe.id}"
    trash_root = card.root / trash_rel
    moved = 0
    for rel in sorted(entry["files"]):
        src = card.root / rel
        if not src.is_file():
            continue
        if trash:
            dest = trash_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
        else:
            src.unlink()
        moved += 1

    # Directories the package created and that are now empty.
    for rel in sorted({Path(f).parts[0] for f in entry["files"]}, key=len, reverse=True):
        top = card.root / rel
        if top.is_dir() and not any(top.iterdir()):
            top.rmdir()

    state.setdefault("removed", {})[recipe.id] = {
        "version": entry.get("version"),
        "sha256": entry.get("sha256"),
        "files": moved,
        "removed_at": time.time(),
        "trash": trash_rel if trash else None,
        "entry": entry,          # enough to put it back exactly as it was
    }
    card.save_state(state)
    return entry


def trashed(card: Card) -> list[dict]:
    """Tombstones that still have their files in the trash."""
    out = []
    for rid, tomb in card.removed.items():
        rel = tomb.get("trash")
        if not rel:
            continue
        root = card.root / rel
        size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) if root.is_dir() else 0
        out.append({"id": rid, "trash": rel, "files": tomb.get("files", 0),
                    "bytes": size, "removed_at": tomb.get("removed_at", 0),
                    "version": tomb.get("version")})
    out.sort(key=lambda r: r["removed_at"], reverse=True)
    return out


def restore(card: Card, key: str) -> dict:
    """Put a removed package back, from its trash folder, with its old state."""
    tombs = card.removed
    match = key if key in tombs else next(
        (rid for rid, t in tombs.items() if (t.get("trash") or "").endswith(f"-{key}")), None)
    if not match:
        raise InstallError(f"nothing removed called '{key}'")
    tomb = tombs[match]
    rel = tomb.get("trash")
    entry = tomb.get("entry")
    if not rel or not entry:
        raise InstallError(f"{match} was removed without keeping a copy")
    root = card.root / rel
    if not root.is_dir():
        raise InstallError(f"trash folder for {match} is gone ({rel})")

    restored = 0
    for file_rel in entry.get("files", []):
        src = root / file_rel
        if not src.is_file():
            continue
        dest = card.root / file_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        restored += 1

    state = card.state()
    state["installed"][match] = entry
    state["removed"].pop(match, None)
    card.save_state(state)
    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()
    return {"id": match, "restored": restored, "version": entry.get("version")}


def empty_trash(card: Card, older_than_days: float | None = None,
                everything: bool = False) -> dict:
    """Delete what is in the trash. Without arguments nothing older is required."""
    cutoff = None
    if older_than_days is not None:
        cutoff = time.time() - older_than_days * 86400
    state = card.state()
    purged, kept, freed = [], [], 0
    for rid, tomb in list(state.get("removed", {}).items()):
        rel = tomb.get("trash")
        if not rel:
            continue
        if not everything and cutoff is not None and (tomb.get("removed_at") or 0) > cutoff:
            kept.append(rid)
            continue
        if not everything and cutoff is None:
            kept.append(rid)
            continue
        root = card.root / rel
        if root.is_dir():
            freed += sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
            shutil.rmtree(root, ignore_errors=True)
        tomb["trash"] = None
        tomb.pop("entry", None)
        purged.append(rid)
    card.save_state(state)
    return {"purged": purged, "kept": kept, "bytes": freed}

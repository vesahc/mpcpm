"""Turning a release archive into files on a card - planned, then applied."""

from __future__ import annotations

import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .card import STATE_DIR, Card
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


def _render(template: str, recipe: Recipe, version: str, firmware: str = "") -> str:
    """Fill a host file template. `{firmware}` is the card's own build, which is
    what a menu entry (MP Selector's `akai`) has to name when one package ships a
    build per firmware line."""
    return (template.replace("{name}", recipe.name)
            .replace("{version}", version or "")
            .replace("{firmware}", firmware or ""))


def plan(recipe: Recipe, archive: Path, card: Card, version: str = "") -> list[Change]:
    changes: list[Change] = []
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        for step in recipe.steps_for(card.detect_launcher(), card.firmware):
            if step.mode == "text":
                target = step.dst
                _safe(target)
                body = _render(step.content, recipe, version, card.firmware or "")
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


def _retire_adopted(card: Card, previous: dict | None, steps: list, rid: str) -> str | None:
    """Move the folder an adopted package lived in when the install writes elsewhere.

    A card built by hand names its folders itself (`SampQOL-0.3.0`), while a recipe
    with a launcher writes the launcher's convention (`autorun/mods/SampQOL OS`). An
    update then lands beside the old folder instead of over it, and the menu shows
    the package twice. The old folder goes to the trash, because it is the package's
    own files and taking them somewhere reversible costs nothing.
    """
    rel = ((previous or {}).get("found") or {}).get("path", "").strip("/")
    if not rel:
        return None
    folder = card.root / rel
    if not folder.is_dir():
        return None
    for step in steps:
        dst = step.dst.strip("/")
        if dst == rel or dst.startswith(rel + "/") or rel.startswith(dst + "/"):
            return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = card.root / ".mpcpm" / "trash" / f"{stamp}-{rid}-old"
    if dest.exists():
        dest = dest.with_name(dest.name + "-1")
    dest.parent.mkdir(parents=True, exist_ok=True)
    files = sum(1 for p in folder.rglob("*") if p.is_file())
    size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    shutil.move(str(folder), str(dest))
    parent = folder.parent
    while parent != card.root and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent
    # A folder nobody can see is not "kept in the trash": record it, so `trash` lists
    # it and `restore` can put it back where it was.
    return {"path": rel, "trash": str(dest.relative_to(card.root)),
            "files": files, "bytes": size,
            "version": ((previous or {}).get("found") or {}).get("version")
                       or (previous or {}).get("version")}


def _ensure_writable(card: Card) -> None:
    """Fail with a sentence instead of a traceback when the card is mounted read-only.

    macOS mounts a card read-only when the volume was not ejected cleanly, and the
    first write then raised `OSError: [Errno 30] Read-only file system` from the
    middle of a backup, which reads as a crash rather than as a card that is not
    writable. The probe is the smallest write this tool can make.
    """
    probe = card.root / STATE_DIR / ".write-test"
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("")
        probe.unlink()
    except OSError as exc:
        raise InstallError(
            f"{card.root} cannot be written to - please check the write protection on "
            f"the card ({exc.strerror or exc}). macOS mounts a card read-only after an "
            f"unclean eject; eject it properly and plug it back in, then retry."
        ) from None


def apply(recipe: Recipe, archive: Path, sha256: str, card: Card, version: str,
          source_url: str | None = None, backup: bool = True,
          checksum_source: str | None = None) -> dict:
    """Write an install, turning a filesystem refusal into a sentence.

    A probe catches a card that is read-only everywhere (macOS does this after an
    unclean eject). The wrapper catches the rest: a volume can go away, or fill, in
    the middle of the backup or the copy, and a traceback from there says nothing.
    """
    _ensure_writable(card)
    try:
        return _apply(recipe, archive, sha256, card, version, source_url=source_url,
                      backup=backup, checksum_source=checksum_source)
    except OSError as exc:
        raise InstallError(
            f"writing to {card.root} failed part way through ({exc.strerror or exc}). "
            f"The card may have been unplugged, gone read-only or filled up; check it "
            f"before retrying."
        ) from None


def _apply(recipe: Recipe, archive: Path, sha256: str, card: Card, version: str,
           source_url: str | None = None, backup: bool = True,
           checksum_source: str | None = None) -> dict:
    changes = plan(recipe, archive, card, version)
    files: list[str] = []
    previous = (card.installed.get(recipe.id) or {})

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
        for step in recipe.steps_for(card.detect_launcher(), card.firmware):
            if step.mode == "text":
                target = card.root / step.dst
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(_render(step.content, recipe, version, card.firmware or "") + "\n")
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

    # 2b. An adopted package can have been living under a name of its own, which the
    # recipe does not write to. Retire it before recording, so the menu has one entry.
    steps = recipe.steps_for(card.detect_launcher(), card.firmware)
    retired = _retire_adopted(card, previous, steps, recipe.id)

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
        "claims": sorted(recipe.claims_for(launcher, card.firmware)),
        "launcher": launcher,
        "installed_at": time.time(),
        "source_url": source_url,
        # Where an adopted folder was moved from, when it had to be retired. In the
        # record so `check` and the page can say what happened to it.
        "retired": retired,
    }
    # Installing something clears its removal record and its parked flag. Leaving
    # them makes a package that is on the card resolve as "removed" and show up in
    # the trash beside its own files, which is what a reinstall after a launcher
    # switch produced on a real card.
    state.get("removed", {}).pop(recipe.id, None)
    state.get("parked", {}).pop(recipe.id, None)
    if retired:
        state.setdefault("retired", []).append({**retired, "id": recipe.id,
                                                "at": time.time()})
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


def _files_under(card: Card, path: str) -> list[str]:
    """Every file a card path names, for a file or a whole folder."""
    src = card.root / path
    if src.is_file():
        return [path]
    if src.is_dir():
        return [str(p.relative_to(card.root)) for p in sorted(src.rglob("*")) if p.is_file()]
    return []


def _prune_empty(card: Card, moved: list[str]) -> None:
    """Drop folders a move emptied, deepest first."""
    for top_rel in {Path(rel).parts[0] for rel in moved}:
        top = card.root / top_rel
        if not top.is_dir():
            continue
        for folder in sorted((p for p in top.rglob("*") if p.is_dir()),
                             key=lambda p: len(p.parts), reverse=True):
            if not any(folder.iterdir()):
                folder.rmdir()
        if not any(top.iterdir()):
            top.rmdir()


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

    # A file two packages both recorded belongs to whichever wrote it last, and the
    # record cannot tell you which that was. GRIDZILLA's record names the root
    # autorun.sh that a launcher has since replaced, so removing it would take the
    # menu with it. Keep anything another installed package also lists, and say so.
    shared: dict[str, str] = {}
    for other, other_entry in state.get("installed", {}).items():
        for rel in other_entry.get("files") or []:
            shared[str(rel)] = other

    stamp = time.strftime("%Y%m%d-%H%M%S")
    trash_rel = f".mpcpm/trash/{stamp}-{recipe.id}"
    trash_root = card.root / trash_rel
    taken: list[str] = []
    kept: list[dict] = []
    freed = 0

    def take(rel: str) -> None:
        nonlocal freed
        src_file = card.root / rel
        if not src_file.is_file():
            return
        freed += src_file.stat().st_size
        if trash:
            dest = trash_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_file), str(dest))
        else:
            src_file.unlink()
        taken.append(rel)

    for rel in sorted(entry["files"]):
        if rel in shared:
            kept.append({"path": rel, "by": shared[rel]})
            continue
        take(rel)

    # What the package's own installer added after mpcpm wrote it. Not in the record,
    # so `remove` used to leave it behind: GRIDZILLA's startup results and its uploaded
    # releases sit inside its own `WaveGrid/` with nothing recording them.
    for path in recipe.teardown_paths:
        for rel in _files_under(card, path):
            if rel not in entry["files"] and rel not in shared:
                take(rel)

    _prune_empty(card, taken)

    state.setdefault("removed", {})[recipe.id] = {
        "version": entry.get("version"),
        "sha256": entry.get("sha256"),
        "files": len(taken),
        "removed_at": time.time(),
        "trash": trash_rel if trash else None,
        "kept": kept,
        "bytes": freed,
        "entry": {**entry, "files": taken},   # enough to put it back exactly as it was
    }
    card.save_state(state)
    return {**entry, "files": taken, "kept": kept}


def purge(recipe: Recipe, card: Card, trash: bool = True) -> dict:
    """Take a package's files off a card that carries them with no install record.

    A package reaches a card outside this tool all the time: copied by hand,
    installed by its own installer, or left behind after its record was dropped.
    `remove` cannot touch that, because it works from the install record. This walks
    what the recipe says belongs to the package instead, and it will not take a path
    an installed package claims: the launcher's `autorun.sh` is the launcher's, even
    when the package that once wrote it is the one being purged.

    Files go to `.mpcpm/trash` like `remove` does, so `restore` puts them back. The
    tombstone records `purged`, and `restore` then returns the files without
    claiming the package is installed: nothing here was ever verified.
    """
    state = card.state()
    if recipe.id in state.get("installed", {}):
        raise InstallError(f"{recipe.id} is installed - use 'mpcpm remove {recipe.id}'")

    owned: dict[str, str] = {}
    for other, entry in state.get("installed", {}).items():
        for claim in entry.get("claims") or []:
            owned[str(claim)] = other

    def holder(path: str) -> str | None:
        for claim, other in owned.items():
            if path == claim or path.startswith(claim + "/") or claim.startswith(path + "/"):
                return other
        return None

    stamp = time.strftime("%Y%m%d-%H%M%S")
    trash_rel = f".mpcpm/trash/{stamp}-{recipe.id}"
    taken: list[str] = []
    skipped: list[dict] = []
    freed = 0

    def take(rel: str) -> None:
        nonlocal freed
        src_file = card.root / rel
        if not src_file.is_file():
            return
        freed += src_file.stat().st_size
        if trash:
            dest = card.root / trash_rel / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_file), str(dest))
        else:
            src_file.unlink()
        taken.append(rel)

    for path in (recipe.teardown_paths or recipe.install_destinations):
        dst = _safe(path)
        who = holder(dst)
        if who:
            skipped.append({"path": dst, "why": f"claimed by {who}"})
            continue
        rels = _files_under(card, dst)
        if not rels:
            skipped.append({"path": dst, "why": "not on this card"})
            continue
        for rel in rels:
            take(rel)

    _prune_empty(card, taken)

    if taken:
        state.setdefault("removed", {})[recipe.id] = {
            "version": None,
            "sha256": None,
            "files": len(taken),
            "removed_at": time.time(),
            "trash": trash_rel if trash else None,
            "purged": True,
            "paths": taken,
            "bytes": freed,
        }
        card.save_state(state)
    return {"moved": taken, "skipped": skipped, "trash": trash_rel if trash and taken else None}


def uncarry(recipe_id: str, card: Card) -> dict:
    """Take a carried tool off the card, into the trash like anything else.

    The unit is the tool's folder under `_mpcpm/tools/<id>/`, not the archive inside
    it: opening an installer unpacks it right there, and taking only the zip would
    leave that behind with no record naming it. The whole folder moves to
    `.mpcpm/trash`, is recorded with its version and size, and `restore` puts the
    folder and the carried record back together.
    """
    state = card.state()
    entry = (state.get("staged") or {}).pop(recipe_id, None)
    if not entry:
        raise InstallError(f"{recipe_id} is not carried on this card")
    rel_file = str(entry.get("file") or "")
    folder_rel = f"_mpcpm/tools/{recipe_id}"
    folder = card.root / folder_rel
    archive = card.root / rel_file
    if not folder.is_dir() and not archive.is_file():
        # A record whose file is gone is worse than no record: drop it and say so,
        # rather than reporting a removal that did not happen.
        card.save_state(state)
        raise InstallError(f"{recipe_id}: the carried file is already gone ({rel_file})")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    trash_rel = f".mpcpm/trash/{stamp}-{recipe_id}"
    trash_root = card.root / trash_rel
    if folder.is_dir():
        files = [p for p in folder.rglob("*") if p.is_file()]
        count, freed = len(files), sum(p.stat().st_size for p in files)
        dest = trash_root / folder_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(dest))
    else:
        count, freed = 1, archive.stat().st_size
        dest = trash_root / rel_file
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(archive), str(dest))

    tools = card.root / "_mpcpm" / "tools"
    if tools.is_dir() and not any(tools.iterdir()):
        tools.rmdir()

    state.setdefault("removed", {})[recipe_id] = {
        "version": entry.get("version"),
        "sha256": entry.get("sha256"),
        "files": count,
        "removed_at": time.time(),
        "trash": trash_rel,
        "bytes": freed,
        "carried": {"file": rel_file, "folder": folder_rel,
                    "version": entry.get("version"), "sha256": entry.get("sha256")},
    }
    card.save_state(state)
    return {"id": recipe_id, "version": entry.get("version"), "trash": trash_rel,
            "files": count}


def trashed(card: Card) -> list[dict]:
    """Tombstones that still have their files in the trash.

    The size is recorded when the files are moved. It used to be measured here by
    walking the trash folders, which on a card with a few hundred megabytes of them
    made every page load wait on the card: 394 MB of trash cost the state request 30
    seconds. Tombstones from before this was recorded are measured once and written
    back, so the cost is paid once rather than on every load.
    """
    state = card.state()
    tombs = state.setdefault("removed", {})
    out, missing = [], False
    for item in state.get("retired") or []:
        rel = item.get("trash")
        if not rel:
            continue
        out.append({"id": item.get("id", ""), "trash": rel, "files": item.get("files", 0),
                    "bytes": item.get("bytes", 0), "removed_at": item.get("at", 0),
                    "version": item.get("version"), "kind": "superseded",
                    "path": item.get("path", "")})
    for rid, tomb in tombs.items():
        rel = tomb.get("trash")
        if not rel:
            continue
        size = tomb.get("bytes")
        if size is None:
            root = card.root / rel
            size = (sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
                    if root.is_dir() else 0)
            tomb["bytes"] = size
            missing = True
        out.append({"id": rid, "trash": rel, "files": tomb.get("files", 0),
                    "bytes": size, "removed_at": tomb.get("removed_at", 0),
                    "version": tomb.get("version"), "kind": "removed"})
    if missing:
        card.save_state(state)
    out.sort(key=lambda r: r["removed_at"], reverse=True)
    return out


def restore(card: Card, key: str) -> dict:
    """Put a removed package back, from its trash folder, with its old state."""
    superseded = (card.state().get("retired") or [])
    hit = next((item for item in superseded
                if item.get("id") == key
                or (item.get("trash") or "").endswith(f"-{key}")
                or (item.get("trash") or "").endswith(f"-{key}-old")), None)
    if hit:
        # Not restorable: the package is installed at a newer version, and putting the
        # old folder back beside it is exactly the duplicate an update retires.
        raise InstallError(
            f"the {hit.get('version') or 'older'} folder is kept for reference; "
            f"the package is installed at its newer version. 'mpcpm empty-trash --all' "
            f"clears it")

    tombs = card.removed
    match = key if key in tombs else next(
        (rid for rid, t in tombs.items() if (t.get("trash") or "").endswith(f"-{key}")), None)
    if not match:
        raise InstallError(f"nothing removed called '{key}'")
    tomb = tombs[match]
    rel = tomb.get("trash")
    entry = tomb.get("entry")
    if not rel:
        raise InstallError(f"{match} was removed without keeping a copy")
    carried = tomb.get("carried")
    if entry is None and carried is None and not tomb.get("purged"):
        raise InstallError(f"{match} was removed without keeping a copy")
    root = card.root / rel
    if not root.is_dir():
        raise InstallError(f"trash folder for {match} is gone ({rel})")

    restored = 0
    if carried is not None and carried.get("folder"):
        # A carried tool is a folder, not a list of files: put the whole thing back,
        # including whatever the installer unpacked there.
        src_root = root / str(carried["folder"])
        if not src_root.is_dir():
            raise InstallError(f"the carried folder for {match} is gone ({src_root})")
        dest_root = card.root / str(carried["folder"])
        dest_root.parent.mkdir(parents=True, exist_ok=True)
        moved = sum(1 for p in src_root.rglob("*") if p.is_file())
        shutil.move(str(src_root), str(dest_root))
        restored = moved
        moving = []
    elif entry is not None:
        moving = entry.get("files", [])
    elif carried is not None:
        moving = [carried.get("file")]
    else:
        moving = tomb.get("paths", [])
    for file_rel in moving:
        src = root / file_rel
        if not src.is_file():
            continue
        dest = card.root / file_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        restored += 1

    state = card.state()
    if entry is not None:
        state["installed"][match] = entry
    elif carried is not None:
        # It goes back as a carried tool, not as an installed package.
        state.setdefault("staged", {})[match] = {**carried, "staged_at": time.time()}
    state["removed"].pop(match, None)
    card.save_state(state)
    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()
    return {"id": match, "restored": restored,
            "version": entry.get("version") if entry else None,
            "recorded": entry is not None}


def _delete_trash_folder(card: Card, rel: str) -> tuple[int, int]:
    """Delete one trash folder: the bytes it held, and the files that would not go.

    `rmtree(ignore_errors=True)` reports nothing, and an exFAT card on a Mac can refuse
    one file (an open handle, a `._` sidecar) while every other one goes. A folder half
    deleted with its record cleared is files nobody can see, so the survivor count comes
    back to the caller and the record is its decision.
    """
    if not rel:
        return 0, 0
    root = card.root / rel
    if not root.is_dir():
        return 0, 0
    freed = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    shutil.rmtree(root, ignore_errors=True)
    left = 0
    if root.exists():
        # Files, which is what the message counts; a folder left holding only empty
        # directories still counts as one thing that would not go.
        left = sum(1 for p in root.rglob("*") if p.is_file()) or 1
    return freed, left


def delete_trashed(card: Card, key: str) -> dict:
    """Delete one row of the trash for good, by the folder `mpcpm trash` prints.

    A package can sit in the trash twice: Remove leaves a tombstone, and an update of
    an adopted package leaves the folder it came from beside it. An id therefore names
    two rows or none, so the key is the trash folder, matched the way `restore` matches
    an id: the whole folder, or its own name, or its tail. One row at a time, because
    `empty-trash --all` stays the only bulk irreversible step.
    """
    rows = trashed(card)
    key = (key or "").strip().rstrip("/")
    match = [r for r in rows
             if r["trash"] == key
             or (r["trash"] or "").rsplit("/", 1)[-1] == key
             or (r["trash"] or "").endswith("-" + key)
             or (r["trash"] or "").endswith("-" + key + "-old")]
    if not match:
        raise InstallError(f"nothing in the trash called '{key}'")
    if len(match) > 1:
        raise InstallError("that names more than one thing in the trash: "
                           + ", ".join(r["trash"] for r in match)
                           + ". Name the whole folder")
    row = match[0]
    state = card.state()
    freed, left = _delete_trash_folder(card, row["trash"])
    if left:
        # Some of it would not go, so the record has to stay: a cleared row leaves
        # files on the card that nothing lists. The row keeps its place, with the size
        # it actually still holds.
        remaining = sum(p.stat().st_size for p in (card.root / row["trash"]).rglob("*")
                        if p.is_file()) if (card.root / row["trash"]).exists() else 0
        if row.get("kind") == "superseded":
            for item in state.get("retired") or []:
                if item.get("trash") == row["trash"]:
                    item["bytes"] = remaining
        else:
            tomb = (state.get("removed") or {}).get(row["id"])
            if tomb is not None:
                tomb["bytes"] = remaining
        card.save_state(state)
        raise InstallError(
            f"{left} files under {row['trash']} would not delete, so the row stays in the "
            f"trash ({remaining / 1e6:.1f} MB left). Something on the card may be holding "
            f"them open; try again, or delete the folder yourself")
    if row.get("kind") == "superseded":
        state["retired"] = [i for i in state.get("retired") or []
                            if (i.get("trash") or "") != row["trash"]]
        # The install record keeps its own copy of that entry, and a record pointing at
        # a folder nobody can see is the drift this tool exists to prevent.
        entry = (state.get("installed") or {}).get(row["id"]) or {}
        if (entry.get("retired") or {}).get("trash") == row["trash"]:
            entry["retired"] = None
    else:
        tomb = (state.get("removed") or {}).get(row["id"])
        if tomb is not None:
            # The record stays: the package is still removed from this card, it just
            # has nothing left in the trash to put back.
            tomb["trash"] = None
            tomb.pop("entry", None)
    card.save_state(state)
    return {"deleted": row["id"], "kind": row.get("kind") or "removed",
            "trash": row["trash"], "bytes": freed}


def empty_trash(card: Card, older_than_days: float | None = None,
                everything: bool = False) -> dict:
    """Delete what is in the trash. Without arguments nothing older is required."""
    cutoff = None
    if older_than_days is not None:
        cutoff = time.time() - older_than_days * 86400
    state = card.state()
    purged, kept, freed, failed = [], [], 0, []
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
            got, left = _delete_trash_folder(card, rel)
            freed += got
            if left:
                # The tombstone keeps pointing at the folder: clearing it would leave
                # files on the card with nothing listing them.
                failed.append({"id": rid, "trash": rel, "left": left})
                continue
        tomb["trash"] = None
        tomb.pop("entry", None)
        purged.append(rid)

    retired_kept = []
    for item in state.get("retired") or []:
        rel = item.get("trash")
        root = card.root / rel if rel else None
        if not rel or not root.is_dir():
            continue
        if not everything and (cutoff is None or (item.get("at") or 0) > cutoff):
            retired_kept.append(item)
            continue
        got, left = _delete_trash_folder(card, rel)
        freed += got
        if left:
            failed.append({"id": item.get("id"), "trash": rel, "left": left})
            retired_kept.append(item)
            continue
        entry = (state.get("installed") or {}).get(item.get("id")) or {}
        if (entry.get("retired") or {}).get("trash") == rel:
            entry["retired"] = None
        purged.append(f"{item.get('id')} (old folder)")
    if state.get("retired") is not None:
        state["retired"] = retired_kept
    card.save_state(state)
    return {"purged": purged, "kept": kept, "bytes": freed, "failed": failed}

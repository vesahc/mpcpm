"""Read-only card check: is this card well formed?

Every finding names what is wrong and the command (or manual step) that clears
it. Nothing here writes to the card and nothing here touches the network: the
inputs are the card's own state file, its files, and the registry.
"""

from __future__ import annotations

from pathlib import Path

from . import install, park, recognise, resolve


def _finding(code: str, text: str, fix: str) -> dict:
    return {"code": code, "text": text, "fix": fix}


def _sidecars(base: Path) -> int:
    if not base.is_dir():
        return 0
    return sum(1 for p in base.rglob(".*")
               if p.is_file() and p.name.startswith("._"))


def findings(card, registry, rows=None, found=None) -> list[dict]:
    """What is wrong with this card, as [{code, text, fix}].

    `rows` and `found` are the readings the caller already has; a caller without
    them (the CLI) gets a registry-only pass over what is installed, so this
    still runs offline.
    """
    out: list[dict] = []
    installed = card.installed
    if found is None:
        found = recognise.scan(card, registry)
    if rows is None:
        rows = [resolve.Row(registry.get(rid), resolve.CURRENT,
                            (entry or {}).get("version"))
                for rid, entry in installed.items() if rid in registry]

    names = {r.recipe.id: r.recipe.name for r in rows}

    # 1. Two packages claiming the same path.
    for owner, other, path in resolve.conflict_pairs(rows, card):
        out.append(_finding(
            "clash",
            resolve._clash_line(owner, other, path),
            f"mpcpm remove {other}"))

    # 2. The SampleBoot trap: the menu's tree is installed and the root entry is
    #    missing, which 1.4 boots past silently.
    launcher = card.detect_launcher()
    if (launcher and launcher in installed
            and str(card.firmware or "").startswith("1.4")
            and not (card.root / "autorun.sh").is_file()):
        name = names.get(launcher) or launcher
        out.append(_finding(
            "root-entry",
            f"{name} is installed but the card root has no autorun.sh; 1.4 boots "
            f"the stock app without it",
            f"mpcpm sync --only {launcher}"))

    # 3. A record that names files the card no longer has.
    for rid, entry in installed.items():
        name = names.get(rid) or rid
        adopted = (entry.get("found") or {}).get("path")
        if adopted and not (card.root / adopted).is_dir():
            out.append(_finding(
                "record-folder-missing",
                f"{name}: the recorded folder {adopted} is not on the card any more",
                f"mpcpm forget {rid}"))
            continue
        files = entry.get("files") or []
        missing = [rel for rel in files if not (card.root / rel).exists()]
        if files and len(missing) == len(files):
            out.append(_finding(
                "record-files-missing",
                f"{name}: none of its {len(files)} recorded files are on the card any more",
                f"mpcpm remove {rid}"))
        elif missing:
            out.append(_finding(
                "record-files-missing",
                f"{name}: {len(missing)} of {len(files)} recorded files are no longer on the card",
                f"mpcpm remove {rid}"))

    # 4. Folders under the menu that nothing in the registry accounts for, and
    #    two folders for one package.
    by_id: dict[str, list[str]] = {}
    for entry in found:
        if entry.status == recognise.UNRECOGNISED:
            out.append(_finding(
                "unrecognised",
                f"folder {entry.path} ({entry.label}) matches no recipe",
                "remove the folder by hand, or add a recipe for it"))
        if entry.id:
            by_id.setdefault(entry.id, []).append(entry.path)
    for rid, paths in by_id.items():
        if len(paths) > 1:
            name = names.get(rid) or rid
            out.append(_finding(
                "duplicate-folder",
                f"{name} has {len(paths)} folders under the menu: {', '.join(paths)}",
                f"mpcpm remove {rid}"))
    for item in card.state().get("retired") or []:
        folder = item.get("path") or ""
        if folder and (card.root / folder).is_dir():
            out.append(_finding(
                "retired-in-menu",
                f"an old {item.get('id')} folder ({folder}) is still in the menu folder",
                "mpcpm empty-trash --all"))

    # 5. Records that contradict the disk.
    for rid, tomb in card.removed.items():
        rel = tomb.get("trash")
        if rel and not (card.root / rel).is_dir():
            name = names.get(rid) or rid
            out.append(_finding(
                "tombstone-trash-gone",
                f"{name}: the removal record points at {rel}, which is gone",
                "mpcpm empty-trash --all"))
    for rid, info in card.parked.items():
        folder = info.get("folder") or ""
        if not folder:
            continue
        hidden = str(Path(folder).with_name("_" + Path(folder).name))
        if not (card.root / hidden).is_dir():
            name = names.get(rid) or rid
            out.append(_finding(
                "parked-folder-missing",
                f"{name}: recorded as parked in {hidden}, which is not on the card",
                f"mpcpm unpark {rid}"))

    # 6. Noise the launcher walks, and the trash it pays for.
    menu = card.menu_dir()
    if menu is None and (card.root / "autorun").is_dir():
        menu = card.root / "autorun"
    if menu is not None:
        count = _sidecars(menu)
        if count:
            out.append(_finding(
                "sidecars",
                f"{count} ._ AppleDouble files under {menu.relative_to(card.root)}; "
                f"the menu walks them",
                "delete the ._ files on a computer, they are Finder copy artefacts"))
    trash = install.trashed(card)
    if trash:
        bytes_ = sum(int(item.get("bytes") or 0) for item in trash)
        out.append(_finding(
            "trash",
            f"the trash holds {len(trash)} folder(s), {bytes_ / 1e6:.1f} MB",
            "mpcpm empty-trash --all"))

    # 7. Installed builds this firmware refuses.
    if registry is not None and card.firmware:
        ready, _ = park.candidates(registry, card, card.firmware)
        for cand in ready:
            out.append(_finding(
                "firmware-refused",
                f"{cand.name} {cand.version or ''} will not start on {card.firmware}"
                .strip(),
                "mpcpm park"))

    return out

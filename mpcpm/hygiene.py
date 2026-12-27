"""Boot-time hygiene: what the menu scan walks, and the cleanups.

Boot time is the launcher's scan of the card, and mpcpm has no flag that makes
it faster. What it can do is count what the scan walks and offer the cleanups
that shrink it: the trash, retired copies, and the `._` AppleDouble sidecars a
Finder copy leaves behind. Nothing here touches a package file.
"""

from __future__ import annotations

from . import install


def _sidecar_files(card) -> list:
    menu = card.menu_dir()
    if menu is None:
        return []
    return sorted(p for p in menu.rglob("*")
                  if p.is_file() and p.name.startswith("._"))


def footprint(card) -> dict:
    """What the menu scan walks, and how much of it is stale."""
    menu = card.menu_dir()
    rel = str(menu.relative_to(card.root)) if menu is not None else ""
    folders = files = hidden = sidecars = 0
    if menu is not None:
        for p in menu.iterdir():
            if p.is_dir():
                folders += 1
                if p.name.startswith(("_", ".")):
                    hidden += 1
        all_files = [p for p in menu.rglob("*") if p.is_file()]
        files = len(all_files)
        sidecars = sum(1 for p in all_files if p.name.startswith("._"))
    trash = install.trashed(card)
    trash_bytes = sum(int(item.get("bytes") or 0) for item in trash)
    retired = sum(1 for item in trash if item.get("kind") == "superseded")
    return {
        "menu": rel,
        "folders": folders,
        "files": files,
        "hidden": hidden,
        "sidecars": sidecars,
        "trash_folders": len(trash),
        "trash_bytes": trash_bytes,
        "retired": retired,
        "stale": sidecars + len(trash),
    }


def line(info: dict) -> str:
    """The one-line report `check` prints and the page shows."""
    if not info.get("menu"):
        return ""
    word = "sidecar" if info["sidecars"] == 1 else "sidecars"
    return (f"menu scans {info['folders']} folders ({info['hidden']} hidden), "
            f"{info['files']} files, {info['stale']} stale "
            f"({info['sidecars']} {word}, {info['trash_folders']} in the trash)")


def remove_sidecars(card, dry_run: bool = False) -> dict:
    """Delete `._` AppleDouble files under the menu directory, and nothing else."""
    freed = 0
    paths = []
    for path in _sidecar_files(card):
        try:
            size = path.stat().st_size
            if not dry_run:
                path.unlink()
        except OSError:
            continue        # a file the card would not give up stays listed by footprint
        freed += size
        paths.append(str(path.relative_to(card.root)))
    return {"removed": len(paths), "bytes": freed, "paths": paths, "dry_run": dry_run}

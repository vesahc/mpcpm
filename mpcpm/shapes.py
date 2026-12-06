"""Recognised archive shapes, and the recipe skeleton each one implies.

Almost every MPC Sample release is one of four layouts. The layout says where
files go; it emphatically does not say whether the build runs, which firmware it
wants, or whether it takes the card's boot slot. So a shape produces a *proposal*
— steps a human still has to agree with — never a verified recipe.

Shapes, from the archives actually seen in the wild:

  autorun-fragment   `autorun/...` alone                mod/OS fragment
  autorun-root       `autorun/` + `autorun.sh`          fragment that boots alone
  app-dir            `Name/` + `autorun.sh`             root app (GRIDZILLA)
  mpselector-firmware `firmware/<id>/...`               MP Selector's layout
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Shape:
    id: str
    title: str
    question: str
    install: list[dict]
    hosted: dict = field(default_factory=dict)

    def as_proposal(self) -> dict:
        out: dict = {"install": self.install}
        if self.hosted:
            out["hosted"] = self.hosted
        return out


def _strip_wrapper(names: list[str]) -> list[str]:
    """Drop one shared top-level directory, so `X/autorun/…` reads as `autorun/…`."""
    tops = {n.split("/", 1)[0] for n in names if n}
    if len(tops) != 1:
        return names
    top = next(iter(tops))
    if not any(n.startswith(top + "/") for n in names):
        return names          # the single top-level entry is a file, not a wrapper
    return [n[len(top) + 1:] for n in names]


def _prefix(names: list[str], target: str) -> str | None:
    """The archive path for `target`, wildcarded when a wrapper sits above it.

    Archives without directory entries have no literal `autorun/` row, so the
    match is on the paths that files live under, not on a directory record.
    """
    if any(n.rstrip("/") == target or n.startswith(target + "/") for n in names):
        return target
    for n in names:
        parts = n.split("/")
        if len(parts) >= 3 and parts[1] == target:
            return "*/" + target
    return None


def classify(names: list[str]) -> Shape | None:
    """Recognise an archive's layout from its entry list."""
    if not names:
        return None
    entries = [n for n in names if not n.endswith("/")] or names
    inner = _strip_wrapper(entries)
    flat = {n.rstrip("/") for n in inner}
    top_dirs = {n.split("/", 1)[0] for n in inner if "/" in n}
    has_autorun = any(n.startswith("autorun/") or n == "autorun" for n in flat)
    root_sh = "autorun.sh" in flat or "*/autorun.sh" in {
        "/".join(n.split("/")[:2]) for n in inner if n.count("/") >= 1}

    if any("/firmware/" in "/" + n or n.startswith("firmware/") for n in flat):
        src = _prefix(inner, "firmware") or "*/firmware"
        return Shape(
            id="mpselector-firmware",
            title="MP Selector firmware folder",
            question="Does this system run under MP Selector, or on its own?",
            install=[{"mode": "tree", "from": src, "to": "firmware/{id}",
                      "claims": ["firmware/{id}"]}],
        )

    if has_autorun and root_sh:
        return Shape(
            id="autorun-root",
            title="autorun/ plus a root autorun.sh",
            question="Card root, or hosted inside a boot menu? It claims the boot slot either way.",
            install=[{"mode": "tree", "from": _prefix(inner, "autorun") or "*/autorun",
                      "to": "autorun", "claims": ["autorun"]},
                     {"mode": "file", "from": "*/autorun.sh", "to": "autorun.sh",
                      "claims": ["autorun.sh"]}],
            hosted=_HOSTED,
        )

    if has_autorun:
        return Shape(
            id="autorun-fragment",
            title="autorun/ only",
            question="A fragment: it can sit at the root or inside a menu.",
            install=[{"mode": "tree", "from": _prefix(inner, "autorun") or "*/autorun",
                      "to": "autorun", "claims": ["autorun"]}],
            hosted=_HOSTED,
        )

    if len(top_dirs) == 1 and root_sh:
        name = next(iter(top_dirs))
        return Shape(
            id="app-dir",
            title="a single app folder plus a root autorun.sh",
            question="A root app: it takes the card's boot slot, so not alongside a menu.",
            install=[{"mode": "tree", "from": "*/" + name, "to": name, "claims": [name]},
                     {"mode": "file", "from": "*/autorun.sh", "to": "autorun.sh",
                      "claims": ["autorun.sh"]}],
        )

    return None


_HOSTED = {
    "sampleboot": {"base": "autorun/mods/{name}", "write": {"sampleboot.txt": "{name} {version}"}},
    "mpselector": {"base": "firmware/{id}"},
}


def describe(names: list[str]) -> str:
    shape = classify(names)
    if shape is None:
        tops = sorted({n.split("/", 1)[0] for n in _strip_wrapper(names)})[:4]
        return "unrecognised layout — top level: " + ", ".join(tops)
    return f"{shape.id} — {shape.title}"


def basename(path: str) -> str:
    return posixpath.basename(path.rstrip("/"))

"""Recognised archive shapes, and the recipe skeleton each one implies.

Almost every MPC Sample release is one of four layouts. The layout says where
files go; it emphatically does not say whether the build runs, which firmware it
wants, or whether it takes the card's boot slot. So a shape produces a *proposal*
- steps a human still has to agree with - never a verified recipe.

Shapes, from the archives actually seen in the wild:

  autorun-fragment   `autorun/...` alone                mod/OS fragment
  autorun-root       `autorun/` + `autorun.sh`          fragment that boots alone
  app-dir            `Name/` + `autorun.sh`             root app (GRIDZILLA)
  mpselector-firmware `firmware/<id>/...`               MP Selector's layout
  stock-plugin       `Plugins/*.clap`                   stock firmware plug-ins
  melodee-plugin     `Melodee/Plugins/<vendor>/...`     plug-ins Melodee loads
  plugin-installer   `install.sh` next to the payload   its own root installer
  card-folder        one folder, nothing that runs      portable layout or pack

The last two shapes exist to say what mpcpm will *not* do: a package that ships
its own installer gets no steps, because copying its files leaves a plug-in the
host app never registered. A shape with no steps is still a real answer, and it
is the honest one.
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
        out: dict = {}
        # A shape with no steps proposes nothing to write: `plugin-installer` is
        # recognised so the page can explain it, not so it can be copied.
        if self.install:
            out["install"] = self.install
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


_PLUGIN_SUFFIXES = (".clap", ".so")
_INSTALLERS = ("install.sh", "uninstall.sh")


def _file_prefix(names: list[str], target: str) -> str:
    """The archive path for a root *file*, wildcarded only when a wrapper sits above it.

    `_prefix` looks for `parts[1] == target` and needs three segments, which is right
    for a directory and wrong for a file: `Wrapper/autorun.sh` has two. Emitting
    `*/autorun.sh` for an archive with no wrapper matches nothing, and the install
    then fails on a package whose layout was read correctly.
    """
    if target in names:
        return target
    if any(n.endswith("/" + target) for n in names):
        return "*/" + target
    return target


_ROOTS = ("Plugins", "Melodee", "autorun", "firmware")


def _plugin_files(names: list[str]) -> dict[str, list[tuple[int, str]]]:
    """Plugin payloads at a known destination, with the wrapper depth before it.

    `Plugins/` and `Melodee/Plugins/` are destinations, not wrappers: a release
    that ships only `Melodee/Plugins/x.clap` must not have `Melodee` stripped off,
    or the copy lands somewhere the app never reads. That is why the deeper
    destination is matched first, and why a wrapper segment may not itself be a
    destination root.
    """
    found: dict[str, list[tuple[int, str]]] = {}
    for n in names:
        if not n.lower().endswith(_PLUGIN_SUFFIXES):
            continue
        parts = n.split("/")
        for folder in ("Melodee/Plugins", "Plugins"):
            want = folder.split("/")
            if parts[:len(want)] == want and len(parts) > len(want):
                depth = 0
            elif (parts[0] not in _ROOTS and parts[1:1 + len(want)] == want
                  and len(parts) > 1 + len(want)):
                depth = 1
            else:
                continue
            found.setdefault(folder, []).append((depth, n))
            break
    return found


def _docs(names: list[str]) -> list[dict]:
    """One tree step per docs folder, claimed on its own so it never collides."""
    steps: dict[str, str] = {}
    for n in sorted(names):
        parts = n.split("/")
        for k in (0, 1):
            if parts[k:k + 1] and parts[k].lower() == "plugindocs" and len(parts) > k + 2:
                steps.setdefault("/".join(parts[k:k + 2]), "/".join(parts[:k + 2]))
    return [{"mode": "tree", "from": raw, "to": folder, "claims": [folder]}
            for folder, raw in steps.items()]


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
            install=[{"mode": "tree", "from": _prefix(names, "autorun") or "*/autorun",
                      "to": "autorun", "claims": ["autorun"]},
                     {"mode": "file", "from": _file_prefix(names, "autorun.sh"),
                      "to": "autorun.sh", "claims": ["autorun.sh"]}],
            hosted=_HOSTED,
        )

    if has_autorun:
        return Shape(
            id="autorun-fragment",
            title="autorun/ only",
            question="A fragment: it can sit at the root or inside a menu.",
            install=[{"mode": "tree", "from": _prefix(names, "autorun") or "*/autorun",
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
                     {"mode": "file", "from": _file_prefix(names, "autorun.sh"),
                      "to": "autorun.sh", "claims": ["autorun.sh"]}],
        )

    # ---- what runs, and what only sits there ------------------------------
    # Everything above takes the boot slot or nests under a menu. What is left
    # is the plug-in class: a payload a host app loads, and no script of its own.
    installer = next((n for n in inner
                      if posixpath.basename(n).lower() in _INSTALLERS), None)
    if installer:
        return Shape(
            id="plugin-installer",
            title="a package that ships its own installer script",
            question=("Its install.sh runs on the device as root, stops MPC and rewrites "
                      "MPC.settings. Copying the files would leave a plug-in the app never "
                      "registered, so there are no steps: recognise it, do not install it."),
            install=[],
        )

    payloads = _plugin_files(names)
    if payloads.get("Plugins"):
        steps = []
        for depth, entry in payloads["Plugins"]:
            dst = "/".join(entry.split("/")[depth:])
            steps.append({"mode": "file", "from": entry, "to": dst, "claims": [dst]})
        return Shape(
            id="stock-plugin",
            title="plug-in binaries for the stock firmware",
            question=("Nothing runs at boot; the firmware loads the .clap itself. The "
                      "publisher's INSTALL notes say to unzip at the card root, so Plugins/ "
                      "goes there. Claims are per file, so two plug-ins share the folder."),
            install=steps + _docs(names),
        )

    if payloads.get("Melodee/Plugins"):
        claims: dict[str, list[str]] = {}
        sources: dict[str, str] = {}
        for depth, entry in payloads["Melodee/Plugins"]:
            parts = entry.split("/")
            vendor = "/".join(parts[depth:depth + 3])
            claims.setdefault(vendor, []).append("/".join(parts[depth:]))
            sources.setdefault(vendor, "/".join(parts[:depth + 3]))
        return Shape(
            id="melodee-plugin",
            title="plug-ins Melodee loads from its own folder",
            question=("No script runs: Melodee reads these from Plugins on the card. The "
                      "copy takes the whole vendor folder, docs included, and claims only "
                      "the payloads, so two Melodee plug-ins coexist."),
            install=[{"mode": "tree", "from": sources[v], "to": v, "claims": claims[v]}
                     for v in sorted(claims)],
        )

    if len(top_dirs) == 1:
        name = next(iter(top_dirs))
        at_root = any(n == name or n.startswith(name + "/") for n in names)
        return Shape(
            id="card-folder",
            title="one folder, nothing that runs",
            question=("Data only: no script and no boot entry, so it cannot change what the "
                      "card does at power-on. The archive does not say where the folder "
                      "belongs, so confirm the destination before promoting the steps."),
            install=[{"mode": "tree", "from": name if at_root else "*/" + name,
                      "to": name, "claims": [name]}],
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
        return "unrecognised layout - top level: " + ", ".join(tops)
    return f"{shape.id} - {shape.title}"


def basename(path: str) -> str:
    return posixpath.basename(path.rstrip("/"))

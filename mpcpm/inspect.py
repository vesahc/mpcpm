"""Read a real archive and propose the install steps a recipe needs.

The point is not to guess perfectly - it is to turn "inspect 122 archives" into
"confirm 122 suggestions", and to say out loud which ones still need a human
decision (a name file, an inplace marker, an extra root folder, a self-removing
installer).
"""

from __future__ import annotations

from collections import Counter

LAUNCHER_NAME_FILES = ("sampleboot.txt", "sampleboot.png")
INPLACE_MARKERS = ("sampleboot.inplace",)
USER_DATA = ("tracker", "songs", "samples", "projects")


def _dirs(names: list[str]) -> set[str]:
    out: set[str] = set()
    for name in names:
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            out.add("/".join(parts[:i]))
    return out


def base_prefix(names: list[str]) -> str:
    """The wrapper directory to strip, if the archive has exactly one."""
    tops = {n.split("/")[0] for n in names if n and not n.startswith("__MACOSX")}
    if len(tops) == 1:
        only = next(iter(tops))
        if any(n.startswith(only + "/") for n in names):
            return only
    # Windows "copy to card" zips often ship the card root as a folder.
    for candidate in ("SD Card Files", "SDCard", "SD Card"):
        if candidate in tops:
            return candidate
    return ""


def suggest(names: list[str]) -> dict:
    """Propose install steps, plus what a human still has to decide."""
    names = [n for n in names if n and not n.startswith("__MACOSX")]
    prefix = base_prefix(names)
    cut = len(prefix) + 1 if prefix else 0
    inner = [n[cut:] for n in names if not prefix or n.startswith(prefix + "/")]
    tops = Counter(n.split("/")[0] for n in inner if n)

    steps: list[dict] = []
    notes: list[str] = []
    src = (prefix + "/") if prefix else ""

    if "autorun.sh" in tops:
        steps.append({"mode": "file", "from": f"{src}autorun.sh",
                      "to": "autorun.sh", "claims": ["autorun.sh"]})
    if "autorun" in tops:
        steps.append({"mode": "tree", "from": f"{src}autorun",
                      "to": "autorun", "claims": ["autorun"]})
    for name in ("WaveGrid", "MPC-Simple", "MPC Simple"):
        if name in tops:
            steps.append({"mode": "tree", "from": f"{src}{name}",
                          "to": name, "claims": [name]})
    for name in USER_DATA:
        if name in tops and name not in {s["to"] for s in steps}:
            steps.append({"mode": "tree", "from": f"{src}{name}", "to": name,
                          "claims": [name], "skip_if_exists": [name]})
            notes.append(f"{name}/ looks like user data - created once, never overwritten")

    if prefix:
        notes.append(f"single wrapper folder '{prefix}' - stripped")
    if not steps:
        notes.append("no autorun/ and no autorun.sh found - this may not be an SD-card "
                     "install at all; check the project's own instructions")
    handled = {s["to"] for s in steps}
    leftovers = [t for t in tops if t not in handled and t != "autorun.sh"]
    if leftovers:
        notes.append("top level also has " + ", ".join(sorted(leftovers))
                     + " - decide whether any of it belongs on the card")

    # Launcher-specific furniture a plain unzip would get wrong.
    if any(n.endswith(LAUNCHER_NAME_FILES) for n in inner):
        notes.append("ships sampleboot.txt/png - under SampleBoot the first line of "
                     "sampleboot.txt is the menu name")
    if any(n.endswith(INPLACE_MARKERS) for n in inner):
        notes.append("ships sampleboot.inplace - required by some builds to run from "
                     "autorun/mods/")
    if "autorun.sh" in tops and "autorun" not in tops:
        notes.append("autorun.sh without autorun/ - probably a self-removing installer, "
                     "so a hosted install will not work")

    return {"prefix": prefix, "steps": steps, "notes": notes,
            "tops": sorted(tops), "count": len(inner)}


def as_yaml_block(steps: list[dict]) -> str:
    lines = ["install:"]
    for step in steps:
        parts = [f"mode: {step['mode']}", f"from: '{step['from']}'",
                 f"to: '{step['to']}'", f"claims: {step['claims']}"]
        if step.get("skip_if_exists"):
            parts.append(f"skip_if_exists: {step['skip_if_exists']}")
        lines.append("  - {" + ", ".join(parts) + "}")
    return "\n".join(lines)

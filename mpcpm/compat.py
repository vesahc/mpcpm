"""Cross-device file compatibility: which software can read files made elsewhere.

The interesting question is not "what runs on my machine" but "can the thing on my
machine open the files I already have". That lives here as hand-checked data with
a citation, separate from install recipes, because it changes on the reader's
release notes rather than on any version number we can poll.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

FAMILIES = {
    "mpc60": "MPC60 / 60 II",
    "mpc3000": "MPC3000",
    "mpc2000": "MPC2000",
    "mpc2000xl": "MPC2000XL",
    "mpc1000": "MPC1000",
    "mpc2500": "MPC2500",
    "mpc4000": "MPC4000",
    "mpc5000": "MPC5000",
    "mpc500": "MPC500",
    "jjos": "JJOS (MPC1000/2500)",
}


class CompatError(Exception):
    pass


@dataclass
class Reader:
    id: str
    name: str
    device: str
    reads: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    source: str = ""
    note: str = ""

    def reads_family(self, family: str) -> bool:
        return family.lower() in {r.lower() for r in self.reads}


def load(path: Path) -> list[Reader]:
    if not path.is_file():
        raise CompatError(f"no compatibility table at {path}")
    raw = yaml.safe_load(path.read_text()) or {}
    readers = []
    for item in raw.get("readers") or []:
        if "id" not in item or "reads" not in item:
            raise CompatError(f"reader entry {item!r} needs id and reads")
        readers.append(Reader(
            id=item["id"],
            name=item.get("name", item["id"]),
            device=item.get("device", "mpc-sample"),
            reads=[str(r) for r in item["reads"]],
            formats=[str(f) for f in item.get("formats") or []],
            writes=[str(w) for w in item.get("writes") or []],
            source=item.get("source", ""),
            note=(item.get("note") or "").strip(),
        ))
    return readers


def query(readers: list[Reader], reads: str | None = None,
          device: str | None = None) -> list[Reader]:
    out = readers
    if device:
        out = [r for r in out if r.device == device]
    if reads:
        family = reads.lower()
        # "jjos" and "mpc2500" are the same files in practice.
        if family == "jjos":
            out = [r for r in out if r.reads_family("mpc2500") or r.reads_family("mpc1000")]
        else:
            out = [r for r in out if r.reads_family(family)]
    return out


def default_path(registry_root: Path) -> Path:
    return registry_root / "compat" / "compat.yaml"

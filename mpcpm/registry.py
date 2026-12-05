"""Registry: loading and validating install recipes."""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

KINDS = {"launcher", "os", "mod", "tool"}
MODES = {"tree", "file"}


class RegistryError(Exception):
    pass


@dataclass
class Step:
    mode: str
    src: str
    dst: str
    claims: list[str] = field(default_factory=list)
    skip_if_exists: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, raw: dict, rid: str) -> "Step":
        if "mode" not in raw or raw["mode"] not in MODES:
            raise RegistryError(f"{rid}: install step needs mode in {sorted(MODES)}")
        for key in ("from", "to"):
            if key not in raw:
                raise RegistryError(f"{rid}: install step needs '{key}'")
        return cls(
            mode=raw["mode"],
            src=raw["from"],
            dst=raw["to"],
            claims=list(raw.get("claims") or []),
            skip_if_exists=list(raw.get("skip_if_exists") or []),
        )


@dataclass
class Recipe:
    id: str
    name: str
    kind: str
    summary: str
    status: str
    repo: str
    asset: str
    sha256_asset: str | None
    firmware: list[str]
    install: list[Step]
    hosted: dict[str, dict] = field(default_factory=dict)
    device_action: str | None = None
    homepage: str | None = None
    notes: str | None = None
    path: Path | None = None

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    @property
    def claims(self) -> set[str]:
        out: set[str] = set()
        for step in self.install:
            out.update(step.claims)
        return out

    def steps_for(self, launcher: str | None) -> list[Step]:
        """Install steps for this card, remapped when a launcher hosts the system.

        Under MP Selector a system is not a root-level takeover: it is a folder
        inside firmware/ owned by the selector. Same archive, different target.
        """
        if not launcher or launcher not in self.hosted:
            return self.install
        base = str(self.hosted[launcher]["base"]).format(id=self.id)
        return [
            Step(
                mode=s.mode,
                src=s.src,
                dst=f"{base}/{s.dst}".rstrip("/"),
                claims=[base],
                skip_if_exists=[f"{base}/{p}" for p in s.skip_if_exists],
            )
            for s in self.install
        ]

    def claims_for(self, launcher: str | None) -> set[str]:
        out: set[str] = set()
        for step in self.steps_for(launcher):
            out.update(step.claims)
        return out


    def matches_firmware(self, firmware: str | None) -> bool:
        if firmware is None:
            return False
        return firmware in self.firmware

    @classmethod
    def load(cls, path: Path) -> "Recipe":
        raw = yaml.safe_load(path.read_text())
        if not isinstance(raw, dict):
            raise RegistryError(f"{path.name}: not a mapping")
        rid = raw.get("id") or path.stem
        missing = [k for k in ("name", "kind", "source", "requires", "install") if k not in raw]
        if missing:
            raise RegistryError(f"{rid}: missing {', '.join(missing)}")
        if raw["kind"] not in KINDS:
            raise RegistryError(f"{rid}: kind must be one of {sorted(KINDS)}")
        source = raw["source"]
        if source.get("type") != "github":
            raise RegistryError(f"{rid}: only github sources are supported for now")
        if "repo" not in source or "asset" not in source:
            raise RegistryError(f"{rid}: source needs repo and asset")
        steps = [Step.parse(s, rid) for s in raw["install"]]
        if not steps:
            raise RegistryError(f"{rid}: no install steps")
        for s in steps:
            if not s.claims:
                raise RegistryError(f"{rid}: step '{s.dst}' declares no claims")
        return cls(
            id=rid,
            name=raw["name"],
            kind=raw["kind"],
            summary=raw.get("summary", ""),
            status=raw.get("status", "draft"),
            repo=source["repo"],
            asset=source["asset"],
            sha256_asset=source.get("sha256_asset"),
            firmware=list(raw["requires"].get("firmware") or []),
            install=steps,
            hosted=raw.get("hosted") or {},
            device_action=raw.get("device_action"),
            homepage=raw.get("homepage"),
            notes=raw.get("notes"),
            path=path,
        )


class Registry:
    def __init__(self, recipes: dict[str, Recipe], root: Path):
        self._recipes = recipes
        self.root = root

    @classmethod
    def load(cls, root: Path | None = None) -> "Registry":
        root = root or default_registry_dir()
        if not root.is_dir():
            raise RegistryError(f"no registry at {root}")
        recipes: dict[str, Recipe] = {}
        for path in sorted(root.glob("*.yaml")):
            recipe = Recipe.load(path)
            if recipe.id in recipes:
                raise RegistryError(f"duplicate recipe id {recipe.id}")
            recipes[recipe.id] = recipe
        return cls(recipes, root)

    def __iter__(self):
        return iter(sorted(self._recipes.values(), key=lambda r: (r.kind, r.name.lower())))

    def __len__(self):
        return len(self._recipes)

    def get(self, rid: str) -> Recipe:
        try:
            return self._recipes[rid]
        except KeyError:
            raise RegistryError(f"unknown recipe '{rid}'") from None

    def path_for(self, rid: str) -> Path:
        return self.root / f"{rid}.yaml"


def default_registry_dir() -> Path:
    env = os.environ.get("MPCPM_REGISTRY")
    if env:
        return Path(env).expanduser()
    # repo checkout: ../registry relative to this package
    here = Path(__file__).resolve().parent
    checkout = here.parent / "registry"
    if checkout.is_dir():
        return checkout
    return Path.home() / ".config" / "mpcpm" / "registry"


def tree_entries(namelist: list[str], pattern: str) -> tuple[str, list[str]]:
    """Resolve a 'tree' source pattern (e.g. '*/autorun') to a prefix + entries.

    Many archives (GRIDZILLA, for one) ship no directory entries at all, so
    candidate directories are derived from file paths, not from 'name/' entries.
    """
    prefixes: set[str] = set()
    for name in namelist:
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            prefixes.add("/".join(parts[:i]))
    candidates = [p for p in prefixes if fnmatch.fnmatch(p, pattern.rstrip("/"))]
    if not candidates:
        raise RegistryError(f"no directory in archive matches '{pattern}'")
    base = min(candidates, key=len)
    prefix = base + "/"
    # An empty directory in the archive is legitimate: create it, copy nothing.
    return prefix, [n for n in namelist if n.startswith(prefix)]


def file_entry(namelist: list[str], pattern: str) -> str:
    hits = [n for n in namelist if fnmatch.fnmatch(n, pattern) and not n.endswith("/")]
    if not hits:
        raise RegistryError(f"no file in archive matches '{pattern}'")
    return min(hits, key=len)

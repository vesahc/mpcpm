"""Registry: loading and validating install recipes."""

from __future__ import annotations

import fnmatch
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .source import compare_versions, version_key

KINDS = {"launcher", "os", "mod", "plugin", "game", "tool", "dev", "guide"}
MODES = {"tree", "file", "text", "touch"}

SERIES_TAIL = "x"


def is_series(text: str | None) -> bool:
    """`1.4.x` is a series key; `1.4.0.8` is a point build."""
    parts = (text or "").split(".")
    return (len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit()
            and parts[2] == SERIES_TAIL)


def series_of(version: str | None) -> str:
    """Which stock line a build belongs to: `1.4.0.8` and `1.4.0` are both `1.4.x`.

    Akai ships point builds and names them in full, but MP Selector speaks one API
    per major line, so compatibility is a series question. The selector offers a
    series, the card records a point build, and the gate answers for both - one
    conversion, next to the dataclass they meet at.
    """
    if not version:
        return ""
    if is_series(version):
        return version
    parts = version.split(".")
    if len(parts) >= 2 and all(p.isdigit() for p in parts[:2]):
        return f"{parts[0]}.{parts[1]}.{SERIES_TAIL}"
    return version


class RegistryError(Exception):
    pass


@dataclass
class Step:
    mode: str
    dst: str
    src: str = ""
    claims: list[str] = field(default_factory=list)
    skip_if_exists: list[str] = field(default_factory=list)
    content: str = ""

    @classmethod
    def parse(cls, raw: dict, rid: str) -> "Step":
        if "mode" not in raw or raw["mode"] not in MODES:
            raise RegistryError(f"{rid}: install step needs mode in {sorted(MODES)}")
        if "to" not in raw:
            raise RegistryError(f"{rid}: install step needs 'to'")
        mode = raw["mode"]
        if mode in ("tree", "file") and "from" not in raw:
            raise RegistryError(f"{rid}: step '{raw['to']}' needs 'from'")
        if mode == "text" and "content" not in raw:
            raise RegistryError(f"{rid}: text step '{raw['to']}' needs 'content'")
        return cls(
            mode=mode,
            src=raw.get("from", ""),
            dst=raw["to"],
            claims=list(raw.get("claims") or []),
            skip_if_exists=list(raw.get("skip_if_exists") or []),
            content=raw.get("content", ""),
        )


@dataclass
class FirmwareReq:
    version: str
    min_release: str | None = None

    def __str__(self) -> str:
        return f"{self.version} (v{self.min_release}+)" if self.min_release else self.version


@dataclass
class Variant:
    """One build of a package, tied to the stock-firmware line it runs on.

    Most packages ship one build for the versions they claim, and `source.asset`
    is that build. Some ship a build per line: MINIMOD publishes `-1.3-` and
    `-1.4-` assets in one release, and MPC 600 S publishes a whole release per
    line, 1.6D being its 1.3 build and 2.1A its 1.4 one. A variant states which
    build belongs to which line, so the resolver can pick the one this card is
    able to run instead of judging every card by the newest release.
    """

    firmware: list[FirmwareReq]
    asset: str = ""
    release: str | None = None
    label: str | None = None
    # Some projects ship a different archive shape per line as well as a different
    # asset: HS Boot's 1.3 zip is a single `autorun/` tree while its 1.4 zip puts
    # `autorun.sh`, `boot/` and `os/` at the archive root. A variant's own `install:`
    # replaces the recipe's steps for that line; absent, the recipe's steps apply.
    steps: list[Step] = field(default_factory=list)

    @property
    def lines(self) -> str:
        return ", ".join(str(req) for req in self.firmware)


def parse_firmware(raw) -> list[FirmwareReq]:
    """Accept a plain list of versions, or per-version minimum releases.

    `1.4.0.8 (v0.8.0+)` is a real requirement: Melodee only supports 1.4.0.8 from
    its own 0.8.0 onwards, so the stock-firmware gate alone is not enough.
    """
    out: list[FirmwareReq] = []
    for item in raw or []:
        if isinstance(item, str):
            out.append(FirmwareReq(item.strip()))
        elif isinstance(item, dict):
            version = item.get("version") or item.get("firmware")
            if not version:
                raise RegistryError(f"firmware entry {item!r} has no version")
            out.append(FirmwareReq(str(version), item.get("min") or item.get("min_release")))
        else:
            raise RegistryError(f"unusable firmware entry {item!r}")
    return out


def parse_variants(raw, rid: str, default_asset: str = "") -> list[Variant]:
    """Read a `variants:` block: one build per firmware line, optionally pinned.

    `asset` falls back to the recipe's own pattern when a variant only pins a
    release, and `release` is optional in the other direction, so the two shapes
    that exist in the wild (one release with several assets, one release per
    line) are the same block.
    """
    out: list[Variant] = []
    for item in raw or []:
        if not isinstance(item, dict):
            raise RegistryError(f"{rid}: variant {item!r} is not a mapping")
        printable = ", ".join(str(v) for v in (item.get("firmware") or [])
                              if not isinstance(v, dict)) or "no firmware"
        firmware = parse_firmware(item.get("firmware"))
        if not firmware:
            raise RegistryError(f"{rid}: variant needs a non-empty 'firmware' list")
        asset = str(item.get("asset") or default_asset or "")
        if not asset:
            raise RegistryError(f"{rid}: variant for {printable} needs an 'asset' pattern")
        release = item.get("release")
        steps: list[Step] = []
        if item.get("install") is not None:
            if not isinstance(item.get("install"), list) or not item.get("install"):
                raise RegistryError(f"{rid}: variant for {printable} needs a non-empty 'install' list")
            steps = [Step.parse(s, rid) for s in item["install"]]
            for step in steps:
                if not step.claims:
                    raise RegistryError(f"{rid}: step '{step.dst}' declares no claims")
        out.append(Variant(
            firmware=firmware,
            asset=asset,
            release=str(release).strip() if release else None,
            label=(str(item["label"]).strip() if item.get("label") else None),
            steps=steps,
        ))
    return out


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
    firmware: list[FirmwareReq]
    install: list[Step]
    hosted: dict[str, dict] = field(default_factory=dict)
    # A package that ships a different build per firmware line. Empty for the
    # usual case, where `source.asset` is the only build.
    variants: list[Variant] = field(default_factory=list)
    device_action: str | None = None
    # The other half of the same idea, for when a package comes off. `paths` is what
    # belongs to it on the card beyond the recorded files (an installer that writes
    # into its own folder after boot), and `device` is the half that lives on the
    # MPC. `remove` and `purge` both read this block.
    uninstall_paths: list[str] = field(default_factory=list)
    uninstall_device: str | None = None
    homepage: str | None = None
    notes: str | None = None
    # How to see it working, in one or two imperative lines. A stock-app mod draws
    # nothing until you are on the screen it patches, and "it didn't work" turned
    # out twice to mean "I was on the wrong screen", so the recipe carries the answer.
    usage: str | None = None
    # Anything with consequences, in the same voice as a warning. The page gives
    # these the caution treatment rather than another explanatory paragraph.
    hazards: list[str] = field(default_factory=list)
    # The archive shape `mpcpm classify` recognised, if it has been run. A layout
    # is a fact about the file list; it is not a claim that the build works.
    layout: str | None = None
    # Hardware evidence someone else published: [{by, firmware, note, url}]. It is
    # not `verified` - it says a system works, not that our install steps match the
    # archive - so it is shown as a separate, attributed claim.
    tested: list = field(default_factory=list)
    path: Path | None = None
    # What it runs *inside*, not what it runs on: a CLAP plug-in needs Melodee,
    # a Knob FX needs the stock app, an OS needs nothing but the card.
    hosts: list[str] = field(default_factory=list)
    # Topics from the catalogue (synth, sequencer, drum-machine…), not a taxonomy
    # this tool invents.
    tags: list[str] = field(default_factory=list)
    # Per-launcher compatibility quoted from the catalogue: launcher → {status,
    # versions, notes}. Claims made by the launcher's own docs, not by us.
    compat: dict = field(default_factory=dict)
    # Which hardware family. JJOS-era MPCs are a different family entirely.
    devices: list[str] = field(default_factory=lambda: ["mpc-sample"])
    runs_on: list[str] = field(default_factory=lambda: ["device"])
    price: str | None = None
    catalog_id: str | None = None
    # Hardware variants that cannot be detected from a card - a screen upgrade,
    # a RAM board. Recorded so the answer to "which build for my machine" is data.
    hardware: list[str] = field(default_factory=list)
    # No repo, but a page that changes when a new build lands.
    watch_url: str | None = None
    watch_pattern: str | None = None
    known_version: str | None = None
    # What a launcher's menu can call this package. SampleBoot shows the first
    # line of a folder's `sampleboot.txt`, which is often not the recipe name
    # ("SampQOL 0.3.0" for "SampQOL OS"), so recognition matches on these rather
    # than on a guess at how names are abbreviated.
    names: list[str] = field(default_factory=list)

    @property
    def menu_names(self) -> list[str]:
        """Every name a launcher's menu may show for this package."""
        return self.names or [self.name]

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    @property
    def is_reference(self) -> bool:
        return self.status == "reference"

    @property
    def device(self) -> str:
        return self.devices[0] if self.devices else "mpc-sample"

    @property
    def paid(self) -> bool:
        return (self.price or "").lower() in ("paid", "pay-what-you-want", "pwyw")

    @property
    def card_installable(self) -> bool:
        return "device" in self.runs_on

    @property
    def claims(self) -> set[str]:
        out: set[str] = set()
        for step in self.install:
            out.update(step.claims)
        return out

    @property
    def teardown_paths(self) -> list[str]:
        """Card paths the recipe says belong to the package beyond its record.

        Only what `uninstall:` names, never derived from `install:`. A tree step's
        destination folder can hold the user's own files (MPCTRACKER's `tracker/`,
        anything dropped into a folder beside a system), so `remove` may only take
        extras a recipe points at explicitly.
        """
        return [p.strip("/") for p in self.uninstall_paths if p.strip("/")]

    @property
    def install_destinations(self) -> list[str]:
        """Every path `install:` writes, which is all `purge` has to go on when a
        card carries a package with no record of it."""
        out: list[str] = []
        for step in self.install + [s for v in self.variants for s in v.steps]:
            path = step.dst.strip("/") or step.dst
            if step.mode != "touch" and path not in out:
                out.append(path)
        return out

    # ---- firmware gate ------------------------------------------------
    @property
    def firmware_claims(self) -> list[FirmwareReq]:
        """Every line this package has a build for.

        With `variants:` that is the union of their firmware lists, and it is
        what the gate and every reason line read: a 1.4-only build must not
        claim to cover a 1.3 card just because a sibling variant does.
        """
        if not self.variants:
            return self.firmware
        out: list[FirmwareReq] = []
        for variant in self.variants:
            out.extend(variant.firmware)
        return out

    def variant_for(self, firmware: str | None) -> Variant | None:
        """The variant this card can run: an exact point build first, then its line.

        Same two steps as `requirement_for`, for the same reason: a recipe may
        name one point build (`1.4.0.8`) while a card inside that line is on
        another, and refusing those would refuse cards nobody reported failing.
        """
        if not self.variants or not firmware:
            return None
        exact = next((v for v in self.variants
                      if any(req.version == firmware for req in v.firmware)), None)
        if exact is not None:
            return exact
        line = firmware if is_series(firmware) else series_of(firmware)
        for variant in self.variants:
            if any(series_of(req.version) == line for req in variant.firmware):
                return variant
        return None

    def asset_for(self, firmware: str | None) -> str:
        """Which asset pattern this card's build lives in."""
        variant = self.variant_for(firmware)
        return (variant.asset if variant else "") or self.asset

    def release_pin_for(self, firmware: str | None) -> str | None:
        """The tag this card's build was published as, when it is not the newest."""
        variant = self.variant_for(firmware)
        return variant.release if variant else None

    def variant_label_for(self, firmware: str | None) -> str | None:
        variant = self.variant_for(firmware)
        return variant.label if variant else None

    @property
    def pinned_tags(self) -> list[str]:
        """Every release tag the variants name, for warming the cache."""
        return sorted({v.release for v in self.variants if v.release})

    def requirement_for(self, firmware: str) -> FirmwareReq | None:
        """The requirement a build is judged against.

        An exact match wins, because that entry may carry its own minimum release.
        Everything else is answered by its **line** (1.4.x, 1.3.x): a card inside
        the family a recipe was written for is never refused, however its point
        build compares. Only a different line is a refusal, which is the one thing
        nobody has reported working. The reasoning is recorded in "Why the gate
        reads a line, not a build" in docs/recipes.md.
        """
        exact = next((r for r in self.firmware_claims if r.version == firmware), None)
        if exact is not None:
            return exact
        line = firmware if is_series(firmware) else series_of(firmware)
        same = [r for r in self.firmware_claims if series_of(r.version) == line]
        return max(same, key=lambda r: version_key(r.version)) if same else None

    def check_firmware(self, firmware: str | None,
                       release_version: str | None = None,
                       on_card: bool = True) -> tuple[bool, str]:
        """Does this build run on `firmware`?

        `on_card=False` is the read-only preview (`--firmware`): the firmware
        being asked about is not the one the card records, and a refusal must not
        report it as if it were.
        """
        if firmware is None:
            return False, "card firmware unknown - run 'mpcpm card init --firmware X'"
        req = self.requirement_for(firmware)
        if req is None:
            where = f"card is on {firmware}" if on_card else f"asked about {firmware}"
            if not self.firmware_claims:
                # A project that states nothing is not the same as one that states a
                # version we dislike, and "built for nothing" read like a bug.
                return False, f"no stock firmware stated for this release; {where}"
            allowed = ", ".join(str(r) for r in self.firmware_claims)
            return False, f"built for {allowed}; {where}"
        if req.min_release and release_version and compare_versions(
                release_version, req.min_release) < 0:
            return False, (f"needs {self.id} {req.min_release}+ on firmware {firmware};"
                           f" latest release is {release_version}")
        return True, ""

    def matches_firmware(self, firmware: str | None, release_version: str | None = None) -> bool:
        return self.check_firmware(firmware, release_version)[0]

    # ---- install layout ----------------------------------------------
    def steps_for(self, launcher: str | None, firmware: str | None = None) -> list[Step]:
        """Install steps for this card, remapped when a launcher hosts the system.

        Under MP Selector a system is not a root takeover: it is a folder inside
        firmware/ owned by the selector. Under SampleBoot it is a folder in
        autorun/mods/ that additionally needs a name file for the menu entry.

        `firmware` picks the steps of the variant whose own `install:` replaces the
        recipe's for that line, when the archive itself has a different shape per
        line. Without a firmware, or when the variant declares none, the recipe's
        own steps apply.
        """
        own = self.install
        if firmware:
            variant = self.variant_for(firmware)
            if variant is not None and variant.steps:
                own = variant.steps
        if not launcher or launcher not in self.hosted:
            return own

        spec = self.hosted[launcher]
        base = str(spec["base"]).format(id=self.id, name=self.name)
        # A bare `autorun/` OS (MPC 600 S) has to sit with its files at the
        # menu folder's root, because SampleBoot reads `<dir>/autorun.json`.
        # `flatten` drops the tree's own destination and puts its contents in
        # `base` instead of under `base/<dst>`.
        flatten = bool(spec.get("flatten"))
        steps = [
            Step(
                mode=s.mode,
                src=s.src,
                dst=(base if flatten and s.mode == "tree"
                     else f"{base}/{s.dst}".rstrip("/")),
                claims=[base],
                skip_if_exists=[f"{base}/{p}" for p in s.skip_if_exists],
                content=s.content,
            )
            for s in own
        ]
        for rel, template in (spec.get("write") or {}).items():
            steps.append(Step(mode="text", dst=f"{base}/{rel}", claims=[base],
                              content=str(template)))
        if spec.get("inplace"):
            steps.append(Step(mode="touch", dst=f"{base}/sampleboot.inplace", claims=[base]))
        return steps

    # One boot slot per card. The device runs the card's boot entry, and that
    # entry is either `autorun.sh` or `autorun/` depending on firmware - as far
    # as two packages are concerned it is the same thing. Without this a launcher
    # and a root-installing OS both install cleanly and then fight over what runs
    # at power-on, which is silent and looks like a broken card.
    BOOT_SLOT = frozenset({"autorun", "autorun.sh"})

    def claims_for(self, launcher: str | None = None, firmware: str | None = None) -> set[str]:
        # Without a firmware on the table (a report block, a lock file for a card
        # with no firmware set), union every line's steps so a shape that only one
        # line uses is not silently left out of the claims.
        if firmware is None and any(v.steps for v in self.variants):
            steps: list[Step] = []
            for variant in self.variants:
                first = variant.firmware[0].version if variant.firmware else None
                steps.extend(self.steps_for(launcher, first))
        else:
            steps = self.steps_for(launcher, firmware)
        out: set[str] = set()
        for step in steps:
            out.update(step.claims)
        if out & self.BOOT_SLOT:
            out.add("@boot")
        return out

    @property
    def hosts_on(self) -> list[str]:
        return sorted(self.hosted)

    # ---- loading ------------------------------------------------------
    @classmethod
    def load(cls, path: Path) -> "Recipe":
        raw = yaml.safe_load(path.read_text())
        if not isinstance(raw, dict):
            raise RegistryError(f"{path.name}: not a mapping")
        rid = raw.get("id") or path.stem
        missing = [k for k in ("name", "kind", "source", "requires") if k not in raw]
        if missing:
            raise RegistryError(f"{rid}: missing {', '.join(missing)}")
        if raw["kind"] not in KINDS:
            raise RegistryError(f"{rid}: kind must be one of {sorted(KINDS)}")
        source = raw.get("source") or {"type": "manual"}
        stype = source.get("type")
        if stype not in ("github", "manual"):
            raise RegistryError(f"{rid}: source type must be github or manual")
        if stype == "github" and ("repo" not in source or "asset" not in source):
            raise RegistryError(f"{rid}: github source needs repo and asset")

        status = raw.get("status", "draft")
        steps = [Step.parse(s, rid) for s in raw.get("install") or []]
        if not steps and status == "verified":
            raise RegistryError(f"{rid}: verified recipes need at least one install step")
        for s in steps:
            if not s.claims:
                raise RegistryError(f"{rid}: step '{s.dst}' declares no claims")

        raw_watch = raw.get("watch")
        watch_url: str | None = None
        watch_pattern: str | None = None
        if isinstance(raw_watch, dict):
            watch_url = str(raw_watch.get("url") or "") or None
            watch_pattern = str(raw_watch.get("pattern") or "") or None
        elif isinstance(raw_watch, str):
            watch_url = raw_watch or None

        raw_uninstall = raw.get("uninstall") or {}
        uninstall_paths: list[str] = []
        uninstall_device: str | None = None
        if isinstance(raw_uninstall, dict):
            uninstall_paths = [str(p) for p in raw_uninstall.get("paths") or []]
            device = raw_uninstall.get("device")
            uninstall_device = str(device).strip() if device else None

        return cls(
            id=rid,
            name=raw["name"],
            kind=raw["kind"],
            summary=raw.get("summary", ""),
            status=status,
            repo=source.get("repo", ""),
            asset=source.get("asset", ""),
            sha256_asset=source.get("sha256_asset"),
            firmware=parse_firmware((raw["requires"] or {}).get("firmware")),
            install=steps,
            hosted=raw.get("hosted") or {},
            variants=parse_variants(raw.get("variants"), rid, source.get("asset", "")),
            device_action=raw.get("device_action"),
            uninstall_paths=uninstall_paths,
            uninstall_device=uninstall_device,
            homepage=raw.get("homepage"),
            notes=raw.get("notes"),
            usage=(str(raw["usage"]).strip() if raw.get("usage") else None),
            hazards=([str(raw["hazards"])] if isinstance(raw.get("hazards"), str)
                     else [str(h).strip() for h in raw.get("hazards") or [] if str(h).strip()]),
            layout=raw.get("layout"),
            tested=raw.get("tested") or [],
            path=path,
            hosts=[str(h) for h in raw.get("hosts") or []],
            tags=[str(t) for t in raw.get("tags") or []],
            compat=raw.get("compat") or {},
            devices=([str(raw["device"])] if isinstance(raw.get("device"), str)
                     else [str(d) for d in raw.get("device") or ["mpc-sample"]]),
            runs_on=[str(r) for r in raw.get("runs_on") or ["device"]],
            price=(str(raw["price"]) if raw.get("price") is not None else None),
            catalog_id=raw.get("catalog_id"),
            hardware=[str(h) for h in (raw["requires"] or {}).get("hardware") or []],
            watch_url=watch_url,
            watch_pattern=watch_pattern,
            known_version=(str(raw["version"]) if raw.get("version") is not None else None),
            names=[str(n) for n in raw.get("names") or []],
        )


def _generated(path: Path, root: Path) -> bool:
    """True for a file under a `drafts*` directory, which `import` rewrites."""
    return any(part.startswith("drafts") for part in path.relative_to(root).parts[:-1])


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
        sources: dict[str, Path] = {}
        for path in sorted(root.rglob("*.yaml")):
            # compat/ holds reference tables, not install recipes.
            if "compat" in path.relative_to(root).parts[:-1]:
                continue
            recipe = Recipe.load(path)
            if recipe.id in recipes:
                # A generated draft under drafts*/ shadows the recipe that was
                # promoted out of it. The recipe wins: the draft is gitignored,
                # regenerated by `import`, and the same id twice used to stop the
                # whole registry from loading, so promoting any draft broke every
                # command for anyone who had already imported the catalogue.
                if _generated(path, root) and not _generated(sources[recipe.id], root):
                    continue
                if _generated(sources[recipe.id], root) and not _generated(path, root):
                    recipes[recipe.id] = recipe
                    sources[recipe.id] = path
                    continue
                raise RegistryError(f"duplicate recipe id {recipe.id} ({path.name})")
            recipes[recipe.id] = recipe
            sources[recipe.id] = path
        return cls(recipes, root)

    def __iter__(self):
        return iter(sorted(self._recipes.values(), key=lambda r: (r.kind, r.name.lower())))

    def __len__(self) -> int:
        return len(self._recipes)

    def __contains__(self, rid: str) -> bool:
        return rid in self._recipes

    def get(self, rid: str) -> Recipe:
        try:
            return self._recipes[rid]
        except KeyError:
            raise RegistryError(f"unknown recipe '{rid}'") from None

    def path_for(self, rid: str) -> Path:
        return self.root / f"{rid}.yaml"

    def drafts(self) -> list[Recipe]:
        return [r for r in self if not r.verified]


def default_registry_dir() -> Path:
    env = os.environ.get("MPCPM_REGISTRY")
    if env:
        return Path(env).expanduser()
    checkout = checkout_registry_dir()
    if checkout is not None:
        return checkout
    user = user_registry_dir()
    if not user.exists():
        # A wheel install has no checkout to read, so the recipes it shipped with
        # are copied out once. Without this a fresh install answered `mpcpm recipes`
        # with the imported drafts and nothing installable.
        shipped = shipped_registry_dir()
        if shipped is not None:
            seed_registry(shipped, user)
    return user


def checkout_registry_dir() -> Path | None:
    """The recipe directory beside a source checkout, when this is one."""
    here = Path(__file__).resolve().parent
    checkout = here.parent / "registry"
    return checkout if checkout.is_dir() else None


def user_registry_dir() -> Path:
    """Where an installed mpcpm keeps recipes it may write to, and does."""
    return Path.home() / ".config" / "mpcpm" / "registry"


def shipped_registry_dir() -> Path | None:
    """The recipes the installed wheel carries, if there are any.

    `pyproject.toml` ships `registry/*.yaml` and `registry/compat/` as data files
    under `share/mpcpm/`, which is a sibling of the interpreter the wheel was
    installed into. A checkout has no such directory and does not need one.
    """
    share = Path(sys.prefix) / "share" / "mpcpm" / "registry"
    return share if share.is_dir() else None


def seed_registry(source: Path, target: Path) -> bool:
    """Copy the shipped recipes into the user's registry, once.

    Never overwrites: an existing directory is the user's, and `mpcpm import` and
    hand-written recipes live in it. The copy is staged beside it and renamed into
    place, so a failure part way through leaves no half-populated registry that a
    later run would then refuse to fill.
    """
    if target.exists():
        return False
    stage = target.parent / f".{target.name}.seed-{os.getpid()}"
    try:
        shutil.rmtree(stage, ignore_errors=True)
        for path in sorted(source.rglob("*")):
            rel = path.relative_to(source)
            if path.is_dir():
                (stage / rel).mkdir(parents=True, exist_ok=True)
            else:
                (stage / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, stage / rel)
        stage.rename(target)
    except OSError:
        shutil.rmtree(stage, ignore_errors=True)
        return False
    return True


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

"""Import draft recipes from the samplemods.com community catalog.

The catalog (github.com/2wenty2wo/samplemods) already knows, for 128 projects,
the repo, the stock firmwares each one supports, and the minimum release that
gained that support. It does not know what the archive looks like inside - that
is the part a human has to verify - so everything imported lands as a draft with
no install steps.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml

CATALOG_REPO = "2wenty2wo/samplemods"
KIND_BY_DIR = {
    "apps": "os",
    "mods": "mod",
    "games": "game",
    "plugins": "plugin",
    "knob-fx": "plugin",
    "tools": "tool",
    "dev": "dev",
    "guides": "guide",
}
_FW = re.compile(r"^([0-9][0-9.]*?)\s*(?:\(\s*(?:v)?([0-9][0-9.]*)\+\s*\))?$")


class CatalogError(Exception):
    pass


@dataclass
class Entry:
    id: str
    name: str
    kind: str
    repo: str
    firmware: list[dict] = field(default_factory=list)
    description: str = ""
    website: str = ""
    tags: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    runs_on: list[str] = field(default_factory=list)
    price: str | None = None
    devices: list[str] = field(default_factory=list)
    # Repo-less projects can still publish a page worth polling.
    watch: str | None = None
    version: str | None = None


def parse_firmware_string(text: str) -> list[dict]:
    """'1.3.0.12, 1.4.0.8 (v0.8.0+)' → [{version: 1.3.0.12}, {version: 1.4.0.8, min: 0.8.0}]"""
    out: list[dict] = []
    for chunk in re.split(r",|\bor\b", str(text or "")):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = _FW.match(chunk)
        if not m:
            continue
        version, minimum = m.group(1).rstrip("."), m.group(2)
        out.append({"version": version, "min": minimum} if minimum else {"version": version})
    return out


def clone_catalog(dest: Path) -> Path:
    if (dest / "data").is_dir():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", f"https://github.com/{CATALOG_REPO}.git", str(dest)],
            check=True, capture_output=True, timeout=180,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        raise CatalogError(f"could not clone {CATALOG_REPO}: {exc}") from None
    return dest


def load_catalog(root: Path) -> list[Entry]:
    data = root / "data"
    if not data.is_dir():
        raise CatalogError(f"{root} does not look like a samplemods checkout (no data/)")
    entries: list[Entry] = []
    for path in sorted(data.glob("*/*/*.yaml")):
        bucket = path.parts[-3]
        if bucket not in KIND_BY_DIR:
            continue
        raw = yaml.safe_load(path.read_text()) or {}
        repo = raw.get("repo")
        if repo and "/" not in str(repo):
            repo = None
        kind = KIND_BY_DIR[bucket]
        tags = [str(t) for t in raw.get("tags") or []]
        if kind == "tool" and {"boot-menu", "launcher"} & set(tags):
            kind = "launcher"
        entries.append(Entry(
            id=path.parent.name,
            name=raw.get("name") or path.parent.name,
            kind=kind,
            repo=str(repo or ""),
            firmware=parse_firmware_string(raw.get("firmware") or ""),
            description=(raw.get("description") or "").strip().replace("\n", " "),
            website=raw.get("website") or "",
            tags=tags,
            hosts=([str(h) for h in raw.get("hosts") or []]
                   or (["stock"] if bucket == "knob-fx" else [])),
            runs_on=[str(r) for r in raw.get("runs_on") or ["device"]],
            price=(str(raw["price"]) if raw.get("price") is not None else None),
            watch=(str(raw["watch"]) if raw.get("watch") else None),
            version=(str(raw["version"]) if raw.get("version") is not None else None),
        ))
    return entries


HOST_BASES = {"sampleboot": "autorun/mods/{name}", "mpselector": "firmware/{id}"}


def load_compat(root: Path) -> dict[str, dict]:
    """The catalogue's per-launcher compatibility table: launcher → {slug: entry}."""
    path = root / "data" / "compat.json"
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {launcher: body.get("entries") or {}
            for launcher, body in raw.items() if isinstance(body, dict)}


# The catalogue is a list of what goes on a card. This tool is the thing reading it,
# and since samplemods.com lists mpcpm itself, importing would otherwise write a draft
# recipe for mpcpm whose only asset pattern matches nothing it publishes.
SELF_REPO = "vesahc/mpcpm"


def to_recipe(entry: Entry, compat: dict | None = None) -> dict:
    firmware = entry.firmware or []
    doc = {
        "id": entry.id,
        "name": entry.name,
        "kind": entry.kind,
        "status": "draft",
        "summary": entry.description[:160] or f"{entry.name} for the MPC Sample.",
        "catalog": f"https://samplemods.com ({CATALOG_REPO})",
        "catalog_id": entry.id,
        "device": entry.devices or ["mpc-sample"],
        "runs_on": entry.runs_on or ["device"],
        "source": ({"type": "github", "repo": entry.repo, "asset": r"\.zip$"}
                   if entry.repo else {"type": "manual"}),
        "requires": {"firmware": firmware} if firmware else {"firmware": []},
        "notes": (
            "Imported from the samplemods catalogue. Firmware and repo come from the "
            "catalogue; the archive layout has not been inspected, so there are no "
            "install steps and this cannot be installed until someone verifies them "
            "(see registry/*.yaml for the shape)."
            + ("" if entry.repo else " No public releases: get it from the maker's page.")
        ),
    }
    if entry.hosts:
        doc["hosts"] = entry.hosts
    if entry.tags:
        doc["tags"] = entry.tags
    if entry.price:
        doc["price"] = entry.price
    if entry.watch:
        # WordPress download endpoints return a timestamp field; read it directly
        # so the display is a date rather than a content hash.
        if "wp-json" in entry.watch and "modified_gmt" in entry.watch:
            doc["watch"] = {"url": entry.watch, "pattern": r'"modified_gmt":"([^"]+)"'}
        else:
            doc["watch"] = entry.watch
    if entry.version:
        doc["version"] = entry.version
    if entry.website:
        doc["homepage"] = entry.website

    # Per-launcher compatibility, quoted from the catalogue, plus the hosting block
    # it implies - so a promoted draft does not have to rediscover this.
    if compat:
        per_launcher = {name: table[entry.id]
                        for name, table in compat.items() if entry.id in table}
        if per_launcher:
            doc["compat"] = {
                name: {"status": body.get("status"),
                       "versions": body.get("versions"),
                       "checked_by": body.get("checked_by"),
                       "notes": (body.get("notes") or "")[:240]}
                for name, body in per_launcher.items()
            }
            hosted: dict[str, dict] = {}
            for name, body in per_launcher.items():
                if not str(body.get("status", "")).lower().startswith("work"):
                    continue
                if name not in HOST_BASES or entry.kind == "launcher":
                    continue
                block: dict = {"base": HOST_BASES[name]}
                notes = (body.get("notes") or "").lower()
                # "0.1.0 needs sampleboot.inplace; 0.1.1 doesn't" must not set it.
                if ("inplace" in notes and "doesn't" not in notes
                        and "does not" not in notes):
                    block["inplace"] = True
                if name == "sampleboot":
                    block["write"] = {"sampleboot.txt": "{name} {version}"}
                hosted[name] = block
            if hosted:
                doc["hosted"] = hosted
    return doc


def import_samples(registry, out: Path | None = None, device: str | None = None,
                   force: bool = False, only: str | None = None,
                   catalog_root: Path | None = None, progress=None,
                   skip_local: bool = True) -> dict:
    """Clone/refresh the samplemods catalogue and write its drafts into a registry.

    Shared by `mpcpm import` and the web UI's Import button, so both paths write
    the same files with the same rules about what a verified recipe owns.
    """
    source_root = (Path(catalog_root).expanduser() if catalog_root
                   else clone_catalog(_cache() / "samplemods"))
    entries = load_catalog(source_root)
    compat = load_compat(source_root)
    out = Path(out) if out else Path(registry.root) / "drafts"
    if device:
        entries = [e for e in entries if device in (e.devices or ["mpc-sample"])]
    claimed = {r.id for r in registry if r.verified}
    claimed |= {r.catalog_id for r in registry if r.verified and r.catalog_id}
    result = write_drafts(
        entries,
        out,
        only={x.strip() for x in (only or "").split(",") if x.strip()} or None,
        force=force,
        existing_ids=claimed,
        compat=compat,
        progress=progress,
        skip_local=skip_local,
    )
    result["source"] = str(source_root)
    result["out"] = str(out)
    result["with_repo"] = len([e for e in entries if e.repo])
    return result


def _cache() -> Path:
    from .source import CACHE

    return CACHE


def write_drafts(entries: list[Entry], out_dir: Path, only: set[str] | None = None,
                 force: bool = False, existing_ids: set[str] | None = None,
                 existing_repos: set[str] | None = None,
                 compat: dict | None = None, progress=None,
                 skip_local: bool = True) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    existing_ids = existing_ids or set()
    existing_repos = set(existing_repos or set())
    written, kept, no_repo, local, myself = [], [], [], [], []
    for entry in entries:
        if only and entry.id not in only:
            continue
        if entry.repo == SELF_REPO:
            myself.append(entry.id)
            continue
        if entry.id in existing_ids:
            # A verified (or hand-written) recipe always wins over the catalogue.
            kept.append(entry.id)
            continue
        if entry.repo and entry.repo in existing_repos:
            # Same project under another slug: the other source owns it.
            kept.append(entry.id)
            continue
        target = out_dir / f"{entry.id}.yaml"
        if target.exists() and not force:
            kept.append(entry.id)
            continue
        if skip_local and target.exists():
            try:
                prior = yaml.safe_load(target.read_text()) or {}
            except yaml.YAMLError:
                prior = {}
            if (prior.get("install") or prior.get("layout") or prior.get("proposed")
                    or prior.get("tested") or prior.get("status") == "verified"):
                local.append(entry.id)
                kept.append(entry.id)
                continue
        doc = to_recipe(entry, compat)
        # Re-importing refreshes catalogue metadata but must not throw away work a
        # human did on this file: install steps, a verified status, hand notes.
        if target.exists():
            try:
                old = yaml.safe_load(target.read_text()) or {}
            except yaml.YAMLError:
                old = {}
            if old.get("install"):
                doc["install"] = old["install"]
            if old.get("status") == "verified":
                doc["status"] = "verified"
            if old.get("notes") and old.get("install"):
                doc["notes"] = (str(doc.get("notes") or "").rstrip()
                                + "\n" + str(old["notes"]).rstrip())
            # A classified layout and its proposal are work someone did; a
            # catalogue refresh has no business deleting them.
            if old.get("layout"):
                doc["layout"] = old["layout"]
            if old.get("proposed"):
                doc["proposed"] = old["proposed"]
            if old.get("tested"):
                doc["tested"] = old["tested"]
        target.write_text(yaml.safe_dump(doc, sort_keys=False,
                                         width=100, allow_unicode=True))
        written.append(entry.id)
        if entry.repo:
            existing_repos.add(entry.repo)
        if progress:
            # Live count for the page: a clone plus 138 files is otherwise a
            # progress bar that sits still.
            progress(len(written), entry.id)
    return {"written": written, "skipped_existing": kept, "no_repo": no_repo,
            "skipped_local": local, "skipped_self": myself, "total": len(entries)}


# ---------------------------------------------------------------- runmpc.com
# runmpc publishes its whole catalogue as JSON at /data/items.json. It covers
# every MPC family, not just the Sample, and carries device ids, install style,
# firmware and cost - so it works as a second, independent source.
RUNMPC_KINDS = {
    "app": "os",
    "mod": "mod",
    "plugin": "plugin",
    "boot": "launcher",
    "game": "game",
    "dev-library": "dev",
    "research": "dev",
    "guide": "guide",
}


def github_repo(url: str) -> str:
    """`https://github.com/owner/repo` -> `owner/repo`; empty for anything else.

    Parse the host instead of looking for "github.com/" inside the string. A
    catalogue entry whose link is `https://evil.example/github.com/o/r` would
    otherwise be attributed to github.com/o/r, and every release, star and
    checksum lookup would follow it there.
    """
    text = (url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    try:
        parts_url = urlsplit(text)
        host = (parts_url.hostname or "").lower()
    except ValueError:
        return ""
    if host not in ("github.com", "www.github.com"):
        return ""
    parts = [p for p in parts_url.path.split("/") if p]
    if len(parts) < 2:
        return ""
    owner, name = parts[0], parts[1]
    if name.endswith(".git"):
        name = name[:-4]
    return f"{owner}/{name}" if owner and name else ""


def load_runmpc(path: Path) -> list[Entry]:
    raw = json.loads(Path(path).read_text())
    items = raw if isinstance(raw, list) else (raw.get("items") or [])
    out: list[Entry] = []
    for item in items:
        category = item.get("category") or ""
        if category not in RUNMPC_KINDS:
            continue
        links = item.get("links") or {}
        home = str(links.get("home") or links.get("repo") or "")
        repo = github_repo(home)
        cost = str(item.get("cost") or "").lower()
        installs = [str(i) for i in item.get("install") or []]
        out.append(Entry(
            id=item["slug"],
            name=item.get("name") or item["slug"],
            kind=RUNMPC_KINDS[category],
            repo=repo,
            firmware=parse_firmware_string(item.get("firmware") or ""),
            description=(item.get("summary") or "").strip().replace("\n", " "),
            website=home,
            tags=[category],
            runs_on=["device"],
            price=("paid" if cost in ("paid", "some-paid") else None),
            devices=[str(d) for d in item.get("devices") or []],
            # "plugin-folder" means it loads into the stock app's plug-in host.
            hosts=(["stock"] if "plugin-folder" in installs else []),
        ))
    return out

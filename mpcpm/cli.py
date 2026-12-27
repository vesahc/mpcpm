"""Command line: check, plan, sync, lock, card."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import (__version__, catalog, compat, emulate, hygiene, inspect, install, inventory,
               park, pins, recognise, resolve, shapes, stock)
from .card import Card, CardError, find_mounted_cards
from .registry import Recipe, Registry, RegistryError
from .source import (CACHE, GitHub, SourceError, TOKEN_FILE, compare_versions, download,
                     peek_namelist, sha256_file, watch_token)

TTY = sys.stdout.isatty()


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


DIM = "2"
BOLD = "1"
RED = "31"
GREEN = "32"
YELLOW = "33"
CYAN = "36"

STATE_STYLE = {
    resolve.CURRENT: (GREEN, "current"),
    resolve.UPDATE: (YELLOW, "update"),
    resolve.FOUND: (CYAN, "found"),
    resolve.NEW: (CYAN, "new"),
    resolve.HELD: (DIM, "held"),
    resolve.REVIEW: (DIM, "review"),
    resolve.REMOVED: (DIM, "removed"),
    resolve.UNKNOWN: (DIM, "?"),
    resolve.ERROR: (RED, "error"),
}


def pick_card(args) -> Card:
    target = args.card or os.environ.get("MPCPM_CARD")
    if not target:
        found = find_mounted_cards()
        if len(found) == 1:
            target = found[0]
        elif len(found) > 1:
            raise CardError("several cards look mounted: " + ", ".join(map(str, found)))
        else:
            raise CardError("no card given and none found mounted (use --card /path/to/card)")
    return Card(Path(target))


# ---------------------------------------------------------------- rendering
def _age(seconds: float) -> str:
    """How long ago a value was read, in the units a person would use."""
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 48 * 3600:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def render(rows: list[resolve.Row], card: Card, registry: Registry) -> None:
    width = max([len(r.recipe.name) for r in rows] + [20])
    print()
    print(c(f"  {card.root}", BOLD))
    fw = card.firmware or c("unset", YELLOW)
    fw_src = card.firmware_source
    fw_note = f" (read from {fw_src})" if fw_src and fw_src != "recorded" else ""
    launcher = card.detect_launcher() or c("none", DIM)
    print(c(f"  firmware {fw}{fw_note}   launcher {launcher}   "
            f"registry {len(registry)} recipes", DIM))
    print()

    order = {resolve.UPDATE: 0, resolve.FOUND: 1, resolve.NEW: 2, resolve.CURRENT: 3,
             resolve.ERROR: 4, resolve.REMOVED: 5, resolve.HELD: 5,
             resolve.REVIEW: 6, resolve.UNKNOWN: 7}
    for row in sorted(rows, key=lambda r: (order.get(r.state, 9), r.recipe.name.lower())):
        code, label = STATE_STYLE.get(row.state, (DIM, row.state))
        name = row.recipe.name.ljust(width)
        if row.state in (resolve.HELD, resolve.REVIEW):
            name = c(name, DIM)
        ver = ""
        if row.installed and row.latest and row.state == resolve.UPDATE:
            ver = f"{row.installed} → {row.latest}"
        elif row.state == resolve.NEW:
            ver = row.latest or ""
        elif row.state == resolve.FOUND:
            # What is on the card is the only version this row can claim; showing
            # the latest release here would read as if it were installed.
            ver = row.installed or "?"
        else:
            ver = row.installed or (row.latest or "")
        ver = ver.ljust(20)
        paid = c(" $", YELLOW) if row.recipe.paid else ""
        # Provenance is a fact about what is on the card, so it rides on the row
        # rather than in a footnote: "installed" must not imply "verified".
        note = ""
        if row.state == resolve.FOUND:
            note = ""
        elif row.installed and row.checksum == "none":
            note = c("  · no published checksum", DIM)
        elif row.installed and row.checksum is None:
            note = c("  · checksum unrecorded", DIM)
        if row.hint:
            note += c(f"  · {row.hint}", DIM)
        # A version is only as fresh as the last read: the release cache outlives the
        # request that filled it, so past a day say when it was read.
        if row.cached_at and time.time() - row.cached_at > 24 * 3600:
            note += c(f"  · release read {_age(time.time() - row.cached_at)}", DIM)
        if row.watch_read_at and time.time() - row.watch_read_at > 24 * 3600:
            note += c(f"  · page read {_age(time.time() - row.watch_read_at)}", DIM)
        # A pinned line is judged against its own tag, so say so: "up to date" on
        # a pin that trails upstream would be the wrong sentence.
        pin = resolve.pin_summary(row.recipe, row.pin_behind)
        if pin:
            note += c(f"  · {pin}", YELLOW if row.pin_behind else DIM)
        reason = row.reason if len(row.reason) <= 96 else row.reason[:93].rstrip() + "…"
        print(f"  {name}{paid}  {c(label.ljust(8), code)} {ver} {c(reason, DIM)}{note}")
    print()

    updates = sum(1 for r in rows if r.actionable and not r.clash)
    held = sum(1 for r in rows if r.state in (resolve.HELD, resolve.REVIEW) or r.clash)
    found = sum(1 for r in rows if r.state == resolve.FOUND)
    tail = f" · {found} on the card without a record" if found else ""
    if updates:
        print(f"  {c(str(updates), BOLD)} ready · {held} held · nothing removed "
              f"without --force{tail}")
    elif held:
        print(f"  everything installable is current · {held} held back{tail}")
    else:
        print(f"  everything is current{tail}")
    print()


# ---------------------------------------------------------------- commands
def suggest_firmware(registry, card) -> tuple[str | None, str]:
    """Best effort when no firmware is recorded: what do installed packages imply?

    The card carries no stock-version stamp (the only such tables live in the
    launchers and are read on the device), so this is inference, not detection.
    """
    present = set(card.installed)
    launcher = card.detect_launcher()
    if launcher:
        present.add(launcher)
    candidates: set[str] = set()
    for rid in present:
        if rid in registry:
            versions = [f.version for f in registry.get(rid).firmware]
            if len(versions) == 1:
                candidates.add(versions[0])
    if len(candidates) == 1:
        version = candidates.pop()
        return version, f"everything installed only runs on {version}"
    return None, ""


def self_update(github=None) -> str:
    """The newest published mpcpm when it is newer than this one, else "".

    A tool that says your card's packages are out of date should say the same about
    itself, and it already knows how to ask: this is the same release lookup, cached,
    for the one repo it is allowed to know by name.
    """
    github = github or GitHub()
    try:
        release = github.latest_release(catalog.SELF_REPO)
    except SourceError:
        return ""
    try:
        return release.version if compare_versions(release.version, __version__) > 0 else ""
    except Exception:  # noqa: BLE001 - an unorderable tag is not an update
        return ""


def cmd_check(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    target = getattr(args, "firmware", None)
    github = GitHub()
    rows = resolve.evaluate_all(registry, card, github, target)
    # What a launcher left on the card that mpcpm has no record of. Done after
    # resolving so a package that is already there stops reading as installable.
    found = recognise.scan(card, registry)
    rows = recognise.mark(rows, found)
    rows = resolve.annotate_reinstalls(rows, card)
    if target and target != card.firmware:
        print(c(f"  preview: gates answered for {target} - the card stays on "
                f"{card.firmware or 'no firmware'}, nothing written", DIM))
    hidden = 0
    if not args.all:
        keep = []
        for row in rows:
            if (not row.recipe.verified and not row.installed
                    and row.state != resolve.FOUND and not row.recipe.watch_url):
                hidden += 1
                continue
            keep.append(row)
        rows = keep
    # Surface a clash on the row that would cause it, before anything is written.
    for row in rows:
        if row.actionable:
            mine = [pair for pair in resolve.conflict_pairs(rows, card, {row.recipe.id})
                    if row.recipe.id in (pair[0], pair[1])]
            if mine:
                row.reason += " (blocks install: " + resolve._clash_line(*mine[0]) + ")"
                row.clash = True
    if args.json:
        print(json.dumps([{
            "id": r.recipe.id, "name": r.recipe.name, "state": r.state,
            "installed": r.installed, "latest": r.latest, "reason": r.reason,
            "checksum": r.checksum,
        } for r in rows], indent=2))
        return 0
    render(rows, card, registry)
    if card.firmware is None:
        guess, why = suggest_firmware(registry, card)
        if guess:
            print(c(f"  firmware not recorded - {why}; if that is right: "
                    f"'mpcpm --card {card.root} card set-firmware {guess}'", YELLOW))
    unknown = [e for e in found if e.status == recognise.UNRECOGNISED]
    if unknown:
        names = ", ".join(e.path.split("/")[-1] for e in unknown)
        print(c(f"  on the card but in no recipe: {names}", YELLOW))
        print(c("  mpcpm can see them and will not touch them; managing one needs a "
                "recipe with its release and install steps", DIM))
    if hidden:
        print(c(f"  {hidden} draft/reference recipe(s) not shown; 'mpcpm recipes --drafts' "
                f"lists them", DIM))
    for problem in resolve.conflicts(rows, card):
        print(c(f"  clash: {problem}", RED))
    info = hygiene.footprint(card)
    if info["menu"]:
        text = "  " + hygiene.line(info)
        print(c(text, YELLOW if info["stale"] else DIM))
        if info["stale"]:
            print(c("  'mpcpm tidy' deletes the ._ sidecars; 'mpcpm empty-trash --all' "
                    "clears the trash", DIM))
    newest = self_update(github)
    if newest:
        print(c(f"  mpcpm {__version__} is installed, {newest} is out: "
                f"'pip install -U mpcpm' (or the wheel on the releases page)", YELLOW))
    if any(r.state == resolve.ERROR for r in rows):
        return 2
    return 0


def _select(rows: list[resolve.Row], only: str | None,
            updates_only: bool = False, new_only: bool = False) -> list[resolve.Row]:
    if only:
        wanted = {x.strip() for x in only.split(",") if x.strip()}
        known = {r.recipe.id for r in rows} | {r.recipe.name.lower() for r in rows}
        unknown = wanted - known
        if unknown:
            raise RegistryError("unknown recipe(s): " + ", ".join(sorted(unknown)))
        return [r for r in rows if r.recipe.id in wanted]
    selected = [r for r in rows if r.actionable]
    if updates_only:
        selected = [r for r in selected if r.installed]
    if new_only:
        selected = [r for r in selected if not r.installed]
    return selected


def cmd_tidy(args) -> int:
    """Shrink what the menu scan walks: ._ sidecars, and optionally the trash."""
    card = pick_card(args)
    out = hygiene.remove_sidecars(card, dry_run=args.dry_run)
    if out["removed"]:
        verb = "would delete" if args.dry_run else "deleted"
        print(f"  {verb} {out['removed']} ._ file(s), {out['bytes'] / 1000:.1f} kB")
    else:
        print("  no ._ files under the menu folder")
    if args.all:
        if args.dry_run:
            info = hygiene.footprint(card)
            print(f"  would clear {info['trash_folders']} trash folder(s), "
                  f"{info['trash_bytes'] / 1e6:.1f} MB")
        else:
            result = install.empty_trash(card, everything=True)
            if result["purged"]:
                print(f"  deleted {', '.join(result['purged'])} - "
                      f"freed {result['bytes'] / 1e6:.1f} MB")
            for miss in result.get("failed") or []:
                print(c(f"  {miss['left']} files under {miss['trash']} would not delete",
                        YELLOW))
    info = hygiene.footprint(card)
    if info["menu"]:
        print("  " + hygiene.line(info))
        print(c("  these are the only levers: boot time is the launcher's scan of the "
                "card, and the stock boot before any card code runs is firmware's own",
                DIM))
    return 0


def cmd_plan(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    github = GitHub()
    target = getattr(args, "firmware", None)
    rows = resolve.evaluate_all(registry, card, github, target)
    selected = _select(rows, args.only)
    if target and target != card.firmware:
        print(c(f"  preview: gates answered for {target} - the card stays on "
                f"{card.firmware or 'no firmware'}, nothing written", DIM))

    # On a bare card every system appears to collide with every menu, because a
    # standalone system only nests once a menu owns the root. Seven "clash" lines
    # for a normal first run is noise; the real constraint is "pick a menu first".
    # Once a menu is installed the claims are already nested, so the pairwise
    # check is accurate and is left alone.
    launcher = card.detect_launcher()
    root_owners = [r.recipe for r in selected
                   if any(p in ("autorun", "autorun.sh")
                          for p in r.recipe.claims_for(launcher, card.firmware))]
    if launcher is None and len(root_owners) > 1:
        menus = sorted(rec.name for rec in root_owners if rec.kind == "launcher")
        others = sorted(rec.name for rec in root_owners if rec.kind != "launcher")
        # SampleBoot wins the suggestion: it falls back to stock if a system fails.
        suggest = next((rec.id for rec in root_owners if rec.id == "sampleboot"),
                       next((rec.id for rec in root_owners if rec.kind == "launcher"),
                            root_owners[0].id))
        print(c(f"  {len(root_owners)} of these want the card root - a boot menu owns it,"
                f" everything else nests under it", RED))
        if menus:
            print(c(f"  menus: {', '.join(menus)}  ·  standalone: {', '.join(others) or 'none'}", DIM))
        print(c(f"  install one first: mpcpm sync --card {card.root} --only {suggest}", DIM))
        problems = [p for p in resolve.conflicts(rows, card, {r.recipe.id for r in selected})
                    if "'autorun'" not in p and "'autorun.sh'" not in p
                    and "boot slot" not in p]
    else:
        problems = resolve.conflicts(rows, card, {r.recipe.id for r in selected})
    for problem in problems:
        print(c(f"  clash: {problem}", RED))
    if not selected:
        print("  nothing to do")
        return 0
    for row in selected:
        release = resolve.release_for(row, github)
        asset = github.pick_asset(release, row.asset or row.recipe.asset)
        expect = github.published_sha256(release, row.recipe.sha256_asset, asset)
        print(f"\n  {c(row.recipe.name, BOLD)} {row.recipe.id} {release.version}"
              f"  ({asset.name}, {asset.size / 1e6:.1f} MB)"
              f"{'  sha256 published' if expect else c('  sha256 unpinned', YELLOW)}")
        if row.recipe.device_action:
            print(c(f"  on the MPC: {row.recipe.device_action}", CYAN))
    return 0


def firmware_override(row, allowed: bool) -> tuple[str | None, str | None]:
    """(reason to record, refusal) for a row the firmware gate held.

    Naming an id is not consent: without the flag the refusal is the answer. With it,
    the gate's own words are recorded on the install entry, so nothing later reads as
    a normal install of a build that was never claimed for this card.
    """
    if not row.not_compatible:
        return None, None
    return (row.reason, None) if allowed else (None, row.reason)


def install_row(row, card, github, dry_run: bool = False,
                forced: str | None = None) -> dict:
    """Download, verify and install one resolved row. Used by the CLI and the UI.

    `forced` carries the gate's own refusal when the caller overrode a firmware
    mismatch. It is recorded on the install entry, so the card says afterwards that
    this build went on outside its claim rather than looking like a normal install.
    """
    recipe = row.recipe
    release = resolve.release_for(row, github)
    asset = github.pick_asset(release, row.asset or recipe.asset)
    expect = github.published_sha256(release, recipe.sha256_asset, asset)
    result = {
        "id": recipe.id,
        "name": recipe.name,
        "version": release.version,
        "asset": asset.name,
        "size": asset.size,
        "sha256": None,
        "published_sha256": expect,
        "checksum_source": "upstream" if expect else "none",
        "added": 0,
        "replaced": 0,
        "files": 0,
        "ok": True,
        "message": "",
        "device_action": recipe.device_action,
    }
    if dry_run:
        result["message"] = "dry run"
        return result
    path, digest = download(asset, expect)
    changes = install.plan(recipe, path, card, release.version)
    result["added"] = sum(1 for c in changes if c.action == "add")
    result["replaced"] = sum(1 for c in changes if c.action == "replace")
    # Provenance, not just the hash: nobody countersigned the bytes when the
    # release publishes no checksum, and the card should say so afterwards.
    source = "upstream" if expect else "none"
    entry = install.apply(recipe, path, digest, card, release.version,
                          source_url=asset.url, checksum_source=source)
    if forced:
        state = card.state()
        state.setdefault("installed", {}).get(recipe.id, {})["forced"] = forced
        card.save_state(state)
        entry = {**entry, "forced": forced}
    result["sha256"] = digest
    result["checksum_source"] = source
    result["files"] = len(entry["files"])
    # An adopted package can have been living under a name of its own, which the
    # recipe does not write to, so the install retired that folder to the trash.
    result["retired"] = entry.get("retired")
    return result


def cmd_sync(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    github = GitHub()
    rows = resolve.evaluate_all(registry, card, github)
    selected = _select(rows, args.only, args.updates, args.new)

    if not selected:
        print("  nothing to do")
        return 0
    updates = sum(1 for r in selected if r.installed)
    fresh = len(selected) - updates
    if not args.only:
        print(f"  {updates} update(s), {fresh} new - "
              f"{'updates only' if args.updates else 'new only' if args.new else 'both'}")

    # A boot menu owns the card root, and everything else only nests under it once
    # it is installed. So menus go first and each item is judged against the card
    # as it will be at that moment - a batch of "menu + the system it hosts" is the
    # normal first run, not a conflict. Genuine clashes (a second menu, a root OS
    # next to a menu) still stop the batch.
    planned_launcher = card.detect_launcher()
    selected = sorted(selected, key=lambda r: (r.recipe.kind != "launcher",
                                               [x.recipe.id for x in selected].index(r.recipe.id)))
    problems, accepted = [], set()
    for row in selected:
        if row.recipe.kind == "launcher" and not row.installed:
            planned_launcher = row.recipe.id
        # Judged with what this batch already accepted: a menu and a root OS each
        # look fine alone and are impossible together.
        found = resolve.conflicts(rows, card, accepted | {row.recipe.id},
                                  launcher=planned_launcher)
        problems.extend(p for p in found if p not in problems)
        if not found:
            accepted.add(row.recipe.id)
    if problems:
        for problem in problems:
            print(c(f"  clash: {problem}", RED))
        print(c("  refusing to write a card into an impossible state", RED))
        return 3

    if not args.yes and not args.dry_run:
        names = ", ".join(r.recipe.name for r in selected)
        try:
            answer = input(f"  install {names} to {card.root}? [y/N] ")
        except EOFError:
            # Piped or scripted with no tty: silence is not consent, and a
            # traceback is not an answer.
            print(c("  no answer and no --yes - nothing was installed", DIM))
            return 1
        if answer.strip().lower() not in ("y", "yes"):
            print("  cancelled")
            return 1

    failures = 0
    for row in selected:
        recipe = row.recipe
        try:
            print(f"\n  {c(recipe.name, BOLD)}")
            # Naming an id is not consent to install a build the gate refused: the
            # whole point of the firmware gate is that this build will not start.
            # The override is explicit and it is recorded on the card, so the row
            # afterwards says it was installed outside its claim.
            forced, refusal = firmware_override(row, getattr(args, "force_firmware", False))
            if refusal:
                failures += 1
                print(c(f"  refused: {refusal}", RED))
                print(c(f"  nothing for the card: re-run with --force-firmware to install "
                        f"it anyway and record that you did", DIM))
                continue
            # A parked build sits behind `_` in the menu folder. An install writes the
            # claimed paths, so the folder has to come back first or the card keeps
            # the hidden copy and gains a live one beside it.
            if row.recipe.id in card.parked and not args.dry_run:
                park.unpark(card, [row.recipe.id])
            result = install_row(row, card, github, dry_run=args.dry_run, forced=forced)
            if args.dry_run:
                print(c(f"  would install {result['asset']} "
                        f"({result['size'] / 1e6:.1f} MB)", DIM))
                if forced:
                    print(c(f"  outside its claim: {forced} (--force-firmware)", YELLOW))
                continue
            print(f"  {result['version']} - {result['asset']}")
            if forced:
                print(c(f"  installed outside its claim: {forced}", YELLOW))
            print(c(f"  sha256 {result['sha256']}", DIM))
            print(f"  {result['added']} added, {result['replaced']} replaced → "
                  f"{result['files']} files"
                  f"  {c('previous version kept in .mpcpm/backup', DIM)}")
            if result.get("retired"):
                print(c(f"  moved {result['retired']['path']}/ to the card's trash: the "
                        f"adopted folder was named differently from where this recipe "
                        f"writes. 'mpcpm restore {result['id']}' puts it back", YELLOW))
            if result["device_action"]:
                print(c(f"  on the MPC: {result['device_action']}", CYAN))
            if recipe.usage:
                print(c(f"  to see it: {' '.join(recipe.usage.split())}", CYAN))
            for hazard in recipe.hazards:
                print(c(f"  careful: {' '.join(hazard.split())}", YELLOW))
        except (SourceError, install.InstallError) as exc:
            failures += 1
            print(c(f"  failed: {exc}", RED))

    print()
    if failures:
        print(c(f"  {failures} package(s) failed", RED))
        return 2
    return 0


def cmd_lock(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    state = card.state()
    packages = {}
    for rid, entry in sorted(state.get("installed", {}).items()):
        recipe = registry.get(rid) if rid in {r.id for r in registry} else None
        packages[rid] = {
            "version": entry["version"],
            "sha256": entry["sha256"],
            "repo": recipe.repo if recipe else None,
            "asset": recipe.asset_for(card.firmware) if recipe else None,
            "firmware": [str(f) for f in recipe.firmware_claims] if recipe else [],
            "claims": sorted(recipe.claims_for(card.detect_launcher(), card.firmware)) if recipe else [],
            "installed_at": datetime.fromtimestamp(entry["installed_at"]).isoformat(timespec="seconds"),
        }
    lock = {
        "generator": f"mpcpm {__version__}",
        "card": {"name": card.root.name, "firmware": card.firmware,
                 "launcher": card.detect_launcher()},
        "packages": packages,
    }
    out = Path(args.out) if args.out else card.root / "mpcpm.lock.json"
    out.write_text(json.dumps(lock, indent=2) + "\n")
    print(f"  wrote {out} ({len(packages)} package(s))")
    return 0


def cmd_remove(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    recipe = registry.get(args.id)
    if args.forget:
        state = card.state()
        had = state.setdefault("removed", {}).pop(recipe.id, None)
        card.save_state(state)
        print(f"  forgot the removal record for {recipe.name}" if had
              else f"  no removal record for {recipe.name}")
        if recipe.id not in card.installed:
            return 0
    stranded = install.stranded_by_removing(card, recipe)
    entry = install.uninstall(recipe, card, trash=not args.purge)
    print(f"  removed {recipe.name} {entry['version']} ({len(entry['files'])} files)")
    for keep in entry.get("kept") or []:
        print(c(f"  kept {keep['path']}: {keep['by']} installed it after this one, so it "
                f"stays", DIM))
    if stranded:
        print(c(f"  still on the card but will not boot now: {', '.join(stranded)} - "
                f"reinstall them under a launcher", YELLOW))
    if recipe.uninstall_device:
        print(c("  on the MPC: " + " ".join(recipe.uninstall_device.split()), YELLOW))
    if args.purge:
        print(c("  deleted outright (--purge)", DIM))
    else:
        print(c(f"  kept in .mpcpm/trash/ - 'mpcpm restore {recipe.id}' undoes this, "
                f"'mpcpm empty-trash --all' deletes for good", DIM))
    return 0


def cmd_purge(args) -> int:
    """Take a package's own files off a card that has no record of it."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    recipe = registry.get(args.id)
    if not recipe.install:
        raise RegistryError(
            f"{recipe.id} has no install steps, so there is nothing it can claim on a card"
        )

    result = install.purge(recipe, card, trash=not args.delete)
    if not result["moved"]:
        print(f"  nothing on this card that {recipe.name} claims")
    else:
        print(f"  moved {len(result['moved'])} files {recipe.name} put on this card")
    for skip in result["skipped"]:
        print(c(f"  kept {skip['path']}: {skip['why']}", DIM))
    if result["trash"]:
        print(c(f"  kept in {result['trash']}/ - 'mpcpm restore {recipe.id}' puts it back, "
                f"'mpcpm empty-trash --all' deletes for good", DIM))
    elif result["moved"]:
        print(c("  deleted outright (--delete)", DIM))
    if recipe.uninstall_device and result["moved"]:
        print(c("  on the MPC: " + " ".join(recipe.uninstall_device.split()), YELLOW))
    return 0


def cmd_card(args) -> int:
    card = pick_card(args)
    if args.action == "init":
        state = card.init(args.firmware, force=args.force)
        print(f"  initialised {card.root} (firmware {state['firmware'] or 'unset'})")
        print(c("  back up your card before any operation in this app. .mpcpm/backup "
                "covers only the files mpcpm replaces.", DIM))
    elif args.action == "set-firmware":
        value = args.firmware.strip()
        fresh = not card.state().get("created")
        card.record_firmware(value)
        if fresh:
            print(f"  initialised {card.root} (firmware {value})")
        else:
            print(f"  firmware recorded as {value}")
    else:
        state = card.state()
        registry = Registry.load(Path(args.registry) if args.registry else None)
        found = recognise.scan(card, registry)
        print(json.dumps({
            "path": str(card.root),
            "firmware": card.firmware,
            "firmware_source": card.firmware_source,
            "launcher": card.detect_launcher(),
            "installed": {k: v["version"] for k, v in state.get("installed", {}).items()},
            "found": [entry.as_dict() for entry in found],
        }, indent=2))
    return 0


def cmd_adopt(args) -> int:
    """Record what a launcher already put on the card, so mpcpm can track it."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    found = recognise.scan(card, registry)
    wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
    by_id = {entry.id: entry for entry in found if entry.id}
    unknown = wanted - set(by_id)
    if unknown:
        raise RegistryError("not on this card: " + ", ".join(sorted(unknown)))
    stamp, stamp_source = card.firmware, card.firmware_source
    if not args.dry_run and card.firmware_recorded is None and stamp:
        # The card says what it is running and nobody has recorded it. Adopting is
        # the moment the card starts being managed, so record the firmware too.
        card.record_firmware(stamp)
        print(f"  firmware {stamp} recorded (read from {stamp_source})")
    for rid in sorted(wanted):
        entry = by_id[rid]
        if entry.status == recognise.MANAGED:
            print(c(f"  {entry.recipe.name}: already in this card's record", DIM))
            continue
        if not entry.adoptable:
            print(c(f"  {entry.recipe.name}: {entry.reason or entry.status}", YELLOW))
            continue
        left = recognise.data_left_alone(entry, card)
        if args.dry_run:
            print(f"  would record {entry.recipe.name} {entry.version or '(no version)'} "
                  f"at {entry.path}")
        else:
            record = recognise.adopt(entry, card)
            count = len(record["files"])
            print(f"  recorded {entry.recipe.name} {record['version']} "
                  f"({count} file{'' if count == 1 else 's'} at {entry.path})")
            print(c("  adopted, not installed: the archive was never seen, so there is "
                    "no checksum to check and 'check' shows 'checksum unrecorded'", DIM))
        for item in left:
            print(c(f"  {item['path']} is not claimed: {item['why']}", DIM))
    return 0


def cmd_forget(args) -> int:
    """Drop an adopted record without touching a single file on the card.

    Adopt's undo. It refuses anything adopt did not write: a record for a real
    install is the only thing `remove` has to go on, and dropping it would leave
    files nobody can name.
    """
    card = pick_card(args)
    wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
    state = card.state()
    installed = state.get("installed", {})
    removed = state.get("removed", {}) or {}
    dropped, refused, dropped_removed = [], [], []
    for rid in sorted(wanted):
        entry = installed.get(rid)
        if entry is not None:
            if not entry.get("found"):
                refused.append((rid, "installed by mpcpm, not adopted; 'remove' takes its "
                                     "files, and dropping the record would leave them unnamed"))
            else:
                dropped.append(rid)
            continue
        tomb = removed.get(rid)
        if tomb is None:
            refused.append((rid, "no record on this card"))
            continue
        rel = tomb.get("trash")
        if rel and (card.root / rel).is_dir():
            refused.append((rid, "its trash copy is still on the card - Restore or "
                                 "Delete it first"))
            continue
        dropped_removed.append(rid)
    for rid, why in refused:
        print(c(f"  {rid}: {why}", YELLOW))
    if args.dry_run:
        for rid in dropped:
            print(f"  would forget {rid} (the files stay where they are)")
        for rid in dropped_removed:
            print(f"  would forget the removal record for {rid} (nothing is on the card)")
        return 0
    for rid in dropped:
        installed.pop(rid, None)
        print(f"  forgot {rid}; its files are exactly as they were")
    for rid in dropped_removed:
        removed.pop(rid, None)
        print(f"  forgot the removal record for {rid}; it is no longer listed as removed")
    if dropped or dropped_removed:
        card.save_state(state)
    return 0


def cmd_import(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    if args.runmpc:
        source_root = Path(args.runmpc).expanduser()
        entries = catalog.load_runmpc(source_root)
        compat: dict = {}
        default_out = registry.root / "drafts-runmpc"
        out = Path(args.out) if args.out else default_out
        if args.device:
            entries = [e for e in entries if args.device in (e.devices or ["mpc-sample"])]
        result = catalog.write_drafts(
            entries,
            out,
            only={x.strip() for x in args.only.split(",")} if args.only else None,
            force=args.force,
            # Secondary source: if a project already has a recipe under another
            # slug, it keeps the existing one instead of duplicating it.
            existing_ids={r.id for r in registry},
            existing_repos={r.repo for r in registry if r.repo},
            compat=compat,
        )
    else:
        result = catalog.import_samples(
            registry,
            out=Path(args.out) if args.out else None,
            device=args.device,
            force=args.force,
            only=args.only,
            catalog_root=args.catalog,
            skip_local=True,
        )
    print(f"  catalogue {result['source']} - {result['total']} entries "
          f"({result['with_repo']} with a GitHub repo)")
    print(f"  {len(result['written'])} draft(s) written to {result['out']}")
    if result.get("skipped_local"):
        shown = ", ".join(result["skipped_local"][:4])
        more = "…" if len(result["skipped_local"]) > 4 else ""
        print(c(f"  {len(result['skipped_local'])} kept because they carry local work "
                f"(install steps, a classified layout or a proposal): {shown}{more}", YELLOW))
        print(c("  re-import never overwrites them; delete the draft file to reset it", DIM))
    if result.get("skipped_self"):
        print(c(f"  {len(result['skipped_self'])} skipped because it is this tool: "
                f"{', '.join(result['skipped_self'])}", DIM))
    if result["skipped_existing"]:
        print(c(f"  {len(result['skipped_existing'])} already have a recipe "
                f"(kept; --force overwrites)", DIM))
    print(c("  drafts carry repo and firmware from the catalogue but no install steps:"
            " download a release, inspect the layout, then promote the recipe to"
            " 'verified'.", DIM))
    return 0


def cmd_add(args) -> int:
    """Install a hand-downloaded archive for a package with no public releases."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    recipe = registry.get(args.id)
    if recipe.is_reference:
        raise RegistryError(f"{recipe.id} is reference data - it is not installed by this tool")
    if not recipe.install:
        raise RegistryError(
            f"{recipe.id} has no install steps yet: download the release, note where its "
            f"files go, add the steps to the registry, then re-run"
        )
    archive = Path(args.archive).expanduser()
    if not archive.is_file():
        raise RegistryError(f"no such file: {archive}")

    digest = sha256_file(archive)
    version = args.version or f"local-{digest[:8]}"
    changes = install.plan(recipe, archive, card, version)
    adds = sum(1 for c in changes if c.action == "add")
    reps = sum(1 for c in changes if c.action == "replace")
    entry = install.apply(recipe, archive, digest, card, version,
                          source_url=f"file://{archive}")
    watched = ""
    if recipe.watch_url:
        try:
            token, display = watch_token(recipe.watch_url, recipe.watch_pattern)
            state = card.state()
            state["installed"][recipe.id]["watch"] = token
            card.save_state(state)
            watched = display
        except SourceError as exc:
            print(c(f"  note: could not record the watched page ({exc})", YELLOW))
    print(f"\n  {c(recipe.name, BOLD)} {version} - {archive.name}")
    print(f"  {adds} added, {reps} replaced → {len(entry['files'])} files")
    print(c(f"  sha256 {digest}", DIM))
    if watched:
        print(c(f"  watching {recipe.watch_url} at {watched} - 'mpcpm check' will say when "
                f"it changes", DIM))
    return 0


def cmd_compat(args) -> int:
    """Which software can read files made on another machine."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    readers = compat.load(compat.default_path(registry.root))
    rows = compat.query(readers, reads=args.reads, device=args.device)
    if args.json:
        print(json.dumps([{
            "id": r.id, "name": r.name, "device": r.device, "reads": r.reads,
            "formats": r.formats, "writes": r.writes, "source": r.source,
        } for r in rows], indent=2))
        return 0
    if not rows:
        target = args.reads or args.device or "that"
        print(f"  nothing documented as reading {target} files")
        return 0
    width = max(len(r.name) for r in rows)
    for r in rows:
        print(f"\n  {r.name.ljust(width)}  {c(r.device, DIM)}")
        print(f"  reads   {', '.join(r.reads)}")
        if r.formats:
            print(f"  formats {', '.join(r.formats)}")
        if r.writes:
            print(f"  writes  {', '.join(r.writes)}")
        if r.note:
            for line in r.note.split(". "):
                if line.strip():
                    print(c(f"  {line.strip().rstrip('.')}.", DIM))
        print(c(f"  {r.source}", DIM))
    print()
    return 0


def _host_asset(assets):
    """Pick a download for the machine running the tool when a recipe's own
    pattern does not match - desktop projects ship .dmg/.exe/.AppImage, not zips."""
    import platform

    order = {
        "Darwin": [".dmg", ".app.tar.gz", ".zip"],
        "Windows": [".exe", ".msi", ".zip"],
    }.get(platform.system(), [".AppImage", ".deb", ".tar.gz", ".zip"])
    for ext in order:
        hits = [a for a in assets if a.name.endswith(ext)]
        if hits:
            return min(hits, key=lambda a: a.size)
    return None


def cmd_emulate(args) -> int:
    """Preflight a card for the MPC Sample emulator and bundle its boot files."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    check = emulate.preflight(card)

    print()
    for line in check.notes:
        print(f"  {c('·', DIM)} {line}")
    for line in check.blockers:
        print(c(f"  ✗ {line}", RED))

    paths = emulate.boot_paths(card)
    print(f"\n  boot files: {', '.join(paths) or 'none'}")

    if args.dry_run:
        print(c("  (dry run - no bundle written)", DIM))
        return 0 if check.ok else 2

    out = Path(args.out) if args.out else (
        card.root / "_mpcpm" / f"{card.root.name}-emulator.zip")
    bundle, files, size = emulate.build_bundle(card, out)
    print(f"  bundle: {bundle} - {files} files, {size / 1e6:.1f} MB")
    print()
    for line in emulate.instructions(bundle, card):
        print(c(f"  {line}", DIM))
    print()
    return 0 if check.ok else 2


def cmd_trash(args) -> int:
    """What is sitting in the card's trash, and how to get it back."""
    card = pick_card(args)
    items = install.trashed(card)
    if not items:
        print("  trash is empty")
        return 0
    for item in items:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(item["removed_at"] or 0))
        print(f"  {item['id'].ljust(22)} {str(item['version'] or '?').ljust(10)} "
              f"{item['files']:>3} files  {item['bytes'] / 1e6:>6.1f} MB  {when}")
        print(c(f"  {item['trash']}", DIM))
    total = sum(i["bytes"] for i in items)
    print(c(f"\n  {len(items)} in trash, {total / 1e6:.1f} MB - 'mpcpm restore <id>' to "
            f"put one back, 'mpcpm empty-trash <folder>' to delete one, '--all' to "
            f"clear it", DIM))
    return 0


def cmd_restore(args) -> int:
    card = pick_card(args)
    result = install.restore(card, args.key)
    if result.get("recorded") is False:
        print(f"  restored {result['id']} - {result['restored']} files back on the card")
        print(c("  put back without a record: this tool never installed it, so `check` will "
                "still call it unmanaged", DIM))
    else:
        print(f"  restored {result['id']} {result['version']} - {result['restored']} files")
    return 0


def cmd_empty_trash(args) -> int:
    card = pick_card(args)
    if getattr(args, "key", None):
        # One row, named. It is the button on a trash row; --all is still the only
        # way to clear the whole thing, so nothing here takes a list.
        result = install.delete_trashed(card, args.key)
        print(f"  deleted {result['deleted']} from {result['trash']} - "
              f"freed {result['bytes'] / 1e6:.1f} MB")
        return 0
    if not args.all and args.older_than is None:
        print("  say which: --all, --older-than DAYS, or one folder 'mpcpm trash' lists")
        return 2
    result = install.empty_trash(card, args.older_than, args.all)
    if result["purged"]:
        print(f"  deleted {', '.join(result['purged'])} - freed {result['bytes'] / 1e6:.1f} MB")
    else:
        print("  nothing matched")
    for miss in result.get("failed") or []:
        print(c(f"  {miss['left']} files under {miss['trash']} would not delete; the record "
                f"stays, so the row is still in the trash - something on the card may be "
                f"holding them open", YELLOW))
    if result["kept"]:
        print(c(f"  kept: {', '.join(result['kept'])}", DIM))
    return 0


def cmd_park(args) -> int:
    """Hide the systems the target firmware refuses, without deleting them."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    problem = park.launcher_problem(card)
    if problem:
        print(c(f"  cannot park: {problem}", YELLOW))
        return 1
    target = args.firmware or card.firmware
    ready, unclear = park.candidates(registry, card, target)
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        ready = [cand for cand in ready if cand.id in wanted]
    if not ready:
        print(f"  nothing to park for {target}: every installed system runs on it")
        for line in unclear:
            print(c(f"  ? {line}", DIM))
        return 0
    done, refused = park.park(card, ready, target, dry_run=args.dry_run)
    for entry in done:
        verb = "would hide" if entry["dry_run"] else "hidden"
        print(f"  {verb} {entry['name']} {entry['version']}: "
              f"{entry['folder']} → {entry['hidden']}")
        print(c(f"    {entry['reason']}", DIM))
    for line in refused:
        print(c(f"  ✗ {line}", RED))
    for line in unclear:
        print(c(f"  ? {line}", DIM))
    if done and not args.dry_run:
        print(c("  renamed, not deleted - 'mpcpm unpark' puts them back", DIM))
    return 1 if refused else 0


def cmd_unpark(args) -> int:
    """Put parked systems back on the menu under the names they had."""
    card = pick_card(args)
    done, missing = park.unpark(card, args.ids or None, dry_run=args.dry_run)
    for entry in done:
        verb = "would restore" if entry["dry_run"] else "restored"
        print(f"  {verb} {entry['id']}: {entry['from']} → {entry['to']}")
    for line in missing:
        print(c(f"  ✗ {line}", YELLOW))
    if not done and not missing:
        print("  nothing is parked on this card")
    return 1 if missing else 0


def cmd_pin(args) -> int:
    """Pin one firmware line to a release, leaving the other line where it was."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    recipe = registry.get(args.id)
    line = pins.resolve_line(recipe, args.line)
    if args.latest and args.release:
        raise RegistryError("give --release TAG or --latest, not both")
    if not args.latest and not args.release:
        raise RegistryError("say which release to pin: --release TAG, or --latest "
                            "for the newest release with a build for that line")
    current = recipe.release_pin_for(line)
    github = GitHub()
    if args.latest:
        release = pins.newest_tag(recipe, line, github)
        why = f"newest release with a build for {line}"
    else:
        release = pins.check_tag(recipe, line, args.release.strip(), github)
        why = ""
    tag = release.tag
    if tag == current:
        print(f"  {recipe.id}: {line} is already pinned to {tag}"
              + (f" ({why})" if why else ""))
        return 0
    text = pins.pin_text(recipe, line, tag)
    change = f"pinned to {tag}" + (f" (was {current})" if current else "")
    if args.dry_run:
        print(f"  would pin {recipe.id} {line}: {change}")
        return 0
    recipe.path.write_text(text)
    print(f"  {recipe.id}: {line} {change}" + (f" ({why})" if why else ""))
    summary = resolve.pin_summary(Recipe.load(recipe.path))
    if summary:
        print(c(f"  {summary}", DIM))
    return 0


def cmd_unpin(args) -> int:
    """Let a pinned firmware line follow the newest release again."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    recipe = registry.get(args.id)
    line = pins.resolve_line(recipe, args.line)
    current = recipe.release_pin_for(line)
    if not current:
        raise RegistryError(f"{recipe.id}: {line} is not pinned")
    text = pins.unpin_text(recipe, line)
    if args.dry_run:
        print(f"  would unpin {recipe.id} {line} (was {current})")
        return 0
    recipe.path.write_text(text)
    print(f"  {recipe.id}: {line} unpinned (was {current}); it is judged against "
          f"the newest release again")
    summary = resolve.pin_summary(Recipe.load(recipe.path))
    if summary:
        print(c(f"  {summary}", DIM))
    return 0


def cmd_stage(args) -> int:
    """Download a computer-side tool's release and carry it on the card."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    recipe = registry.get(args.id)
    if not recipe.repo:
        raise RegistryError(f"{recipe.id} has no public release to download")
    github = GitHub()
    release = github.latest_release(recipe.repo)
    try:
        asset = github.pick_asset(release, recipe.asset)
    except SourceError:
        asset = _host_asset(release.assets)
        if asset is None:
            raise SourceError(
                f"{recipe.id}: nothing to download for this platform "
                f"(have: {[a.name for a in release.assets]})") from None
        print(c(f"  {recipe.id}'s recipe pattern did not match; picked {asset.name} "
                f"for this machine", YELLOW))
    expect = github.published_sha256(release, recipe.sha256_asset, asset)
    if args.dry_run:
        print(f"  would stage {recipe.name} {release.version} - {asset.name} "
              f"({asset.size / 1e6:.1f} MB)")
        return 0
    path, digest = download(asset, expect)
    entry = install.stage(recipe, path, card, release.version, digest)
    print(f"\n  {c(recipe.name, BOLD)} {release.version} - {asset.name}")
    print(c(f"  sha256 {digest}", DIM))
    print(f"  carried at {entry['file']}")
    print(c("  the MPC cannot run this - it is a copy of the installer that "
            "travels with the card", DIM))
    return 0


def cmd_tools(args) -> int:
    """Computer-side tools: what is known, and what has been carried on the card."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    staged: dict = {}
    try:
        staged = pick_card(args).state().get("staged", {})
    except CardError:
        pass
    rows = [r for r in registry if r.is_reference is False and "device" not in r.runs_on]
    for r in sorted(rows, key=lambda x: (x.kind, x.name.lower())):
        have = staged.get(r.id)
        link = f"https://github.com/{r.repo}" if r.repo else (r.homepage or "")
        state = c(f"carried {have['version']}", CYAN) if have else ""
        print(f"  {r.id.ljust(24)} {r.kind.ljust(8)} {r.name}{' ':1}"
              f"{c(link, DIM) if link else ''} {state}")
    print(c(f"\n  {len(rows)} tools that run on a computer, not the card - "
            f"'mpcpm stage <id>' carries one on the card", DIM))
    return 0


def cmd_serve(args) -> int:
    from .server import serve

    registry = Registry.load(Path(args.registry) if args.registry else None)
    card = pick_card(args)
    serve(registry, card, port=args.port, open_browser=not args.no_open)
    return 0


def cmd_inventory(args) -> int:
    """Write the release inventory CI publishes: `registry/releases.json`."""
    registry = Registry.load(Path(args.registry) if args.registry else None)
    out = Path(args.out) if args.out else registry.root / "releases.json"
    snapshot = inventory.build(registry, GitHub())
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    tmp.replace(out)
    entries = snapshot["entries"]
    repos = sum(1 for key in entries if "@" not in key and "~" not in key)
    pinned = sum(1 for key in entries if "@" in key)
    listings = sum(1 for key in entries if "~" in key)
    print(f"  {out}: {repos} repos, {pinned} pinned tags, {listings} release lists, "
          f"generated {snapshot['generated']}")
    return 0


def cmd_classify(args) -> int:
    """Name the archive shape of each draft, and optionally write the proposal.

    This is the part of "verify this" that can be done without judgement: where
    the files go. It cannot say whether the build runs, so it never sets
    status: verified - it writes a proposal a human still has to accept.
    """
    import yaml as _yaml

    registry = Registry.load(Path(args.registry) if args.registry else None)
    github = GitHub()
    if args.ids:
        targets = [registry.get(x.strip()) for x in args.ids.split(",")]
    elif args.jsonpath and not args.refresh:
        # Already-classified ids are skipped so a scheduled run only spends
        # requests on what it has not looked at yet.
        known = set()
        try:
            known = set(json.loads(Path(args.jsonpath).read_text()))
        except (OSError, ValueError):
            known = set()
        targets = [r for r in registry
                   if not r.verified and r.repo and "device" in r.runs_on
                   and r.id not in known]
    else:
        # Card installs only: a shape describes where card files go, and says
        # nothing useful about a desktop app.
        targets = [r for r in registry
                   if not r.verified and r.repo and "device" in r.runs_on]
    if args.limit:
        targets = targets[:args.limit]
    if not targets:
        print("  nothing to classify")
        return 0

    counts: dict[str, int] = {}
    for recipe in targets:
        try:
            release = github.latest_release(recipe.repo)
            asset = github.pick_asset(release, recipe.asset)
            names = peek_namelist(asset)
        except (SourceError, RegistryError) as exc:
            print(f"  {recipe.id:30} {c('unreadable', YELLOW)}  {exc}")
            counts["unreadable"] = counts.get("unreadable", 0) + 1
            continue
        shape = shapes.classify(names)
        label = shape.id if shape else "unrecognised"
        counts[label] = counts.get(label, 0) + 1
        print(f"  {recipe.id:30} {label if shape else c(label, DIM)}")
        if args.jsonpath and shape:
            entry = {"layout": shape.id, "title": shape.title,
                     "checked": time.strftime("%Y-%m-%d")}
            # A shape with no steps (its own installer) records the layout only:
            # writing `proposed: {}` would look like a proposal that got lost.
            if shape.as_proposal():
                entry["proposed"] = shape.as_proposal()
            try:
                inventory = json.loads(Path(args.jsonpath).read_text())
            except (OSError, ValueError):
                inventory = {}
            inventory[recipe.id] = entry
            Path(args.jsonpath).write_text(
                json.dumps(dict(sorted(inventory.items())), indent=1) + "\n")
        if args.apply and shape and recipe.path:
            doc = _yaml.safe_load(recipe.path.read_text()) or {}
            doc["layout"] = shape.id
            if shape.as_proposal():
                doc["proposed"] = shape.as_proposal()
            recipe.path.write_text(_yaml.safe_dump(doc, sort_keys=False, width=100,
                                                   allow_unicode=True))
    print()
    for key, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(c(f"  {n:3}  {key}", DIM))
    if args.apply:
        print(c("  proposals written as 'proposed:' - status stays draft until a human "
                "checks the steps against a real install", DIM))
    return 0


def report_block(recipe, github: GitHub) -> str:
    """The paste-ready verification report for one recipe.

    Shared by `mpcpm report` and the page's Report button so the two cannot drift:
    everything the tool knows, followed by the blanks only someone holding the
    hardware can fill in.
    """

    release = asset = expect = None
    lookup_note = ""
    if recipe.repo:
        try:
            release = github.latest_release(recipe.repo)
            asset = github.pick_asset(release, recipe.asset)
            expect = github.published_sha256(release, recipe.sha256_asset, asset)
        except (SourceError, RegistryError) as exc:
            lookup_note = f"release lookup failed: {exc}"

    firmware = ", ".join(f.version for f in recipe.firmware_claims) or "any"
    claims = ", ".join(sorted(recipe.claims_for(None))) or "none declared"

    out = [
        "```yaml",
        f"id: {recipe.id}",
        f"name: {recipe.name}",
        f"status: {recipe.status}",
        f"repo: {recipe.repo or '-'}",
        f"release: {release.version if release else '-'}",
        f"asset: {asset.name + f' ({asset.size / 1e6:.1f} MB)' if asset else '-'}",
        f"sha256: {expect or 'not published by the author'}",
        f"firmware gate: {firmware}",
        f"runs inside: {', '.join(recipe.hosts) or '-'}",
        f"claims: {claims}",
        "```",
        "",
        "```text",
        "what actually happened - fill this in:",
        "  card:          <size, filesystem, freshly initialised? yes/no>",
        "  boot menu:     <SampleBoot / MP Selector / none>",
        "  firmware:      <what the machine is really running>",
        "  install:       <command run, and what mpcpm printed>",
        "  on the device: <what appeared on screen; did it load a project?>",
        "```",
    ]
    if lookup_note:
        out.insert(0, f"note: {lookup_note}")
    return "\n".join(out)


def cmd_report(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    recipe = registry.get(args.id)
    print(report_block(recipe, GitHub()))
    print(c("\n  paste the whole block into: "
            "https://github.com/vesahc/mpcpm/issues/new?template=verification.yml", DIM))
    return 0


def cmd_inspect(args) -> int:
    """Read a real release and propose the install steps its recipe is missing."""
    import zipfile

    import yaml as _yaml

    registry = Registry.load(Path(args.registry) if args.registry else None)
    recipe = registry.get(args.id)
    if not recipe.repo:
        raise RegistryError(f"{args.id} has no public release to inspect")
    github = GitHub()
    release = github.latest_release(recipe.repo)
    try:
        asset = github.pick_asset(release, recipe.asset)
    except SourceError:
        asset = _host_asset(release.assets)
        if asset is None:
            raise SourceError(f"{args.id}: no archive to inspect "
                              f"({[a.name for a in release.assets]})") from None

    remote = args.peek or asset.size > args.max_download
    if remote:
        names = peek_namelist(asset)
        how = "read remotely (range requests)"
    else:
        path, _ = download(asset, None)
        names = zipfile.ZipFile(path).namelist()
        how = "downloaded"
    result = inspect.suggest(names)

    print(f"\n  {c(recipe.name, BOLD)} {release.version} - {asset.name} "
          f"({asset.size / 1e6:.1f} MB, {how})")
    print(f"  {result['count']} entries, top level: {', '.join(result['tops']) or 'none'}")
    print()
    for step in result["steps"]:
        print(f"    - {step['mode']:5} {step['from']} → {step['to']}"
              f"  claims {step['claims']}")
    if not result["steps"]:
        print(c("    (nothing suggested)", YELLOW))
    if result["notes"]:
        print()
        for note in result["notes"]:
            print(c(f"  · {note}", DIM))

    if args.apply:
        if "drafts" not in recipe.path.parts and not args.force:
            print(c(f"\n  refusing to rewrite {recipe.path.name} - it is not a draft; "
                    f"--force to override", RED))
            return 2
        doc = _yaml.safe_load(recipe.path.read_text())
        doc["install"] = result["steps"]
        doc["notes"] = ((doc.get("notes") or "").rstrip()
                        + "\nLayout read from " + f"{asset.name} ({release.version}).")
        recipe.path.write_text(_yaml.safe_dump(doc, sort_keys=False, width=100,
                                               allow_unicode=True))
        print(c(f"\n  steps written to {recipe.path} - still status draft; "
                f"install it once, then set status: verified", YELLOW))
    else:
        print(c("\n  add --apply to write these steps into the recipe", DIM))
    print()
    return 0


def cmd_stock(args) -> int:
    """What Akai's newest stock firmware is, and how the card compares."""
    models = stock.fetch(args.source) if args.source else stock.fetch()
    if args.json:
        print(json.dumps({k: vars(v) for k, v in models.items()}, indent=2))
        return 0

    card_fw = None
    if args.card or os.environ.get("MPCPM_CARD"):
        try:
            card_fw = pick_card(args).firmware
        except CardError:
            card_fw = None

    order = ["mpc-sample"] + sorted(k for k in models if k != "mpc-sample")
    for slug in order:
        if slug not in models:
            continue
        if not args.all and slug != "mpc-sample":
            continue
        m = models[slug]
        line = f"  {m.name.ljust(20)} newest {m.version.ljust(10)}"
        if slug == "mpc-sample" and card_fw:
            rel = stock.relation(card_fw, m.version)
            line += f" card {card_fw.ljust(10)} {rel}"
        print(line.rstrip())
    if "mpc-sample" not in models:
        print(c("  no MPC Sample entry in the source", YELLOW))
    if not args.all:
        print(c("  (--all for every model the source lists)", DIM))
    return 0


def _cached_stats() -> dict:
    from .source import CACHE

    try:
        return json.loads((CACHE / "stats.json").read_text())
    except (OSError, ValueError):
        return {}


def cmd_auth(args) -> int:
    """Keep a GitHub token where every mpcpm command finds it.

    Anonymous GitHub allows 60 requests an hour, which one `serve` session of
    prefetched releases can spend; a token raised that to 5000, and an exported
    variable only lasts as long as the shell that exported it. This writes the token
    to a file, mode 0600, and never prints it back.
    """
    from . import source as source_module

    token = (getattr(args, "token", "") or "").strip()
    if not token:
        where = source_module.token_source()
        if where:
            print(f"  a token is set, from {where}")
        else:
            print("  no token: GitHub allows 60 requests an hour, which a page load")
            print("  can spend. 'mpcpm auth <token>' keeps one for every command")
        return 0
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token + "\n")
    try:
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass        # a filesystem without permissions is not a failure to store it
    print(f"  wrote {TOKEN_FILE} (mode 0600, {len(token)} characters)")
    return 0


def cmd_recipes(args) -> int:
    registry = Registry.load(Path(args.registry) if args.registry else None)
    keep = []
    for r in registry:
        if args.drafts and r.verified:
            continue
        if args.paid and not r.paid:
            continue
        if args.free and r.paid:
            continue
        if args.kind and r.kind != args.kind:
            continue
        if args.host:
            wanted = args.host.lower()
            names = {h.lower() for h in r.hosts} | {r.id.lower()}
            names |= {resolve.HOST_ALIASES.get(n, n) for n in list(names)}
            if wanted not in names:
                continue
        if args.device and args.device.lower() not in {d.lower() for d in r.devices}:
            continue
        if args.stock and "stock" not in {h.lower() for h in r.hosts}:
            continue
        if args.tag and args.tag.lower() not in {t.lower() for t in r.tags}:
            continue
        if args.desktop and "device" in r.runs_on:
            continue
        keep.append(r)

    if args.tags:
        counts: dict[str, int] = {}
        for r in keep:
            for t in r.tags:
                counts[t] = counts.get(t, 0) + 1
        for tag, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"  {tag.ljust(22)} {n}")
        print(c(f"\n  {len(counts)} tags across {len(keep)} recipes - "
                f"'mpcpm recipes --tag <tag>'", DIM))
        return 0

    stats = _cached_stats()
    if args.fetch_stats:
        github = GitHub()
        for r in keep:
            if r.repo:
                stats[r.repo] = github.repo_stats(r.repo)
    if args.sort == "stars":
        keep.sort(key=lambda r: (stats.get(r.repo, {}).get("stars", 0), r.name.lower()),
                  reverse=True)
    elif args.sort == "recent":
        keep.sort(key=lambda r: stats.get(r.repo, {}).get("pushed") or "", reverse=True)
    else:
        keep.sort(key=lambda r: (r.kind, r.name.lower()))

    for r in keep:
        if r.is_reference:
            flag = c("  [ref]", CYAN)
        elif r.verified:
            flag = ""
        else:
            flag = c("  [draft]", YELLOW)
        fw = ", ".join(str(f) for f in r.firmware) or "any"
        if len(fw) > 24:
            fw = fw[:23] + "…"
        host = "".join(c(f"  in {','.join(r.hosts)}", DIM) if r.hosts else "")
        hw = "".join(c(f"  needs {','.join(r.hardware)}", DIM) if r.hardware else "")
        paid = c("  $", YELLOW) if r.paid else ""
        fam = "" if r.devices == ["mpc-sample"] else c(f"  on {','.join(r.devices)}", DIM)
        stars = stats.get(r.repo, {}).get("stars") if r.repo else None
        rate = c(f"  ★{stars}", DIM) if stars and args.sort in ("stars", "recent") else ""
        print(f"  {r.id.ljust(22)} {r.kind.ljust(8)} {fw:<24} {r.name}{paid}{flag}"
              f"{fam}{host}{hw}{rate}")

    verified = sum(1 for r in registry if r.verified)
    refs = sum(1 for r in registry if r.is_reference)
    total = len(registry)
    drafts = total - verified - refs
    filtered = "" if len(keep) == total else f" ({len(keep)} shown)"
    parts = [f"{verified} verified", f"{drafts} draft"]
    if refs:
        parts.append(f"{refs} reference")
    print(c(f"\n  {', '.join(parts)} - {registry.root}{filtered}", DIM))
    if args.sort == "stars" and not args.fetch_stats:
        print(c("  stars come from cache - add --fetch-stats to refresh them", DIM))
    return 0


# ---------------------------------------------------------------- entry
def _allow_global_flags_on_subcommands(parser: argparse.ArgumentParser,
                                       names: tuple[str, ...]) -> None:
    """Let `--card`/`--registry` be typed after the subcommand too.

    `mpcpm --card /Volumes/X check` and `mpcpm check --card /Volumes/X` should be
    the same command: the documented form put the flag after the subcommand, and
    argparse rejects that unless every parser in the tree knows the option.
    `default=SUPPRESS` keeps the top-level value when the subcommand omits it.
    """
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                for name in names:
                    if not any(name in a.option_strings for a in child._actions):
                        child.add_argument(name, default=argparse.SUPPRESS,
                                           help=f"{name} path (same as the global flag)")
                _allow_global_flags_on_subcommands(child, names)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mpcpm", description="A package manager for MPC Sample SD cards")
    # `mpcpm --version` is the first thing a package check, an issue template or a bug
    # report asks for, and it used to answer "the following arguments are required: cmd".
    p.add_argument("--version", action="version", version=f"mpcpm {__version__}")
    p.add_argument("--card", help="path to the mounted card")
    p.add_argument("--registry", help="path to a recipe directory")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("check", help="what a card has, and what it could have")
    s.add_argument("--json", action="store_true")
    s.add_argument("--all", action="store_true", help="include unattached draft recipes")
    s.add_argument("--firmware", metavar="FW",
                   help="preview against this firmware without changing the card")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("tidy", help="shrink what the boot menu scans: ._ sidecars, trash")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--all", action="store_true",
                   help="also clear the trash, including retired old copies")
    s.set_defaults(func=cmd_tidy)

    s = sub.add_parser("plan", help="show the releases that would be installed")
    s.add_argument("--only")
    s.add_argument("--firmware", metavar="FW",
                   help="preview against this firmware without changing the card")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("sync", help="download, verify and install")
    s.add_argument("--only")
    s.add_argument("--updates", action="store_true",
                   help="only update what is already installed")
    s.add_argument("--new", action="store_true",
                   help="only install things that are not on the card yet")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force-firmware", action="store_true",
                   help="install a build the firmware gate refused, and record that on the card")
    s.add_argument("--yes", "-y", action="store_true")
    s.add_argument("--verbose", "-v", action="store_true")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("lock", help="write an mpcpm.lock.json describing the card")
    s.add_argument("--out")
    s.set_defaults(func=cmd_lock)

    s = sub.add_parser("card", help="identify or initialise a card")
    s.add_argument("action", choices=["init", "set-firmware", "status"])
    s.add_argument("--firmware")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_card)

    s = sub.add_parser("auth", help="keep a GitHub token for every command to use")
    s.add_argument("token", nargs="?", help="the token; omit to see what is in use")
    s.set_defaults(func=cmd_auth)

    s = sub.add_parser("recipes", help="list the registry")
    s.add_argument("--drafts", action="store_true", help="only drafts awaiting layout work")
    s.add_argument("--paid", action="store_true", help="only paid or pay-what-you-want items")
    s.add_argument("--free", action="store_true", help="only free items")
    s.add_argument("--host", help="only items that run inside this software (melodee, mpselector…)")
    s.add_argument("--kind", choices=["launcher", "os", "plugin", "mod", "game",
                                      "tool", "dev", "guide"])
    s.add_argument("--device", help="hardware family (default: mpc-sample)")
    s.add_argument("--stock", action="store_true",
                   help="only what runs inside the unmodified stock app")
    s.add_argument("--desktop", action="store_true",
                   help="only things that run on a computer, not the card")
    s.add_argument("--sort", choices=["name", "stars", "recent"], default="name")
    s.add_argument("--tag", help="only recipes carrying this topic tag")
    s.add_argument("--tags", action="store_true", help="list the tags in use, with counts")
    s.add_argument("--fetch-stats", action="store_true",
                   help="refresh GitHub stars/last-push for the shown recipes")
    s.set_defaults(func=cmd_recipes)

    s = sub.add_parser("remove", help="remove only the files we installed")
    s.add_argument("id")
    s.add_argument("--forget", action="store_true",
                   help="also drop the 'removed' record for it")
    s.add_argument("--purge", action="store_true",
                   help="delete outright instead of moving to the card's trash")
    s.set_defaults(func=cmd_remove)

    s = sub.add_parser("purge", help="take a package's files off a card mpcpm never installed")
    s.add_argument("id")
    s.add_argument("--delete", action="store_true",
                   help="delete outright instead of moving to the card's trash")
    s.set_defaults(func=cmd_purge)

    s = sub.add_parser("adopt", help="record packages a launcher already put on the card")
    s.add_argument("ids", help="comma separated ids, as 'card status' reports them")
    s.add_argument("--dry-run", action="store_true",
                   help="say what would be recorded, write nothing")
    s.set_defaults(func=cmd_adopt)

    s = sub.add_parser("forget", help="drop an adopted record, leaving the files alone")
    s.add_argument("ids", help="comma separated ids")
    s.add_argument("--dry-run", action="store_true",
                   help="say what would be dropped, write nothing")
    s.set_defaults(func=cmd_forget)

    s = sub.add_parser("trash", help="what is in the card's trash")
    s.set_defaults(func=cmd_trash)

    s = sub.add_parser("restore", help="put a removed package back from the trash")
    s.add_argument("key", help="package id, or the trash folder's timestamp")
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("empty-trash", help="delete what is in the trash")
    s.add_argument("key", nargs="?",
                   help="one folder 'mpcpm trash' lists, to delete on its own")
    s.add_argument("--all", action="store_true")
    s.add_argument("--older-than", type=float, metavar="DAYS")
    s.set_defaults(func=cmd_empty_trash)

    s = sub.add_parser("park", help="hide systems this firmware cannot run (SampleBoot only)")
    s.add_argument("--for", dest="firmware", metavar="FIRMWARE",
                   help="firmware to park against (default: the card's)")
    s.add_argument("--only", help="comma separated ids")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_park)

    s = sub.add_parser("unpark", help="put parked systems back on the menu")
    s.add_argument("ids", nargs="*", help="ids to restore (default: all)")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_unpark)

    s = sub.add_parser("pin", help="pin one firmware line to a release")
    s.add_argument("id")
    s.add_argument("--line", required=True, metavar="FW",
                   help="the firmware line to pin (1.3, 1.4, or a build on it)")
    s.add_argument("--release", metavar="TAG", help="the release tag to pin it to")
    s.add_argument("--latest", action="store_true",
                   help="pin it to the newest release that publishes a build for the line")
    s.add_argument("--dry-run", action="store_true",
                   help="say what would change, write nothing")
    s.set_defaults(func=cmd_pin)

    s = sub.add_parser("unpin", help="let a pinned firmware line follow the newest release again")
    s.add_argument("id")
    s.add_argument("--line", required=True, metavar="FW", help="the line to unpin")
    s.add_argument("--dry-run", action="store_true",
                   help="say what would change, write nothing")
    s.set_defaults(func=cmd_unpin)

    s = sub.add_parser("import", help="import draft recipes from a catalogue")
    s.add_argument("--catalog", help="path to a samplemods checkout (cloned if omitted)")
    s.add_argument("--runmpc", help="path to runmpc's items.json (second source)")
    s.add_argument("--out", help="output directory (default: <registry>/drafts)")
    s.add_argument("--only", help="comma separated catalogue ids")
    s.add_argument("--force", action="store_true", help="overwrite existing drafts")
    s.add_argument("--device", help="only entries for this hardware family")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("add", help="install a hand-downloaded archive (manual/paid items)")
    s.add_argument("id")
    s.add_argument("archive")
    s.add_argument("--version", help="label to record (default: local-<sha8>)")
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("compat", help="which software reads files from another machine")
    s.add_argument("--reads", help="source family: mpc1000, mpc2500, jjos, mpc2000xl…")
    s.add_argument("--device", help="reader's device family (default: any)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_compat)

    s = sub.add_parser("stock", help="newest official (Akai) firmware, per model")
    s.add_argument("--all", action="store_true", help="every model the source lists")
    s.add_argument("--source", help="override the firmware page URL")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_stock)

    s = sub.add_parser("serve", help="local web UI for the card")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true", help="don't launch a browser")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("tools", help="software that runs on a computer, not the card")
    s.set_defaults(func=cmd_tools)

    s = sub.add_parser("stage", help="carry a computer-side tool's release on the card")
    s.add_argument("id")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_stage)

    s = sub.add_parser("emulate", help="preflight a card for the emulator and bundle it")
    s.add_argument("--out", help="where to write the bundle")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_emulate)

    s = sub.add_parser("inventory", help="write the release snapshot CI publishes (releases.json)")
    s.add_argument("--out", help="output path (default: <registry>/releases.json)")
    s.set_defaults(func=cmd_inventory)

    s = sub.add_parser("classify",
                       help="name each draft's archive shape (and propose its steps)")
    s.add_argument("ids", nargs="?", help="comma-separated ids; default: every draft with a repo")
    s.add_argument("--apply", action="store_true",
                   help="write the shape and the proposed steps into the recipe")
    s.add_argument("--limit", type=int, help="only the first N (for a quick sample)")
    s.add_argument("--json", dest="jsonpath", metavar="PATH",
                   help="merge results into a tracked inventory, e.g. registry/layouts.json")
    s.add_argument("--refresh", action="store_true",
                   help="re-check ids already present in --json")
    s.set_defaults(func=cmd_classify)

    s = sub.add_parser("report", help="print a paste-ready verification report")
    s.add_argument("id")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("inspect", help="propose install steps from a real release")
    s.add_argument("id")
    s.add_argument("--apply", action="store_true", help="write the steps into the recipe")
    s.add_argument("--force", action="store_true", help="allow rewriting a verified recipe")
    s.add_argument("--peek", action="store_true", help="read the archive remotely, always")
    s.add_argument("--max-download", type=float, default=50.0, metavar="MB",
                   help="download only below this size; peek above it (default 50)")
    s.set_defaults(func=cmd_inspect)
    _allow_global_flags_on_subcommands(p, ("--card", "--registry"))
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "action", None) in ("init", "set-firmware") and not args.firmware:
        print("  --firmware is required", file=sys.stderr)
    try:
        return args.func(args)
    except (CardError, RegistryError, SourceError, install.InstallError) as exc:
        print(c(f"  {exc}", RED), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # `mpcpm recipes | head` - the pager going away is not an error.
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

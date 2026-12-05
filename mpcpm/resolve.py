"""Resolve the card against the registry: what is current, what is gated, what clashes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .card import Card
from .registry import Recipe, Registry
from .source import SourceError, compare_versions

CURRENT = "current"
UPDATE = "update"
NEW = "new"
HELD = "held"
REVIEW = "review"
UNKNOWN = "unknown"
ERROR = "error"


class State(str, Enum):
    CURRENT = CURRENT
    UPDATE = UPDATE
    NEW = NEW
    HELD = HELD
    REVIEW = REVIEW
    UNKNOWN = UNKNOWN
    ERROR = ERROR


@dataclass
class Row:
    recipe: Recipe
    state: State
    installed: str | None = None
    latest: str | None = None
    reason: str = ""
    detail: str = ""
    clash: bool = False

    @property
    def actionable(self) -> bool:
        return self.state in (State.UPDATE, State.NEW)


# Catalogue ids that mean the same package in this registry.
HOST_ALIASES = {"melodee-sample": "melodee", "mpselector": "mpselector",
                "sampleboot": "sampleboot", "sampqol-os": "sampqol",
                "mpc-sample-tracker": "mpctracker"}


def evaluate(recipe: Recipe, card: Card, github) -> Row:
    installed = card.installed.get(recipe.id)
    installed_version = installed["version"] if installed else None
    firmware = card.firmware

    # Reference entries identify compatibility; they are never installed by this
    # tool (JJOS-era machines take an OS image, not an SD-card autorun folder).
    if recipe.is_reference:
        return Row(recipe, State.REVIEW, installed_version, None,
                   recipe.notes or "reference only")

    # A draft has no install steps and can never be installed, so it is not worth
    # a GitHub request — with a 96-recipe registry that is the difference between
    # 6 API calls and hitting the hourly limit.
    if not recipe.verified:
        return Row(recipe, State.REVIEW, installed_version, None,
                   "draft — no install steps yet, layout needs verifying")

    # Nothing that runs on a desktop or in a browser belongs on a card.
    if not recipe.card_installable:
        return Row(recipe, State.REVIEW, installed_version, None,
                   f"runs on {', '.join(recipe.runs_on)} — not an SD-card install")

    # Nothing to install from means nothing to resolve — but a hand-downloaded
    # copy can still be installed and recorded.
    if not recipe.repo:
        if installed_version:
            return Row(recipe, State.CURRENT, installed_version, None,
                       "installed from a local file; nothing remote to compare")
        return Row(recipe, State.REVIEW, installed_version, None,
                   "manual source — install with 'mpcpm add <id> <archive>'")

    try:
        release = github.latest_release(recipe.repo)
        latest = release.version
    except SourceError as exc:
        return Row(recipe, State.ERROR, installed_version, None, str(exc))

    row = Row(recipe, State.UNKNOWN, installed_version, latest)

    # 1. Card identity. Without a firmware we cannot judge anything safely.
    if firmware is None:
        row.state = State.HELD
        row.reason = "card firmware unknown — run 'mpcpm card init --firmware X'"
        return row

    # 2. Firmware gate — the whole point. Gated on the release that would be
    # installed, because support can arrive mid-series (Melodee 0.8.0+ for 1.4.0.8).
    ok, why = recipe.check_firmware(firmware, latest)
    if not ok:
        row.state = State.HELD
        row.reason = why
        return row

    # 3. Host gate: a plug-in runs inside something, and that something has to be
    # on the card. This is the "compatible with the MPC software" question.
    if recipe.hosts:
        present = card.hosts_present()
        wanted = {HOST_ALIASES.get(h, h) for h in recipe.hosts}
        if not (wanted & present):
            row.state = State.HELD
            row.reason = f"runs inside {', '.join(recipe.hosts)} — not on this card"
            return row

    # 4. Version comparison.
    if installed_version is None:
        row.state = State.NEW
        row.reason = f"not installed ({len(recipe.claims_for(card.detect_launcher()))} path claim(s))"
        return row
    if compare_versions(latest, installed_version) > 0:
        row.state = State.UPDATE
        row.reason = "newer release available"
        return row
    if compare_versions(latest, installed_version) == 0:
        row.state = State.CURRENT
        row.reason = "up to date"
        return row
    row.state = State.HELD
    row.reason = f"installed {installed_version} is newer than published {latest}"
    return row


def evaluate_all(registry: Registry, card: Card, github) -> list[Row]:
    return [evaluate(r, card, github) for r in registry]


def conflicts(rows: list[Row], card: Card, selected: set[str] | None = None) -> list[str]:
    """Path claims across everything that would be on the card at once.

    With `selected=None` this audits the card as it stands. With a selection it
    audits the card as it would stand after installing those packages — which is
    the check that stops a launcher and a root-level system being written together.
    """
    problems: list[str] = []
    owners: dict[str, str] = {}

    for row in rows:
        wanted = row.recipe.id in selected if selected is not None else False
        if not (row.installed or wanted):
            continue
        for path in sorted(row.recipe.claims_for(card.detect_launcher())):
            if path in owners:
                problems.append(
                    f"{owners[path]} and {row.recipe.id} both claim '{path}' — only one can own it"
                )
            else:
                owners[path] = row.recipe.id
    return problems


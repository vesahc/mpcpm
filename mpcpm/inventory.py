"""The release inventory: a CI-written snapshot of the registry's releases.

`registry/releases.json` is built by `.github/workflows/inventory.yml` with the CI
token and read by every mpcpm client as a pre-filled base layer under its own
`~/.cache/mpcpm/releases.json` (`source.load_inventory` + `GitHub._cache_read`).
Entries are ordinary release-cache entries stamped at the snapshot's generated
time, so a fresh inventory answers lookups (and checksum checks) without a
request, and an aged one is simply ignored until GitHub is polled again.

Shape:

    {
      "generated": "2026-12-22T18:00:00Z",
      "generated_epoch": 1797962400.0,
      "entries": {
        "owner/repo":       {release cache entry for the newest release},
        "owner/repo@v1.6D": {release cache entry for a pinned tag},
        "owner/repo~releases": {"at": ..., "releases": [release entries]}
      }
    }

The keys are the release cache's own (`repo`, `repo@tag`, `repo~releases`), so the
client merges them key by key with what it has read itself. The pinned tags and
release lists are only recorded for repos whose recipes pin a build per line.
"""

from __future__ import annotations

import re
import time

from .registry import Recipe, Registry
from .source import GitHub, Release, SourceError


def _record_checksums(github: GitHub, recipe: Recipe, release: Release) -> None:
    """Keep the author's published checksums on the release object.

    `GitHub.published_sha256` parses the checksum file and stores every pair it
    lists in `release.sha256`; only the assets the recipe's patterns can pick
    need it to be fetched at all.
    """
    if not recipe.sha256_asset or release.degraded:
        return
    patterns = {recipe.asset} | {v.asset for v in recipe.variants if v.asset}
    for asset in release.assets:
        if any(p and re.search(p, asset.name) for p in patterns):
            try:
                github.published_sha256(release, recipe.sha256_asset, asset)
            except SourceError:
                return


def build(registry: Registry, github: GitHub, now: float | None = None) -> dict:
    """Ask GitHub about every verified recipe's repo and return the inventory dict.

    One lookup per repo for the newest release, one per pinned tag, one release
    list per repo that pins, plus the checksum files the recipes name. A repo or
    tag that fails is left out (the client polls GitHub for what the file lacks).
    """
    generated = float(now if now is not None else time.time())
    by_repo: dict[str, list[Recipe]] = {}
    for recipe in registry:
        if recipe.verified and recipe.repo:
            by_repo.setdefault(recipe.repo, []).append(recipe)

    entries: dict[str, dict] = {}
    for repo, recipes in sorted(by_repo.items()):
        pins = sorted({tag for r in recipes for tag in r.pinned_tags})
        releases: list[tuple[str, Release]] = []
        try:
            releases.append((repo, github.latest_release(repo, refresh=True)))
        except SourceError:
            pass
        for tag in pins:
            try:
                releases.append((f"{repo}@{tag}", github.release_at(repo, tag, refresh=True)))
            except SourceError:
                continue
        if pins:
            try:
                rels = github.releases(repo, refresh=True)
            except SourceError:
                rels = []
            if rels:
                listed = []
                for rel in rels:
                    item = rel.as_cache()
                    item["at"] = generated
                    listed.append(item)
                entries[f"{repo}~releases"] = {"at": generated, "releases": listed}
        for key, release in releases:
            for recipe in recipes:
                _record_checksums(github, recipe, release)
            entry = release.as_cache()
            entry["at"] = generated
            entries[key] = entry

    return {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(generated)),
        "generated_epoch": generated,
        "entries": entries,
    }

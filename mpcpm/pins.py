"""Line pins: which release each firmware line follows.

A pin is data in the recipe: the variant covering a firmware line names a
`release:` tag, and that line is judged against it while the other line follows
the newest release (MPC 600 S pins v1.6D for 1.3 and takes v2.1A on 1.4). The
read-only half - `pin_summary`, `Row.pin_behind` - lives in `resolve.py`. This
module is the editing half: setting, moving and removing one line's pin without
touching the other line.

The write is the smallest one the file allows. Recipes carry the reasoning for
their blocks in comments beside them, so a full `yaml.safe_dump` of the loaded
document (what `classify --apply` does to drafts) would delete every comment in
the recipe to change one tag. Instead the `variants:` block alone is rewritten
from the same data, and every line outside it - header comments, `notes:`, the
rest of the file - is left byte for byte as it was. (A comment placed inside the
block itself is not carried, so keep the reasoning above `variants:`.)
"""

from __future__ import annotations

import re

import yaml

from .registry import (Recipe, RegistryError, is_series, parse_variants, series_of,
                       version_key)

# Order a rewritten variant keeps; keys outside it are carried through untouched.
_VARIANT_KEYS = ("firmware", "release", "asset", "label", "install")
_TOP_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*:")
_VARIANTS_LINE = re.compile(r"^variants:\s*(\[\s*\])?\s*(#.*)?$")


def resolve_line(recipe: Recipe, requested: str) -> str:
    """The firmware line a `--line` argument names, checked against the recipe.

    Accepts `1.3`, `1.3.x` or a point build on that line (`1.3.0.12`). A line
    the recipe does not claim is refused with the lines it does claim: pinning
    a build for a line the gate refuses would never be installed anywhere.
    """
    text = (requested or "").strip()
    line = series_of(text) if text else ""
    if not is_series(line):
        raise RegistryError(f"'{requested}' is not a firmware line - give 1.3 or 1.4")
    claimed = {series_of(req.version) for req in recipe.firmware_claims}
    if line not in claimed:
        allowed = ", ".join(sorted(claimed, key=version_key)) or "none"
        raise RegistryError(f"{recipe.id} does not claim {line}; its lines are: {allowed}")
    return line


def line_pattern(recipe: Recipe, line: str) -> str:
    """The asset pattern this line's build lives in."""
    return recipe.asset_for(line) or recipe.asset


def check_tag(recipe: Recipe, line: str, tag: str, github):
    """The release `tag` names, refused unless it publishes a build for `line`.

    A typo and a tag that only ships another platform's zip (SP-16, desktop)
    both produce a pin whose line has nothing to install. Better to say so now
    than at the first `plan` on that card. Returns the release, whose own
    `tag` is the spelling GitHub answered for (v-prefixed or not).
    """
    if not recipe.repo:
        raise RegistryError(f"{recipe.id} has no public repo to pin a release from")
    release = github.release_at(recipe.repo, tag)
    if release.degraded:
        raise RegistryError(f"{recipe.repo} {release.tag}: assets unknown (API rate "
                            f"limited); set GITHUB_TOKEN to check it")
    pattern = line_pattern(recipe, line)
    hits = [a.name for a in release.assets if re.search(pattern, a.name)]
    if not hits:
        names = ", ".join(a.name for a in release.assets) or "no assets"
        raise RegistryError(f"{release.tag} publishes no build for {line}: nothing "
                            f"matches /{pattern}/ ({names})")
    return release


def newest_tag(recipe: Recipe, line: str, github):
    """The newest release that publishes a build for `line`.

    This is a lookup over the release list, not the newest release: a repo
    whose newest tag is an SP-16 or desktop build has not moved on for a line
    still served by an older tag. The lookup only means something when the line's
    asset pattern identifies the line. A recipe that gives its lines separate
    variants with the *same* pattern (MPC 600 S) says the tag is the only thing
    telling the builds apart, and the newest matching tag may be the other line's
    build, so that shape is refused here and named with `--release` instead.
    """
    if not recipe.repo:
        raise RegistryError(f"{recipe.id} has no public repo to pin a release from")
    pattern = line_pattern(recipe, line)
    own_ids = {id(v) for v in recipe.variants
               if any(series_of(req.version) == line for req in v.firmware)}
    for variant in recipe.variants:
        if id(variant) in own_ids:
            continue
        other = sorted({series_of(req.version) for req in variant.firmware})
        if other and (variant.asset or recipe.asset) == pattern:
            raise RegistryError(
                f"{recipe.id} tells its lines apart by release tag, not by asset "
                f"pattern: /{pattern}/ is also the {', '.join(other)} variant's. "
                f"Which release belongs to {line} is not something the pattern "
                f"says, so name the tag with --release")
    release = github.newest_matching_release(recipe.repo, pattern)
    if release is None:
        raise RegistryError(f"{recipe.repo}: no release publishes an asset matching "
                            f"/{pattern}/ for {line}")
    return release


# ---------------------------------------------------------------- the raw edit
def _entry_version(entry) -> str:
    if isinstance(entry, dict):
        return str(entry.get("version") or entry.get("firmware") or "")
    return str(entry)


def _covers(variant: dict, line: str) -> bool:
    return any(series_of(_entry_version(e)) == line
               for e in (variant.get("firmware") or []))


def _set_release(variant: dict, tag: str) -> None:
    """Put `release` right after `firmware`, keeping the other keys in place."""
    if "release" in variant:
        variant["release"] = tag
        return
    ordered = {}
    placed = False
    for key, value in variant.items():
        ordered[key] = value
        if key == "firmware":
            ordered["release"] = tag
            placed = True
    if not placed:
        ordered["release"] = tag
    variant.clear()
    variant.update(ordered)


def _copy_variant(variant: dict, firmware: list) -> dict:
    copy = {}
    for key, value in variant.items():
        copy[key] = list(value) if key == "firmware" else value
    copy["firmware"] = list(firmware)
    return copy


def _as_scaffold(doc: dict) -> list[dict]:
    """The variants block a recipe without one needs to pin a single line.

    Every line `requires.firmware` claims gets its own variant, preserving the
    original entries (a `{version, min}` mapping stays as written): the gate
    reads the union of the variants once the block exists, so a line left out
    here would silently lose its claim. None is pinned yet.
    """
    raw = ((doc.get("requires") or {}).get("firmware")) or []
    groups: list[tuple[str, list]] = []
    for entry in raw:
        line = series_of(_entry_version(entry))
        for existing, entries in groups:
            if existing == line:
                entries.append(entry)
                break
        else:
            groups.append((line, [entry]))
    return [{"firmware": entries} for _, entries in groups]


def _registrable_scaffold(doc: dict, default_asset: str) -> bool:
    """Whether the remaining variants block only restates `requires:`.

    Per-line build statements (a different asset per line, a label, own steps)
    stay. A bare scaffold - created by a pin, one variant per line, no release
    anywhere, every asset the recipe's own - goes with the pin that made it.
    """
    variants = doc.get("variants") or []
    if not variants:
        return True
    for variant in variants:
        if variant.get("release") or variant.get("label") or variant.get("install"):
            return False
        if any(k not in _VARIANT_KEYS for k in variant):
            return False
        if variant.get("asset") and variant["asset"] != default_asset:
            return False

    def pairs(items):
        return sorted((_entry_version(e),
                       str(e.get("min")) if isinstance(e, dict) and e.get("min") else "")
                      for e in items)

    from_requires = ((doc.get("requires") or {}).get("firmware")) or []
    from_variants = [e for v in variants for e in (v.get("firmware") or [])]
    return pairs(from_requires) == pairs(from_variants)


def set_pin(doc: dict, line: str, tag: str) -> None:
    """Pin `line` to `tag` in a loaded recipe document. Mutates `doc`."""
    variants = doc.get("variants")
    if variants is None:
        variants = _as_scaffold(doc)
        if not variants:
            raise RegistryError("recipe claims no firmware line to pin")
    hits = [i for i, v in enumerate(variants) if _covers(v, line)]
    if len(hits) > 1:
        raise RegistryError(f"{line} is named by {len(hits)} variants; "
                            f"edit the variants block by hand")
    if not hits:
        raise RegistryError(f"no variant covers {line}; edit the variants block by hand")
    index = hits[0]
    variant = variants[index]
    own = [e for e in variant["firmware"] if series_of(_entry_version(e)) == line]
    rest = [e for e in variant["firmware"] if series_of(_entry_version(e)) != line]
    if rest:
        # The variant speaks for both lines: the target line gets its own copy
        # so moving its pin cannot touch the other line's build.
        target = _copy_variant(variant, own)
        _set_release(target, tag)
        variant["firmware"] = rest
        variants.insert(index + 1, target)
    else:
        _set_release(variant, tag)
    doc["variants"] = variants


def clear_pin(doc: dict, line: str) -> str:
    """Remove `line`'s pin from a loaded recipe document. Mutates `doc`.

    Returns the tag it was pinned to. A variant shared by several lines is
    split: the other lines keep the tag, the target line follows latest again.
    """
    variants = doc.get("variants") or []
    hits = [i for i, v in enumerate(variants) if _covers(v, line)]
    if len(hits) > 1:
        raise RegistryError(f"{line} is named by more than one variant; "
                            f"edit the variants block by hand")
    if not hits:
        raise RegistryError(f"{line} has no variant to unpin")
    index = hits[0]
    variant = variants[index]
    tag = variant.get("release")
    if not tag:
        raise RegistryError(f"{line} is not pinned")
    own = [e for e in variant["firmware"] if series_of(_entry_version(e)) == line]
    rest = [e for e in variant["firmware"] if series_of(_entry_version(e)) != line]
    if rest:
        target = _copy_variant(variant, own)
        target.pop("release", None)
        variant["firmware"] = rest
        variants.insert(index + 1, target)
    else:
        variant.pop("release", None)
    doc["variants"] = variants
    return str(tag)


# ---------------------------------------------------------------- the text write
class _FlowList(list):
    """A list emitted in flow style: `firmware: [1.4.0.8]`, the registry's habit."""


class _PinDumper(yaml.SafeDumper):
    pass


def _represent_flow(dumper, data):
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)


_PinDumper.add_representer(_FlowList, _represent_flow)


def dump_variants(variants: list[dict]) -> str:
    """The `variants:` block as the registry writes it."""
    items = []
    for variant in variants:
        item = {}
        for key in _VARIANT_KEYS:
            if key in variant:
                item[key] = (_FlowList(variant[key]) if key == "firmware"
                             else variant[key])
        for key, value in variant.items():
            if key not in item:
                item[key] = value
        items.append(item)
    body = yaml.dump(items, Dumper=_PinDumper, sort_keys=False, width=1000,
                     allow_unicode=True, default_flow_style=False)
    return "variants:\n" + body


def _block_end(lines: list[str], start: int) -> int:
    """Index just past the top-level key's block, trailing blanks/comments excluded."""
    i = start + 1
    while i < len(lines):
        if _TOP_KEY.match(lines[i]):
            break
        i += 1
    while i > start + 1 and (not lines[i - 1].strip()
                             or lines[i - 1].lstrip().startswith("#")):
        i -= 1
    return i


def _find_top(lines: list[str], key: str) -> int | None:
    pattern = _VARIANTS_LINE if key == "variants" else re.compile(rf"^{key}:\s*(#.*)?$")
    for i, text in enumerate(lines):
        if pattern.match(text.rstrip("\n")):
            return i
    # A flow-style `requires: {firmware: [...]}` still counts as the key.
    if key != "variants":
        leading = re.compile(rf"^{key}:")
        for i, text in enumerate(lines):
            if leading.match(text):
                return i
    return None


def splice_variants(text: str, block: str | None) -> str:
    """`text` with its `variants:` block replaced by `block` (None removes it).

    With no block present the new one is inserted after `requires:`, where
    the registry's own recipes keep it, so the diff reads in the expected order.
    """
    lines = text.splitlines(keepends=True)
    start = _find_top(lines, "variants")
    if start is None:
        if block is None:
            return text
        insert_after = _find_top(lines, "requires")
        if insert_after is None:
            if text and not text.endswith("\n"):
                text += "\n"
            return text + block
        end = _block_end(lines, insert_after)
        # An inline `requires: {firmware: [...]}` is the whole block on one line.
        if end <= insert_after + 1:
            end = insert_after + 1
        if lines[end - 1] and not lines[end - 1].endswith("\n"):
            lines[end - 1] += "\n"
        lines[end:end] = [block]
        return "".join(lines)
    end = _block_end(lines, start)
    lines[start:end] = [] if block is None else [block]
    return "".join(lines)


def _reparse(text: str, rid: str) -> dict:
    doc = yaml.safe_load(text)
    if not isinstance(doc, dict):
        raise RegistryError(f"{rid}: recipe did not read back as a mapping")
    return doc


def _line_pin(doc: dict, line: str) -> str | None:
    for item in doc.get("variants") or []:
        if _covers(item, line):
            return item.get("release")
    return None


def pin_text(recipe: Recipe, line: str, tag: str) -> str:
    """The recipe's text with `line` pinned to `tag`; the file is not written."""
    if recipe.path is None:
        raise RegistryError(f"{recipe.id} has no recipe file to edit")
    text = recipe.path.read_text()
    doc = _reparse(text, recipe.id)
    set_pin(doc, line, tag)
    new_text = splice_variants(text, dump_variants(doc["variants"]))
    check = _reparse(new_text, recipe.id)
    default_asset = str(((doc.get("source") or {}).get("asset")) or "")
    parse_variants(check.get("variants"), recipe.id, default_asset=default_asset)
    if _line_pin(check, line) != tag:
        raise RegistryError(f"{recipe.id}: the edit did not land on {line}; nothing written")
    return new_text


def unpin_text(recipe: Recipe, line: str) -> str:
    """The recipe's text with `line`'s pin removed; the file is not written."""
    if recipe.path is None:
        raise RegistryError(f"{recipe.id} has no recipe file to edit")
    text = recipe.path.read_text()
    doc = _reparse(text, recipe.id)
    clear_pin(doc, line)
    default_asset = str(((doc.get("source") or {}).get("asset")) or "")
    if _registrable_scaffold(doc, default_asset):
        del doc["variants"]
        new_text = splice_variants(text, None)
    else:
        new_text = splice_variants(text, dump_variants(doc["variants"]))
    check = _reparse(new_text, recipe.id)
    if "variants" in check:
        parse_variants(check.get("variants"), recipe.id, default_asset=default_asset)
    if _line_pin(check, line) is not None:
        raise RegistryError(f"{recipe.id}: the edit left {line} pinned; nothing written")
    return new_text

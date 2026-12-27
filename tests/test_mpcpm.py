"""Tests for the parts that decide what lands on a card. No network needed."""

from __future__ import annotations

import json
import re
import shutil
import threading
import time


import zipfile

import yaml

import pytest

from mpcpm import cli, install, park, pins, resolve
from mpcpm.card import Card
from mpcpm.registry import Recipe, Registry, RegistryError, tree_entries
from mpcpm.source import Asset, Release, SourceError, compare_versions


@pytest.fixture(autouse=True)
def _remembered_cards_stay_in_tmp(tmp_path, monkeypatch):
    """The suite must never write the user's real remembered-card list."""
    from mpcpm import card as card_module

    monkeypatch.setattr(card_module, "CARDS_FILE", tmp_path / "cards.json")

RECIPE = """
id: {id}
name: {name}
kind: {kind}
status: verified
summary: test
source:
  type: github
  repo: {repo}
  asset: '\\.zip$'
requires:
  firmware: [{firmware}]
{extra}
install:
{steps}
"""


def write_recipe(tmp_path, id="thing", name="Thing", kind="os", repo="a/b",
                 firmware='"1.4.0.8"', steps=None, extra=""):
    steps = steps or ["  - {mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}"]
    text = RECIPE.format(id=id, name=name, kind=kind, repo=repo,
                         firmware=firmware, steps="\n".join(steps), extra=extra)
    path = tmp_path / f"{id}.yaml"
    path.write_text(text)
    return Recipe.load(path)


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


@pytest.fixture
def card(tmp_path):
    root = tmp_path / "CARD"
    root.mkdir()
    c = Card(root)
    c.init("1.4.0.8")
    return c


class FakeGitHub:
    def __init__(self, versions):
        self.versions = versions

    def latest_release(self, repo):
        from mpcpm.source import SourceError

        version = self.versions.get(repo)
        if version is None:
            raise SourceError(f"{repo}: no release in this test")
        return Release(repo=repo, tag="v" + version, version=version, assets=[])


# ------------------------------------------------------------------ registry
def test_tree_entries_handles_archives_without_directory_entries():
    names = ["GRIDZILLA-1.4/WaveGrid/app/a.bin", "GRIDZILLA-1.4/WaveGrid/app/b.bin",
             "GRIDZILLA-1.4/README.txt"]
    prefix, entries = tree_entries(names, "*/WaveGrid")
    assert prefix == "GRIDZILLA-1.4/WaveGrid/"
    assert len(entries) == 2


def test_tree_entries_missing_pattern_is_an_error():
    with pytest.raises(RegistryError):
        tree_entries(["x/y.txt"], "*/nope")


def test_recipe_requires_claims(tmp_path):
    with pytest.raises(RegistryError):
        write_recipe(tmp_path, steps=["  - {mode: tree, from: '*/autorun', to: 'autorun'}"])


def test_hosted_remap_moves_a_root_install_under_the_launcher(tmp_path):
    recipe = write_recipe(tmp_path, extra="hosted:\n  mpselector:\n    base: 'firmware/{id}'\n")
    assert recipe.claims_for(None) == {"autorun", "@boot"}
    assert recipe.claims_for("mpselector") == {"firmware/thing"}
    steps = recipe.steps_for("mpselector")
    assert steps[0].dst == "firmware/thing/autorun"


# ------------------------------------------------------------------- install
def test_install_writes_files_and_records_them(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {
        "thing-1.0/autorun/autorun.sh": b"#!/bin/sh\n",
        "thing-1.0/autorun/thing.bin": b"payload",
    })
    changes = install.plan(recipe, archive, card)
    assert {c.action for c in changes} == {"add"}

    install.apply(recipe, archive, "deadbeef", card, "1.0")
    assert (card.root / "autorun/thing.bin").read_bytes() == b"payload"
    state = json.loads((card.root / ".mpcpm/state.json").read_text())
    assert state["installed"]["thing"]["version"] == "1.0"
    assert "autorun/thing.bin" in state["installed"]["thing"]["files"]
    # Claims are frozen at install time so later launcher changes cannot rewrite
    # them - including @boot, the shared boot-slot marker.
    assert state["installed"]["thing"]["claims"] == ["@boot", "autorun"]


def test_user_data_directory_is_never_overwritten(tmp_path, card):
    (card.root / "tracker/songs").mkdir(parents=True)
    (card.root / "tracker/songs/mine.mo3").write_bytes(b"my song")

    recipe = write_recipe(tmp_path, steps=[
        "  - {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}",
        "  - {mode: tree, from: 'tracker', to: 'tracker', claims: ['tracker'],"
        " skip_if_exists: ['tracker']}",
    ])
    archive = make_zip(tmp_path / "r.zip", {
        "autorun/autorun.sh": b"x",
        "tracker/songs/stock.mo3": b"shipped song",
    })
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    assert (card.root / "tracker/songs/mine.mo3").read_bytes() == b"my song"
    assert not (card.root / "tracker/songs/stock.mo3").exists()


def test_archive_symlinks_are_refused(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = tmp_path / "r.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        info = zipfile.ZipInfo("thing-1.0/autorun/link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(install.InstallError):
        install.plan(recipe, archive, card)


def test_uninstall_removes_only_installed_paths(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"a"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    (card.root / "autorun/user-added.txt").write_text("keep me")

    install.uninstall(recipe, card)
    assert not (card.root / "autorun/a.bin").exists()
    assert (card.root / "autorun/user-added.txt").exists()
    # A tombstone remains, and the file went to a dated trash folder, not oblivion.
    tomb = card.removed["thing"]
    assert tomb["version"] == "1.0" and tomb["removed_at"] > 0
    assert tomb["trash"] and (card.root / tomb["trash"] / "autorun/a.bin").is_file()


def test_restore_puts_a_removed_package_back(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"a"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    assert not (card.root / "autorun/a.bin").exists()

    result = install.restore(card, "thing")
    assert result["restored"] == 1
    assert (card.root / "autorun/a.bin").read_bytes() == b"a"
    assert "thing" in card.installed and "thing" not in card.removed


def test_recipe_carries_how_to_see_it_and_what_to_watch_for(tmp_path):
    recipe = write_recipe(
        tmp_path,
        extra="usage: '16 Levels, then hold SHIFT'\nhazards:\n  - 'answer No when it asks about the card script'\n")
    assert recipe.usage == "16 Levels, then hold SHIFT"
    assert recipe.hazards == ["answer No when it asks about the card script"]
def test_purge_takes_an_untracked_install_and_leaves_the_launcher_alone(tmp_path, card):
    recipe = write_recipe(tmp_path, id="gridzilla", name="GRIDZILLA", steps=[
        "  - {mode: tree, from: '*/WaveGrid', to: 'WaveGrid', claims: ['WaveGrid']}",
        "  - {mode: file, from: '*/autorun.sh', to: 'autorun.sh', claims: ['autorun.sh']}",
    ])
    # GRIDZILLA's own installer put these here, so there is no record to remove from,
    # and a launcher now owns the root autorun.sh that GRIDZILLA once wrote.
    (card.root / "WaveGrid/Startup").mkdir(parents=True)
    (card.root / "WaveGrid/Startup/install-startup.sh").write_text("#!/bin/sh\n")
    (card.root / "WaveGrid/STARTUP-INSTALL-RESULT.txt").write_text("SUCCESS\n")
    (card.root / "autorun.sh").write_text("#!/bin/sh\n# the launcher's\n")
    state = card.state()
    state["installed"] = {"mpselector": {"version": "1.3.1", "files": [],
                                        "claims": ["autorun", "autorun.sh", "firmware"]}}
    card.save_state(state)

    result = install.purge(recipe, card)
    assert not (card.root / "WaveGrid").exists()
    assert (card.root / "autorun.sh").read_text().endswith("launcher's\n")
    assert sorted(result["moved"]) == ["WaveGrid/STARTUP-INSTALL-RESULT.txt",
                                       "WaveGrid/Startup/install-startup.sh"]
    assert any(s["path"] == "autorun.sh" and "mpselector" in s["why"] for s in result["skipped"])
    assert card.removed["gridzilla"]["purged"] is True

    back = install.restore(card, "gridzilla")
    assert back["recorded"] is False and back["restored"] == 2
    assert (card.root / "WaveGrid/Startup/install-startup.sh").is_file()
    assert "gridzilla" not in card.installed


def test_purge_refuses_a_package_that_is_installed(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"a"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    with pytest.raises(install.InstallError):
        install.purge(recipe, card)


def test_purge_reports_the_device_half_of_a_removal(tmp_path, card, capsys):
    from mpcpm import cli

    write_recipe(tmp_path, id="gridzilla", name="GRIDZILLA",
                 extra="uninstall:\n  device: 'run the removal installer on the MPC'\n",
                 steps=["  - {mode: tree, from: '*/WaveGrid', to: 'WaveGrid', claims: ['WaveGrid']}"])
    (card.root / "WaveGrid").mkdir()
    (card.root / "WaveGrid/a.bin").write_text("x")

    argv = ["--card", str(card.root), "--registry", str(tmp_path), "purge", "gridzilla"]
    assert cli.main(argv) == 0
    assert not (card.root / "WaveGrid").exists()
    out = capsys.readouterr().out
    assert "on the MPC: run the removal installer" in out


def test_remove_takes_what_the_installer_added_and_keeps_a_shared_file(tmp_path, card):
    recipe = write_recipe(tmp_path, id="gridzilla", name="GRIDZILLA", steps=[
        "  - {mode: tree, from: '*/WaveGrid', to: 'WaveGrid', claims: ['WaveGrid']}",
        "  - {mode: file, from: '*/autorun.sh', to: 'autorun.sh', claims: ['autorun.sh']}",
    ], extra="uninstall:\n  paths: ['WaveGrid']\n  device: 'remove the startup callback on the MPC'\n")
    archive = make_zip(tmp_path / "g.zip", {"GRIDZILLA-1.4/WaveGrid/app.bin": b"app",
                                            "GRIDZILLA-1.4/autorun.sh": b"#!/bin/sh\n"})
    install.apply(recipe, archive, "deadbeef", card, "1.4.0")
    # GRIDZILLA's own installer, running on the MPC, added files inside its folder.
    (card.root / "WaveGrid/Startup").mkdir()
    (card.root / "WaveGrid/Startup/install-startup.sh").write_text("#!/bin/sh\n")
    # A launcher was installed afterwards and now owns the root autorun.sh.
    state = card.state()
    state["installed"]["mpselector"] = {"version": "1.3.1", "files": ["autorun.sh"],
                                        "claims": ["autorun", "autorun.sh", "firmware"]}
    card.save_state(state)

    entry = install.uninstall(recipe, card)
    assert not (card.root / "WaveGrid").exists(), "the installer's extra files went too"
    assert (card.root / "autorun.sh").is_file(), "the launcher keeps its boot script"
    assert entry["kept"] and entry["kept"][0]["by"] == "mpselector"
    assert sorted(entry["files"]) == ["WaveGrid/Startup/install-startup.sh", "WaveGrid/app.bin"]

    back = install.restore(card, "gridzilla")
    assert back["restored"] == 2 and (card.root / "WaveGrid/app.bin").is_file()


def test_a_recipe_with_no_firmware_claim_says_so_instead_of_built_for_nothing(tmp_path):
    recipe = write_recipe(tmp_path, firmware="")
    ok, why = recipe.check_firmware("1.4.0.8")
    assert ok is False
    assert "no stock firmware stated" in why and "1.4.0.8" in why


def test_the_gate_answers_for_a_stock_line_and_stays_strict_about_point_builds(tmp_path):
    recipe = write_recipe(
        tmp_path, firmware='{version: "1.3.0.12", min: "0.1.2"}, "1.4.0.8"')

    # A line key answers for the builds the recipe states inside it, min release
    # included - the selector picks 1.3.x, and 1.3.0.12 is what that means here.
    assert recipe.check_firmware("1.3.x", "0.1.5")[0] is True
    assert recipe.check_firmware("1.3.x", "0.1.1")[0] is False
    assert recipe.requirement_for("1.3.x").version == "1.3.0.12"
    ok, why = recipe.check_firmware("2.1.x")
    assert ok is False and "built for 1.3.0.12" in why and "2.1.x" in why


def test_the_gate_never_blocks_a_build_inside_the_family(tmp_path):
    """His call: a build in the family a recipe was written for is never refused,
    whichever side of the tested build it is on, until someone reports it broken."""
    recipe = write_recipe(
        tmp_path, firmware='{version: "1.3.0.12", min: "0.1.2"}, "1.4.0.8"')

    # Older than the claim, and far ahead of it, in both lines.
    assert recipe.check_firmware("1.3.0.9")[0] is True
    assert recipe.check_firmware("1.3.0.99")[0] is True
    assert recipe.check_firmware("1.4.0.1")[0] is True
    assert recipe.check_firmware("1.4.0.9")[0] is True
    # The minimum release on the entry it lands on still applies: that is a claim
    # about our release, not about the card's build.
    assert recipe.check_firmware("1.3.0.9", "0.1.1")[0] is False


def test_the_gate_refuses_only_another_family(tmp_path):
    recipe = write_recipe(tmp_path, firmware='"1.4.0.8"')

    ok, why = recipe.check_firmware("1.3.0.12")
    assert ok is False and "built for 1.4.0.8" in why and "1.3.0.12" in why
    assert recipe.check_firmware("1.5.0.1")[0] is False


def test_the_tool_knows_when_it_is_old():
    """A tool that reports stale packages should report itself stale too."""
    from mpcpm import __version__
    from mpcpm.cli import self_update

    assert self_update(FakeGitHub({"vesahc/mpcpm": "9.9.9"})) == "9.9.9"
    assert self_update(FakeGitHub({"vesahc/mpcpm": __version__})) == ""
    assert self_update(FakeGitHub({"vesahc/mpcpm": "0.0.1"})) == ""
    # No release, no network answer, no line: silence beats a wrong claim.
    assert self_update(FakeGitHub({})) == ""


def test_the_page_reads_a_newer_mpcpm_from_the_cache_only(tmp_path, card):
    """The header notice comes from the cache: no request, no waiting."""
    from pathlib import Path

    from mpcpm import server as web
    from mpcpm.source import Release

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    app = web.App(registry, card, github=FakeGitHub({}))

    class Cached:
        def cached_release(self, repo):
            return Release(repo=repo, tag="v9.9.9", version="9.9.9", assets=[])

    app.github = Cached()
    assert app._self_update() == "9.9.9"

    class Older:
        def cached_release(self, repo):
            return Release(repo=repo, tag="v0.0.1", version="0.0.1", assets=[])

    app.github = Older()
    assert app._self_update() == ""


def test_the_import_does_not_list_this_tool_itself(tmp_path):
    """samplemods lists mpcpm; importing it as a draft package is noise, not a recipe."""
    from mpcpm import catalog

    entries = [
        catalog.Entry(id="mpcpm", name="mpcpm", kind="tool", repo="vesahc/mpcpm",
                      runs_on=["desktop"], price="free"),
        catalog.Entry(id="some-tool", name="Some Tool", kind="tool", repo="someone/else",
                      runs_on=["desktop"], price="free"),
    ]
    result = catalog.write_drafts(entries, tmp_path, existing_ids=set(),
                                  existing_repos=set())
    assert result["skipped_self"] == ["mpcpm"]
    assert result["written"] == ["some-tool"], "the other entry still lands"
    assert not (tmp_path / "mpcpm.yaml").exists()
    assert (tmp_path / "some-tool.yaml").is_file()


def test_the_gate_picks_the_newest_stated_build_of_a_line(tmp_path):
    recipe = write_recipe(tmp_path, firmware='{version: "1.3.0.12", min: "0.2"}, '
                                          '"1.3.0.13"')
    assert recipe.requirement_for("1.3.x").version == "1.3.0.13"


def test_a_named_row_the_firmware_gate_held_needs_an_explicit_override():
    from types import SimpleNamespace
    from mpcpm.cli import firmware_override

    held = SimpleNamespace(not_compatible=True, reason="built for 1.3.0.12; card is on 1.4.0.8")
    assert firmware_override(held, allowed=False) == (None, held.reason)
    assert firmware_override(held, allowed=True) == (held.reason, None)
    fine = SimpleNamespace(not_compatible=False, reason="")
    assert firmware_override(fine, allowed=False) == (None, None)


def test_installing_over_a_removal_clears_the_tombstone(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"a"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    assert "thing" in card.removed

    # The same package comes back: install is the opposite of removed, and a card
    # that keeps both records shows one package in two places at once.
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    assert "thing" not in card.removed
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.CURRENT


def test_the_trash_size_is_recorded_when_files_move_not_measured_later(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)

    tomb = card.removed["thing"]
    assert tomb["bytes"] == 10
    # A tombstone that predates the recording is measured once and then remembered.
    tomb.pop("bytes")
    card.save_state(card.state())
    assert install.trashed(card)[0]["bytes"] == 10
    assert card.removed["thing"]["bytes"] == 10


def test_empty_trash_deletes_only_when_asked(tmp_path, card):
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"a"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    trash_rel = card.removed["thing"]["trash"]

    untouched = install.empty_trash(card)          # no flags: nothing goes
    assert untouched["purged"] == [] and (card.root / trash_rel).is_dir()

    purged = install.empty_trash(card, everything=True)
    assert purged["purged"] == ["thing"]
    assert not (card.root / trash_rel).exists()
    assert card.removed["thing"]["trash"] is None


def test_deleting_one_trash_row_leaves_the_others(tmp_path, card):
    """Two kinds share one folder: a removal, and the copy an update retired."""
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    removal = card.removed["thing"]["trash"]

    old = card.root / ".mpcpm/trash/20260101-000000-fresh-old/autorun"
    old.mkdir(parents=True)
    (old / "a.bin").write_bytes(b"12345")
    state = card.state()
    stale = {"id": "fresh", "trash": ".mpcpm/trash/20260101-000000-fresh-old",
             "path": "autorun/mods/Fresh-0.9", "files": 1, "bytes": 5, "at": 1.5,
             "version": "0.9"}
    state.setdefault("retired", []).append(dict(stale))
    # The install record carries its own copy of that entry, which the delete has to
    # clear too: a record pointing at a folder nobody can see is drift.
    state.setdefault("installed", {})["fresh"] = {
        "version": "1.0", "sha256": "0" * 64, "files": [], "installed_at": 0.0,
        "retired": dict(stale)}
    card.save_state(state)

    out = install.delete_trashed(card, ".mpcpm/trash/20260101-000000-fresh-old")
    assert out["deleted"] == "fresh" and out["kind"] == "superseded" and out["bytes"] == 5
    assert not old.parent.exists()
    # The removal it sat beside is untouched, and the package no longer lists an
    # old folder, because there is nothing left to list.
    assert (card.root / removal).is_dir()
    assert [r["kind"] for r in install.trashed(card)] == ["removed"]
    assert card.state().get("retired") == []
    assert card.installed["fresh"]["retired"] is None


def test_an_id_that_names_two_trash_rows_is_refused(tmp_path, card):
    """A package can hold a removal and an old copy at once, so an id is ambiguous."""
    state = card.state()
    state.setdefault("removed", {})["thing"] = {"version": "0.9", "files": 1, "bytes": 5,
                                 "removed_at": 1.0,
                                 "trash": ".mpcpm/trash/20260101-000000-thing"}
    state.setdefault("retired", []).append(
        {"id": "thing", "trash": ".mpcpm/trash/20260101-010000-thing-old",
         "path": "autorun/mods/Thing-0.9", "files": 1, "bytes": 5, "at": 2.0,
         "version": "0.9"})
    card.save_state(state)
    for rel in (".mpcpm/trash/20260101-000000-thing",
                ".mpcpm/trash/20260101-010000-thing-old"):
        (card.root / rel).mkdir(parents=True)

    with pytest.raises(install.InstallError) as clash:
        install.delete_trashed(card, "thing")
    assert "more than one" in str(clash.value)
    assert len(install.trashed(card)) == 2

    # The folder itself is never ambiguous, which is why the page sends it.
    out = install.delete_trashed(card, ".mpcpm/trash/20260101-010000-thing-old")
    assert out["kind"] == "superseded"
    assert [r["kind"] for r in install.trashed(card)] == ["removed"]


def test_deleting_a_removal_keeps_the_record_that_it_was_removed(tmp_path, card):
    """Clearing what is in the trash is not a way to make a package installable."""
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    trash_rel = card.removed["thing"]["trash"]

    out = install.delete_trashed(card, trash_rel)
    assert out["deleted"] == "thing" and out["bytes"] == 10
    assert not (card.root / trash_rel).exists()
    assert card.removed["thing"]["trash"] is None
    assert install.trashed(card) == []
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.REMOVED


def test_forget_drops_a_removal_record_whose_copy_is_gone(tmp_path, card):
    from mpcpm import server

    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    trash_rel = card.removed["thing"]["trash"]
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    # The copy is still in the trash: Restore or Delete is the choice, not Forget.
    refused = app.forget(["thing"])
    assert refused["forgotten"] == []
    assert "still on the card" in refused["refused"][0]
    assert "thing" in card.removed

    install.delete_trashed(card, trash_rel)
    assert card.removed["thing"]["trash"] is None
    out = app.forget(["thing"])
    assert out["forgotten"] == ["thing"] and out["refused"] == []
    assert "thing" not in card.removed


def test_catalogue_marks_and_explains_a_boot_slot_clash(tmp_path, card):
    from mpcpm import server

    steps = ["  - {mode: file, from: '*/autorun.sh', to: 'autorun.sh', claims: ['autorun.sh']}"]
    write_recipe(tmp_path, id="mpselector", name="MP Selector", kind="launcher",
                 repo="c/d", steps=steps)
    write_recipe(tmp_path, id="gridzilla", name="GRIDZILLA", kind="os",
                 repo="a/b", steps=steps)
    state = card.state()
    state.setdefault("installed", {})["mpselector"] = {
        "version": "1.3.1", "sha256": "a" * 64, "files": [],
        "claims": ["@boot"], "launcher": "mpselector"}
    card.save_state(state)

    app = server.App(Registry.load(tmp_path), card,
                     github=FakeGitHub({"a/b": "1.4.0", "c/d": "1.3.1"}))
    cat = {c["id"]: c for c in app.state()["catalogue"]}
    assert cat["gridzilla"]["clash"] is True
    assert "the boot slot" in cat["gridzilla"]["clash_reason"]
    assert "remove MP Selector first" in cat["gridzilla"]["clash_reason"]

def test_hygiene_counts_what_the_menu_scans_and_deletes_only_sidecars(tmp_path, card):
    from mpcpm import hygiene

    marker = card.root / "autorun/sampleboot/sampleboot.sh"
    marker.parent.mkdir(parents=True)
    marker.write_text("#!/bin/sh\n")
    mods = card.root / "autorun/mods"
    (mods / "Thing-1.0").mkdir(parents=True)
    (mods / "Thing-1.0/real.bin").write_bytes(b"payload")
    (mods / "_Hidden-1.0").mkdir()
    (mods / "._real.bin").write_bytes(b"\0" * 10)

    info = hygiene.footprint(card)
    assert info["menu"] == "autorun/mods"
    assert (info["folders"], info["hidden"], info["sidecars"]) == (2, 1, 1)
    assert info["stale"] == 1
    assert hygiene.line(info) == ("menu scans 2 folders (1 hidden), 2 files, 1 stale "
                                  "(1 sidecar, 0 in the trash)")

    dry = hygiene.remove_sidecars(card, dry_run=True)
    assert dry["removed"] == 1 and (mods / "._real.bin").exists()
    out = hygiene.remove_sidecars(card)
    assert out["removed"] == 1 and not (mods / "._real.bin").exists()
    # Never a package file, and the hidden folder is untouched.
    assert (mods / "Thing-1.0/real.bin").read_bytes() == b"payload"
    assert (mods / "_Hidden-1.0").is_dir()
    assert hygiene.footprint(card)["sidecars"] == 0


def test_tidy_dry_run_and_the_page_sidecar_route(tmp_path, card, capsys):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from mpcpm import cli, server

    write_recipe(tmp_path, id="thing", name="Thing", repo="a/b")
    marker = card.root / "autorun/sampleboot/sampleboot.sh"
    marker.parent.mkdir(parents=True)
    marker.write_text("#!/bin/sh\n")
    mods = card.root / "autorun/mods"
    mods.mkdir(parents=True)
    (mods / "._Thing-1.0").write_bytes(b"\0" * 8)

    assert cli.main(["--registry", str(tmp_path), "--card", str(card.root),
                     "tidy", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would delete 1 ._ file(s)" in out
    assert (mods / "._Thing-1.0").exists()

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({"a/b": "1.0"}))
    assert app.state()["hygiene"]["sidecars"] == 1
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/api/sidecars", method="POST",
            data=b"{}", headers={"Content-Type": "application/json"})
        body = json.load(urllib.request.urlopen(req, timeout=10))
        assert body["ok"] is True and body["removed"] == 1
    finally:
        httpd.shutdown()
    assert not (mods / "._Thing-1.0").exists()
    assert app.state()["hygiene"]["sidecars"] == 0


def test_a_folder_the_card_will_not_give_up_keeps_its_row(tmp_path, card, monkeypatch):
    """rmtree reports nothing, so a survivor has to be looked for, not assumed."""
    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    trash_rel = card.removed["thing"]["trash"]

    # The card refuses every file: a Finder handle, a `._` sidecar, a volume going away.
    monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)

    with pytest.raises(install.InstallError) as stuck:
        install.delete_trashed(card, trash_rel)
    assert "would not delete" in str(stuck.value)
    # The row is still the truth: the folder is there and the record still names it.
    assert (card.root / trash_rel).is_dir()
    assert card.removed["thing"]["trash"] == trash_rel
    assert [r["id"] for r in install.trashed(card)] == ["thing"]

    # The bulk path reports it too, instead of claiming a purge that did not happen.
    out = install.empty_trash(card, everything=True)
    assert out["purged"] == [] and out["failed"][0]["left"] == 1
    assert card.removed["thing"]["trash"] == trash_rel


def test_deleting_something_that_is_not_in_the_trash_is_refused(tmp_path, card):
    with pytest.raises(install.InstallError) as nothing:
        install.delete_trashed(card, ".mpcpm/trash/nothing-here")
    assert "nothing in the trash" in str(nothing.value)
    # The key is a row, not a path: a folder of the card's own is refused, never
    # handed to rmtree.
    with pytest.raises(install.InstallError):
        install.delete_trashed(card, "autorun")


def test_empty_trash_takes_one_folder_from_the_terminal(tmp_path, card, capsys):
    """The terminal names one row the way `mpcpm trash` prints it."""
    from mpcpm import cli

    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    trash_rel = card.removed["thing"]["trash"]

    # Bare, or a key that names nothing: nothing is removed either way.
    assert cli.main(["empty-trash", "--card", str(card.root)]) == 2
    assert cli.main(["empty-trash", ".mpcpm/trash/nope", "--card", str(card.root)]) == 2
    assert (card.root / trash_rel).is_dir()

    assert cli.main(["empty-trash", trash_rel, "--card", str(card.root)]) == 0
    assert "deleted thing" in capsys.readouterr().out
    assert not (card.root / trash_rel).exists()
    assert install.trashed(card) == []


def test_removed_package_reports_as_removed_not_new(tmp_path, card):
    recipe = write_recipe(tmp_path)
    state = card.state()
    state["removed"] = {"thing": {"version": "0.9", "sha256": "x", "files": 2,
                                  "removed_at": 0}}
    card.save_state(state)

    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.REMOVED
    assert "removed" in row.reason and "0.9" in row.reason
    assert row.actionable is False


def test_a_tombstone_with_nothing_in_the_trash_stops_offering_a_restore(tmp_path, card):
    """#70: emptying the trash drops the copy and clears the pointer, so a tombstone
    with no `trash` has nothing to restore from. It must not promise the restore."""
    recipe = write_recipe(tmp_path)
    state = card.state()
    state["removed"] = {"thing": {"version": "0.9", "files": 2, "removed_at": 0,
                                  "trash": ".mpcpm/trash/20261207-thing"}}
    card.save_state(state)
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.REMOVED
    assert "install again to restore" in row.reason

    state = card.state()
    state["removed"]["thing"]["trash"] = None
    card.save_state(state)
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.REMOVED
    assert "restore" not in row.reason
    assert "trash is gone" in row.reason and "0.9" in row.reason


def test_sync_selection_splits_updates_from_new(tmp_path, card):
    from mpcpm.cli import _select

    installed = write_recipe(tmp_path, id="a", name="A", repo="a/a")
    fresh = write_recipe(tmp_path, id="b", name="B", repo="a/b")
    gh = FakeGitHub({"a/a": "2.0", "a/b": "1.0"})
    state = card.state()
    state["installed"]["a"] = {"version": "1.0", "sha256": "x", "files": [],
                               "claims": ["autorun"], "installed_at": 0,
                               "source_url": ""}
    card.save_state(state)
    rows = [resolve.evaluate(installed, card, gh), resolve.evaluate(fresh, card, gh)]

    assert [r.recipe.id for r in _select(rows, None, updates_only=True)] == ["a"]
    assert [r.recipe.id for r in _select(rows, None, new_only=True)] == ["b"]
    assert {r.recipe.id for r in _select(rows, None)} == {"a", "b"}


def test_stranded_install_reports_that_it_will_not_boot(tmp_path, card):
    recipe = write_recipe(tmp_path)
    state = card.state()
    state["installed"] = {"thing": {"version": "1.0", "sha256": "x", "files": [],
                                    "claims": ["firmware/thing"],
                                    "launcher": "mpselector", "installed_at": 0,
                                    "source_url": ""}}
    card.save_state(state)  # no launcher on disk any more

    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.HELD
    assert "no longer on the card" in row.reason


# ------------------------------------------------------------- resolution
def test_firmware_gate_holds_a_build_for_another_release(tmp_path, card):
    recipe = write_recipe(tmp_path, firmware='"1.3.0.12"')
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "2.0"}))
    assert row.state == resolve.HELD
    assert "1.3.0.12" in row.reason


def test_a_refused_build_is_a_warning_flag_not_just_a_state(tmp_path, card):
    """The page warns on the row ("park it, or upgrade") rather than blanking.

    `held` covers several refusals - unknown firmware, a missing host, a build
    newer than published - so the firmware refusal needs its own flag; the UI
    reads it to tell a non-fatal, this-build-only problem from a real blocker.
    """
    refused = resolve.evaluate(write_recipe(tmp_path, firmware='"1.3.0.12"'),
                               card, FakeGitHub({"a/b": "2.0"}))
    assert refused.state == resolve.HELD
    assert refused.not_compatible is True

    fine = resolve.evaluate(write_recipe(tmp_path, id="fine", name="Fine"),
                            card, FakeGitHub({"a/b": "2.0"}))
    assert fine.not_compatible is False


def test_the_row_carries_the_warning_and_its_own_park_action(tmp_path, card, monkeypatch):
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.3.0.12"')
    _installed_system(card)
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({"a/b": "2.0"}))

    row = next(r for r in app.state()["rows"] if r["id"] == "thing")
    assert row["not_compatible"] is True
    assert row["parkable"] is True

    # Once parked the row stops offering it, and the banner keeps a readable name
    # to offer the way back with.
    app.park()
    after = app.state()
    assert next(r for r in after["rows"] if r["id"] == "thing")["parkable"] is False
    assert after["park"]["parked"][0]["name"] == "Thing"


def test_unverified_recipe_is_never_installable(tmp_path, card):
    recipe = write_recipe(tmp_path)
    recipe.status = "draft"
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "2.0"}))
    assert row.state == resolve.REVIEW


def test_unknown_firmware_holds_everything(tmp_path):
    root = tmp_path / "CARD"
    root.mkdir()
    card = Card(root)
    card.init(None)
    recipe = write_recipe(tmp_path)
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "2.0"}))
    assert row.state == resolve.HELD
    assert "firmware unknown" in row.reason


def test_launcher_and_root_system_clash(tmp_path, card):
    (card.root / "autorun").mkdir(exist_ok=True)
    (card.root / "autorun/mpc-select").write_text("")
    launcher = write_recipe(tmp_path, id="mpselector", name="MP Selector", kind="launcher", repo="a/l")
    system = write_recipe(tmp_path, id="melodee", name="Melodee", repo="a/m")

    gh = FakeGitHub({"a/l": "1.0", "a/m": "1.0"})
    rows = [resolve.evaluate(launcher, card, gh), resolve.evaluate(system, card, gh)]
    problems = resolve.conflicts(rows, card, {"mpselector", "melodee"})
    assert any("autorun" in p for p in problems)

    # Hosted under the launcher, the same package no longer clashes.
    system.hosted = {"mpselector": {"base": "firmware/{id}"}}
    rows = [resolve.evaluate(launcher, card, gh), resolve.evaluate(system, card, gh)]
    assert resolve.conflicts(rows, card, {"mpselector", "melodee"}) == []


def test_versions_compare_numerically():
    assert compare_versions("0.12.0", "0.9.0") > 0
    assert compare_versions("1.0.6", "1.0.10") < 0
    assert compare_versions("1.4.0", "1.4.0") == 0


# ------------------------------------------------ per-firmware minimum release
def test_gate_breaks_on_minimum_release_not_just_firmware(tmp_path, card):
    recipe = write_recipe(tmp_path, firmware='{version: "1.4.0.8", min: "0.8.0"}')

    old = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "0.7.0"}))
    assert old.state == resolve.HELD
    assert "0.8.0+" in old.reason

    new = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "0.12.0"}))
    assert new.state == resolve.NEW


# ------------------------------------------------ launcher hosting
def test_sampleboot_hosting_renames_into_the_menu(tmp_path, card):
    # Hosting is keyed off what is actually on the card, so the launcher must be there.
    (card.root / "autorun/sampleboot").mkdir(parents=True)
    (card.root / "autorun/sampleboot/sampleboot.sh").write_text("")
    recipe = write_recipe(
        tmp_path,
        steps=["  - {mode: file, from: 'autorun.sh', to: 'autorun.sh', claims: ['autorun.sh']}",
               "  - {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}"],
        extra=("hosted:\n  sampleboot:\n    base: 'autorun/mods/{name}'\n"
               "    write:\n      sampleboot.txt: '{name} {version}'\n"),
    )
    steps = recipe.steps_for("sampleboot")
    assert [s.dst for s in steps] == [
        f"autorun/mods/Thing/autorun.sh",
        f"autorun/mods/Thing/autorun",
        f"autorun/mods/Thing/sampleboot.txt",
    ]
    assert recipe.claims_for("sampleboot") == {"autorun/mods/Thing"}

    archive = make_zip(tmp_path / "r.zip", {
        "autorun.sh": b"#!/bin/sh\n",
        "autorun/autorun.json": b"{}",
    })
    install.apply(recipe, archive, "sha", card, "2.1")
    name_file = card.root / "autorun/mods/Thing/sampleboot.txt"
    assert name_file.read_text().strip() == "Thing 2.1"
    assert (card.root / "autorun/mods/Thing/autorun/autorun.json").exists()
    assert not (card.root / "autorun.sh").exists()


def test_inplace_marker_is_created_once(tmp_path, card):
    (card.root / "autorun/sampleboot").mkdir(parents=True)
    (card.root / "autorun/sampleboot/sampleboot.sh").write_text("")
    recipe = write_recipe(
        tmp_path,
        steps=["  - {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}"],
        extra="hosted:\n  sampleboot:\n    base: 'autorun/mods/{id}'\n    inplace: true\n",
    )
    archive = make_zip(tmp_path / "r.zip", {"autorun/a.sh": b"x"})
    install.apply(recipe, archive, "sha", card, "1.0")
    marker = card.root / "autorun/mods/thing/sampleboot.inplace"
    assert marker.exists() and marker.stat().st_size == 0


def test_flatten_hosting_puts_a_bare_autorun_os_at_the_menu_folder_root(tmp_path, card):
    """MPC 600 S ships only `autorun/`; SampleBoot reads `<dir>/autorun.json`."""
    (card.root / "autorun/sampleboot").mkdir(parents=True)
    (card.root / "autorun/sampleboot/sampleboot.sh").write_text("")
    recipe = write_recipe(
        tmp_path,
        steps=["  - {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}"],
        extra=("hosted:\n  sampleboot:\n    base: 'autorun/mods/{name}'\n"
               "    flatten: true\n    inplace: true\n"
               "    write:\n      sampleboot.txt: '{name} {version}'\n"),
    )
    steps = recipe.steps_for("sampleboot")
    assert [s.dst for s in steps] == [
        "autorun/mods/Thing",
        "autorun/mods/Thing/sampleboot.txt",
        "autorun/mods/Thing/sampleboot.inplace",
    ]
    assert recipe.claims_for("sampleboot") == {"autorun/mods/Thing"}
    assert "@boot" not in recipe.claims_for("sampleboot")

    archive = make_zip(tmp_path / "r.zip", {
        "autorun/autorun.json": b"{}",
        "autorun/autorun.sh": b"#!/bin/sh\n",
        "autorun/mpc-os": b"os",
    })
    install.apply(recipe, archive, "sha", card, "1.6D")
    folder = card.root / "autorun/mods/Thing"
    assert (folder / "autorun.json").exists()
    assert (folder / "mpc-os").exists()
    assert (folder / "sampleboot.txt").read_text().strip() == "Thing 1.6D"
    assert (folder / "sampleboot.inplace").exists()
    assert not (card.root / "autorun.json").exists()


def test_mpc_600_s_has_a_sampleboot_layout():
    from pathlib import Path

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    recipe = registry.get("mpc-600-s")
    assert recipe.claims_for("sampleboot") == {"autorun/mods/MPC 600 S"}
    steps = {s.mode: s.dst for s in recipe.steps_for("sampleboot")}
    assert steps["tree"] == "autorun/mods/MPC 600 S"
    assert steps["text"] == "autorun/mods/MPC 600 S/sampleboot.txt"
    assert steps["touch"] == "autorun/mods/MPC 600 S/sampleboot.inplace"


# ------------------------------------------------ catalogue import
def test_catalogue_firmware_string_is_parsed():
    from mpcpm.catalog import parse_firmware_string

    assert parse_firmware_string("1.3.0.12, 1.4.0.8 (v0.8.0+)") == [
        {"version": "1.3.0.12"}, {"version": "1.4.0.8", "min": "0.8.0"}]
    assert parse_firmware_string("") == []
    assert parse_firmware_string("1.4.0.8") == [{"version": "1.4.0.8"}]


def test_catalogue_entry_becomes_a_draft_with_no_install_steps():
    from mpcpm.catalog import Entry, to_recipe

    doc = to_recipe(Entry(id="x", name="X", kind="mod", repo="a/b",
                          firmware=[{"version": "1.4.0.8", "min": "0.2.0"}]))
    assert doc["status"] == "draft"
    assert "install" not in doc
    assert doc["requires"]["firmware"] == [{"version": "1.4.0.8", "min": "0.2.0"}]


def test_topic_tags_are_parsed_and_carried(tmp_path):
    from mpcpm.catalog import Entry, to_recipe

    recipe = write_recipe(tmp_path, extra="tags: [synth, sequencer]\n")
    assert recipe.tags == ["synth", "sequencer"]

    doc = to_recipe(Entry(id="y", name="Y", kind="plugin", repo="a/b",
                          tags=["drum-machine", "effect"]))
    assert doc["tags"] == ["drum-machine", "effect"]


def test_launcher_compat_fills_hosting_and_respects_inplace_negation(tmp_path):
    from mpcpm.catalog import Entry, to_recipe

    compat = {"sampleboot": {
        "x": {"status": "Works", "versions": "1.0", "notes": "needs an empty "
              "sampleboot.inplace file", "checked_by": "Tested"},
        "y": {"status": "Works", "versions": "0.1", "notes":
              "0.1.0 needs an empty sampleboot.inplace file; 0.1.1 doesn't"},
        "z": {"status": "Broken", "versions": "?", "notes": ""},
    }}

    doc = to_recipe(Entry(id="x", name="X", kind="os", repo="a/x"), compat)
    assert doc["hosted"]["sampleboot"]["base"] == "autorun/mods/{name}"
    assert doc["hosted"]["sampleboot"]["inplace"] is True
    assert doc["compat"]["sampleboot"]["status"] == "Works"

    doc2 = to_recipe(Entry(id="y", name="Y", kind="os", repo="a/y"), compat)
    assert "inplace" not in doc2["hosted"]["sampleboot"]

    doc3 = to_recipe(Entry(id="z", name="Z", kind="os", repo="a/z"), compat)
    assert "hosted" not in doc3


def test_draft_recipes_load_but_refuse_to_install(tmp_path, card):
    from mpcpm.catalog import Entry, to_recipe
    import yaml as _yaml

    doc = to_recipe(Entry(id="ghost", name="Ghost", kind="mod", repo="a/ghost",
                          firmware=[{"version": "1.4.0.8"}]))
    path = tmp_path / "ghost.yaml"
    path.write_text(yaml.safe_dump(doc))
    recipe = Recipe.load(path)
    assert recipe.install == []
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/ghost": "1.0"}))
    assert row.state == resolve.REVIEW


# ------------------------------------------------ host software and price
def test_host_gate_needs_the_host_software_on_the_card(tmp_path, card):
    recipe = write_recipe(tmp_path, extra="hosts: ['melodee-sample']\n")
    gh = FakeGitHub({"a/b": "1.0"})

    absent = resolve.evaluate(recipe, card, gh)
    assert absent.state == resolve.HELD
    assert "runs inside melodee-sample" in absent.reason

    # Melodee on the card, however it got there, satisfies the host requirement.
    (card.root / "firmware/melodee").mkdir(parents=True)
    present = resolve.evaluate(recipe, card, gh)
    assert present.state == resolve.NEW


def test_desktop_only_items_are_not_card_installs(tmp_path, card):
    recipe = write_recipe(tmp_path, extra="runs_on: ['desktop']\n")
    row = resolve.evaluate(recipe, card, FakeGitHub({"a/b": "1.0"}))
    assert row.state == resolve.REVIEW
    assert "not an SD-card install" in row.reason


def test_paid_and_free_are_distinguishable(tmp_path):
    paid = write_recipe(tmp_path, id="p", name="P", extra="price: paid\n")
    pwyw = write_recipe(tmp_path, id="w", name="W", extra="price: pay-what-you-want\n")
    free = write_recipe(tmp_path, id="f", name="F")
    assert paid.paid and pwyw.paid and not free.paid


def test_card_and_registry_flags_work_on_either_side_of_the_subcommand():
    """The README documented `card init --card …`; argparse only accepts --card
    before the subcommand unless every parser in the tree knows the option."""
    from mpcpm import cli

    parser = cli.build_parser()
    for argv in (["--card", "/tmp/x", "check"],
                 ["check", "--card", "/tmp/x"],
                 ["card", "init", "--card", "/tmp/x", "--firmware", "1.4.0.8"]):
        args = parser.parse_args(argv)
        assert args.card == "/tmp/x", argv
    assert parser.parse_args(["card", "init", "--card", "/tmp/x",
                              "--firmware", "1.4.0.8"]).action == "init"

    # A subcommand flag wins over the global one rather than being ignored.
    args = parser.parse_args(["--card", "/tmp/global", "check", "--card", "/tmp/local"])
    assert args.card == "/tmp/local"
    # Absent everywhere is None, not a missing attribute.
    assert parser.parse_args(["check"]).card is None


def test_the_version_flag_is_the_first_thing_a_report_asks_for(capsys):
    """`mpcpm --version` answered "the following arguments are required: cmd" until now."""
    from mpcpm import __version__, cli

    with pytest.raises(SystemExit) as out:
        cli.main(["--version"])
    assert out.value.code == 0
    assert f"mpcpm {__version__}" in capsys.readouterr().out

    # `add --version` is a different flag: the label to record, not the tool's own.
    parsed = cli.build_parser().parse_args(
        ["add", "thing", "/tmp/x.zip", "--version", "my-label"])
    assert parsed.version == "my-label"


def test_report_prints_a_pasteable_block_even_when_offline(tmp_path, monkeypatch, capsys):
    """`mpcpm report` is the submission half of the issue template."""
    from mpcpm import cli
    from mpcpm import source

    write_recipe(tmp_path, id="thing", name="Thing", repo="a/b")

    def offline(*args, **kwargs):
        raise source.SourceError("no network")

    monkeypatch.setattr(cli, "GitHub",
                        lambda *a, **k: type("G", (), {"latest_release": offline})())

    assert cli.main(["--registry", str(tmp_path), "report", "thing"]) == 0
    out = capsys.readouterr().out
    assert "id: thing" in out
    assert "firmware gate" in out
    assert "what actually happened" in out
    assert "verification.yml" in out
    # A failed lookup is reported in the block, not raised at the user.
    assert "release lookup failed" in out


def test_a_batch_installs_a_menu_then_its_system_but_refuses_a_rival(tmp_path, card, monkeypatch):
    """Both halves matter: the normal first run must pass, a rival root OS must not."""
    from mpcpm import server

    write_recipe(tmp_path, id="sampleboot", name="SampleBoot", kind="launcher")
    write_recipe(tmp_path, id="hosted", name="Hosted", kind="os",
                 extra="hosted: {sampleboot: {base: 'autorun/mods/{name}'}}")
    write_recipe(tmp_path, id="rival", name="Rival", kind="os")
    registry = Registry.load(tmp_path)
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})

    calls = []

    def fake_install(row, card, github, dry_run=False):
        calls.append(row.recipe.id)
        return {"id": row.recipe.id, "ok": True, "files": 0, "version": "1.0"}

    monkeypatch.setattr(server, "install_row", fake_install)
    app = server.App(registry, card, github=FakeGitHub({"a/b": "1.0"}))

    # Menu + the system it hosts, in either order.
    out = app.sync(["hosted", "sampleboot"], dry_run=True)
    assert out["ok"] is True, out
    assert calls == ["sampleboot", "hosted"]

    # Menu + an OS that insists on the root slot: refused, and never installed.
    calls.clear()
    out = app.sync(["rival", "sampleboot"], dry_run=True)
    assert out["ok"] is False
    by_id = {r["id"]: r for r in out["results"]}
    assert "boot slot" in by_id["rival"]["message"]
    assert "rival" not in calls


def test_archive_shapes_are_recognised_from_the_file_list():
    """The four layouts that take the boot slot, and what sits below them."""
    from mpcpm import shapes

    fragment = shapes.classify([
        "SampleBoot-1.0.6/autorun/autorun.sh",
        "SampleBoot-1.0.6/autorun/sampleboot/sampleboot.sh",
    ])
    assert fragment and fragment.id == "autorun-fragment"
    # This archive wraps everything in SampleBoot-1.0.6/, so the tree source is
    # wildcarded. It used to say plain "autorun" here, which matched no entry in
    # the real archive and made every proposal for a wrapped release uninstallable.
    assert fragment.install[0]["from"] == "*/autorun"

    root = shapes.classify(["Melodee-0.13.1/autorun/melodee/app",
                            "Melodee-0.13.1/autorun.sh"])
    assert root and root.id == "autorun-root"
    assert {s["to"] for s in root.install} == {"autorun", "autorun.sh"}
    assert "sampleboot" in root.hosted

    app = shapes.classify(["GRIDZILLA-1.4/WaveGrid/start.sh",
                           "GRIDZILLA-1.4/autorun.sh"])
    assert app and app.id == "app-dir"
    assert app.install[0]["to"] == "WaveGrid"
    assert not app.hosted, "a root app cannot be hosted under a menu"

    selector = shapes.classify(["SD Card Files/autorun.sh",
                                "SD Card Files/firmware/mpselector/app"])
    assert selector and selector.id == "mpselector-firmware"

    assert shapes.classify(["notes.txt", "art.png"]) is None


def test_the_plug_in_class_is_shaped_by_what_runs_not_where_it_goes():
    """Most of the catalogue is plug-ins, and the archive says which kind.

    A `.clap` is a library a host app loads. A package that ships `install.sh`
    instead wants to run as root and register itself in `MPC.settings`, which a
    file copy cannot reproduce, so it gets a shape and no steps.
    """
    from mpcpm import shapes

    stock = shapes.classify(["Plugins/Anvil.clap",
                             "PluginDocs/hdslave Anvil-docs/INSTALL.txt"])
    assert stock and stock.id == "stock-plugin"
    assert [s["mode"] for s in stock.install] == ["file", "tree"]
    assert stock.install[0]["to"] == "Plugins/Anvil.clap"
    # Claims are per file: two plug-ins sharing Plugins/ must not read as a clash.
    assert stock.install[0]["claims"] == ["Plugins/Anvil.clap"]
    assert stock.install[1]["to"] == "PluginDocs/hdslave Anvil-docs"

    melodee = shapes.classify(["Melodee/Plugins/hdslave/hdslave Machine.clap",
                               "Melodee/Plugins/hdslave/hdslave Machine - README.md"])
    assert melodee and melodee.id == "melodee-plugin"
    assert melodee.install[0]["from"] == "Melodee/Plugins/hdslave"
    assert melodee.install[0]["to"] == "Melodee/Plugins/hdslave"
    assert melodee.install[0]["claims"] == [
        "Melodee/Plugins/hdslave/hdslave Machine.clap"]

    installer = shapes.classify([
        "Melodee-Poly-1.0.0/install.sh",
        "Melodee-Poly-1.0.0/portable/Ellic Studio - VST - Melodee Poly/melodee_poly.so",
    ])
    assert installer and installer.id == "plugin-installer"
    assert installer.install == [], "no steps: a copy leaves it unregistered"
    assert installer.as_proposal() == {}, "nothing is written for an installer package"

    # A version wrapper above the destination is dropped, never copied inward.
    wrapped = shapes.classify(["hdslave-Anvil-1.0/Plugins/Anvil.clap",
                               "hdslave-Anvil-1.0/PluginDocs/x-docs/INSTALL.txt"])
    assert wrapped and wrapped.id == "stock-plugin"
    assert wrapped.install[0]["from"] == "hdslave-Anvil-1.0/Plugins/Anvil.clap"
    assert wrapped.install[0]["to"] == "Plugins/Anvil.clap"
    assert wrapped.install[1]["from"] == "hdslave-Anvil-1.0/PluginDocs/x-docs"

    # A data folder with nothing that runs, at the root or under a wrapper.
    folder = shapes.classify(["Clark F - VST - 1604 Drive/1604 Drive.clap",
                              "1604-Drive-User-Guide.md"])
    assert folder and folder.id == "card-folder"
    assert folder.install[0]["from"] == "Clark F - VST - 1604 Drive"
    wrapped = shapes.classify(["Pack-1.0/Samples/kick.wav"])
    assert wrapped and wrapped.install[0]["from"] == "*/Samples"

    # Nothing that boots may be read as a plug-in: the boot slot wins.
    mixed = shapes.classify(["autorun/autorun.sh", "Plugins/Odd.clap"])
    assert mixed and mixed.id == "autorun-fragment"


def test_a_boot_entry_with_no_wrapper_is_not_wildcarded():
    """`*/autorun.sh` matches nothing in an archive that ships it at the root.

    The step has to name the real path: an archive with a version wrapper keeps the
    wildcard, one without it must not, or a correctly read layout installs nothing.
    """
    from mpcpm import shapes

    bare = shapes.classify(["autorun.sh", "autorun/autorun.sh", "autorun/autorun.json"])
    assert bare and bare.id == "autorun-root"
    assert [s["from"] for s in bare.install] == ["autorun", "autorun.sh"]

    wrapped = shapes.classify(["SXL-0.1.0/autorun.sh", "SXL-0.1.0/autorun/autorun.sh"])
    assert wrapped and wrapped.id == "autorun-root"
    assert [s["from"] for s in wrapped.install] == ["*/autorun", "*/autorun.sh"]

    app = shapes.classify(["App/start.sh", "App/autorun.sh", "autorun.sh"])
    assert app and app.id == "app-dir"
    assert [s["from"] for s in app.install] == ["*/App", "autorun.sh"]



def test_a_root_app_can_be_hosted_under_a_menu():
    """GRIDZILLA alone owns the boot slot; nested it must not - that's the whole
    point of modelling `hosted:` instead of telling people to copy folders."""
    from pathlib import Path

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    gridzilla = registry.get("gridzilla")

    assert "@boot" in gridzilla.claims_for(None)
    assert "autorun.sh" in gridzilla.claims_for(None)

    nested = gridzilla.claims_for("sampleboot")
    assert "@boot" not in nested
    assert nested == {"autorun/mods/GRIDZILLA"}
    steps = {s.mode: s.dst for s in gridzilla.steps_for("sampleboot")}
    assert steps["tree"] == "autorun/mods/GRIDZILLA/WaveGrid"
    assert steps["file"] == "autorun/mods/GRIDZILLA/autorun.sh"


def test_a_third_party_report_is_data_not_verification(tmp_path, card, monkeypatch):
    """SampleBoot says a system works. That is evidence, not our install steps."""
    import yaml

    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing")
    doc = yaml.safe_load((tmp_path / "thing.yaml").read_text())
    doc["tested"] = [{"by": "SampleBoot 1.0.6 changelog", "firmware": "1.3.0.12",
                      "url": "https://example.invalid"}]
    (tmp_path / "thing.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))

    registry = Registry.load(tmp_path)
    assert registry.get("thing").tested[0]["firmware"] == "1.3.0.12"
    # ...and the recipe is still exactly as verified as it was before: unchanged.
    assert registry.get("thing").status == "verified"

    app = server.App(registry, card, github=FakeGitHub({}))
    row = next(c for c in app.state()["catalogue"] if c["id"] == "thing")
    assert row["tested"][0]["by"].startswith("SampleBoot")


def test_every_reported_firmware_is_one_the_recipe_claims():
    """A report about a firmware the recipe does not claim is a recipe bug.

    `tested` says "someone else saw this run"; `requires.firmware` says "this is what
    we install onto". When they disagree the page shows evidence for a card the tool
    then refuses, which is how a withdrawn claim creeps back in.
    """
    from pathlib import Path

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    offenders = []
    for recipe in registry:
        claimed = {f.version for f in recipe.firmware_claims}
        for entry in recipe.tested:
            if entry.get("firmware") not in claimed:
                offenders.append(f"{recipe.id}: tested on {entry.get('firmware')!r}, not claimed")
            if not entry.get("by") or not entry.get("url"):
                offenders.append(f"{recipe.id}: a report needs by and url")
    assert not offenders, offenders
    # ...and the field is actually in use, not just wired up.
    assert any(recipe.tested for recipe in registry)


def test_the_page_reads_the_checked_in_layout_inventory(tmp_path, card, monkeypatch):
    """CI classifies layouts into registry/layouts.json; the page shows them."""
    import json as _json

    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing")
    (tmp_path / "layouts.json").write_text(_json.dumps(
        {"thing": {"layout": "autorun-fragment", "checked": "2026-12-07"}}))

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    row = next(c for c in app.state()["catalogue"] if c["id"] == "thing")
    assert row["layout"] == "autorun-fragment"


def test_a_carried_app_is_already_known_to_the_catalogue(tmp_path, card, monkeypatch):
    """`hide installed` drops it, and the row stops offering to carry it again.

    A carried installer has no entry under `installed` (nothing was unpacked on the
    card), so testing only that list left the row in the catalogue with a Carry
    button for something already carried.
    """
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="tool", name="Tool", extra="runs_on: [desktop]")
    state = card.state()
    state.setdefault("staged", {})["tool"] = {"version": "1.2.0",
                                              "file": "_mpcpm/tools/tool.zip"}
    card.save_state(state)

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    row = next(c for c in app.state()["catalogue"] if c["id"] == "tool")
    assert row["staged"] == "1.2.0"
    assert row["recorded"] is True


def test_the_report_block_is_one_function_shared_by_cli_and_page(tmp_path):
    """`mpcpm report` and the page's Report button must not drift apart."""
    from mpcpm import cli, server

    recipe = write_recipe(tmp_path, id="thing", name="Thing", repo="")
    block = cli.report_block(recipe, FakeGitHub({}))

    assert "id: thing" in block
    assert "firmware gate" in block
    assert "what actually happened" in block
    # The page calls the same function - not a second copy of the format.
    assert server.report_block is cli.report_block


def test_a_removed_package_can_be_reinstalled_by_id(tmp_path, card, monkeypatch):
    """The Reinstall button names its id; REMOVED must install, or it is a no-op."""
    from mpcpm import server

    write_recipe(tmp_path, id="thing", name="Thing")
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    state = card.state()
    state.setdefault("removed", {})["thing"] = {"version": "1.0", "files": []}
    card.save_state(state)

    calls = []

    def fake_install(row, card, github, dry_run=False):
        calls.append(row.recipe.id)
        return {"id": row.recipe.id, "ok": True, "files": 1, "version": "1.0"}

    monkeypatch.setattr(server, "install_row", fake_install)
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({"a/b": "1.0"}))

    out = app.sync(["thing"], dry_run=True)
    assert out["ok"] is True, out
    assert calls == ["thing"]

    # ...but "install everything" must not resurrect it.
    assert app.sync([], dry_run=True)["ok"] is True


def test_a_launcher_and_a_root_os_cannot_both_own_the_boot_slot(tmp_path, card):
    """The real card that prompted this: SampleBoot and GRIDZILLA installed
    together, each writing the card's boot entry, with no conflict reported."""
    write_recipe(tmp_path, id="sampleboot", name="SampleBoot", kind="launcher")
    write_recipe(tmp_path, id="gridzilla", name="GRIDZILLA", kind="os")
    registry = Registry.load(tmp_path)

    rows = resolve.evaluate_all(registry, card, FakeGitHub({}))
    problems = resolve.conflicts(rows, card, {"sampleboot", "gridzilla"})
    assert any("boot slot" in p for p in problems), problems
    # And neither claims the slot when hosted under a menu.
    hosted = write_recipe(tmp_path, id="hosted", name="Hosted", kind="os",
                          extra="hosted: {sampleboot: {base: 'autorun/mods/{name}'}}")
    assert "@boot" not in hosted.claims_for("sampleboot")


def test_start_sync_reports_progress_while_it_runs(tmp_path, card, monkeypatch):
    """The page polls a running total instead of waiting on one silent POST."""
    import time

    from mpcpm import server

    write_recipe(tmp_path, id="thing", name="Thing")
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({"a/b": "1.0"}))
    seen = []

    def fake_install(row, card, github, dry_run=False):
        seen.append(app.sync_job["current"])
        time.sleep(0.1)
        return {"id": row.recipe.id, "ok": True, "files": 1, "version": "1.0"}

    monkeypatch.setattr(server, "install_row", fake_install)

    job = app.start_sync(["thing"])
    assert job["running"] is True and job["total"] == 1
    for _ in range(200):
        if not app.sync_job["running"]:
            break
        time.sleep(0.02)

    assert seen == ["thing"], "current names the item being installed"
    assert app.sync_job["done"] == app.sync_job["total"] == 1
    assert app.sync_job["results"][0]["ok"] is True


def test_sync_installs_the_menu_before_the_systems_that_need_it(tmp_path, card, monkeypatch):
    """Ticking a menu and a system together is the normal first run, not a clash."""
    from mpcpm import server

    write_recipe(tmp_path, id="sampleboot", name="SampleBoot", kind="launcher")
    write_recipe(tmp_path, id="system", name="System", kind="os",
                 extra="hosted: {sampleboot: {base: 'autorun/mods/{name}'}}")
    registry = Registry.load(tmp_path)

    installed = []

    def fake_install(row, card, github, dry_run=False):
        installed.append(row.recipe.id)
        state = card.state()
        state["installed"][row.recipe.id] = {
            "version": "1.0", "sha256": "x", "files": [], "installed_at": 0,
            "source_url": "",
            "claims": sorted(row.recipe.claims_for(card.detect_launcher())),
        }
        card.save_state(state)
        if row.recipe.kind == "launcher":
            # The marker file is what makes the next card.detect_launcher() work.
            marker = card.root / "autorun/sampleboot/sampleboot.sh"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("#")
        return {"id": row.recipe.id, "ok": True, "files": 1, "version": "1.0"}

    monkeypatch.setattr(server, "install_row", fake_install)
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})

    app = server.App(registry, card, github=FakeGitHub({"a/b": "1.0"}))
    # System first in the request, menu second: the installer has to reorder.
    result = app.sync(["system", "sampleboot"])

    assert result["ok"] is True, result
    assert installed == ["sampleboot", "system"], "the menu lands before what it hosts"
    assert card.detect_launcher() == "sampleboot"


def test_the_import_button_runs_once_in_the_background(tmp_path, card, monkeypatch):
    """Double-clicking Import must not start two clones, and the page must see it end."""
    import time

    from mpcpm import catalog, server
    from mpcpm import stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing")
    registry = Registry.load(tmp_path)
    calls = []

    def fake_import(reg, **kwargs):
        calls.append(reg.root)
        time.sleep(0.15)
        return {"written": ["a", "b"], "total": 2, "with_repo": 2,
                "skipped_existing": [], "source": "fixture", "out": "fixture"}

    monkeypatch.setattr(catalog, "import_samples", fake_import)

    app = server.App(registry, card, github=FakeGitHub({}))
    assert app.state()["catalogue_hint"]  # nothing imported yet
    assert app.start_import()["running"] is True
    assert app.start_import()["running"] is True  # second click is a no-op

    for _ in range(200):
        if not app.import_job["running"]:
            break
        time.sleep(0.02)
    assert app.import_job["running"] is False
    assert app.import_job["error"] is None
    assert app.import_job["written"] == 2
    assert len(calls) == 1, "one clone, not one per click"
    assert app.registry is not registry, "stale registry would keep serving six packages"


def test_the_import_endpoint_starts_a_job(tmp_path, card, monkeypatch):
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from mpcpm import server

    write_recipe(tmp_path, id="thing", name="Thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    monkeypatch.setattr(app, "start_import", lambda: {"running": True, "written": 0})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/api/import", method="POST",
            data=b"{}", headers={"Content-Type": "application/json"})
        body = json.load(urllib.request.urlopen(req, timeout=10))
        assert body["running"] is True
    finally:
        httpd.shutdown()


def test_the_dashboard_says_when_the_catalogue_was_never_imported(tmp_path, card, monkeypatch):
    """Six recipes in a fresh clone is not six packages in the world."""
    from mpcpm import server
    from mpcpm import stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing")

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    hint = app.state()["catalogue_hint"]
    assert hint and "1 hand-verified" in hint and "mpcpm import" in hint

    # Once drafts have been imported the hint has nothing left to say.
    (tmp_path / "drafts").mkdir()
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    assert app.state()["catalogue_hint"] is None


def test_plan_on_a_bare_card_asks_for_one_menu_instead_of_pairwise_clashes(
        tmp_path, card, monkeypatch, capsys):
    """A bare card made every system look like it collided with both menus."""
    from pathlib import Path

    from mpcpm import cli

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    fake = FakeGitHub({r.repo: "1.0.0" for r in registry if r.repo})
    fake.pick_asset = lambda release, pattern: type(
        "Asset", (), {"name": "pkg.zip", "size": 1_000_000})()
    fake.published_sha256 = lambda release, pattern, asset: None
    monkeypatch.setattr(cli, "GitHub", lambda *a, **k: fake)

    # No --only: plan "everything", which is the case that used to print a clash
    # line per pair.
    assert cli.main(["--card", str(card.root), "plan"]) == 0
    out = capsys.readouterr().out
    assert "want the card root" in out
    assert "--only sampleboot" in out
    assert "clash:" not in out

    # With a menu installed the claim sets are nested, so the real clash is the
    # second menu wanting the same root - that one must still be reported.
    (card.root / "autorun").mkdir(exist_ok=True)
    state = card.state()
    state["installed"]["sampleboot"] = {
        "version": "1.0.6", "sha256": "x", "files": ["autorun/x"],
        "installed_at": 0, "source_url": "", "claims": ["autorun"]}
    card.save_state(state)
    assert cli.main(["--card", str(card.root), "plan", "--only", "mpselector"]) == 0
    err = capsys.readouterr().out
    assert "clash:" in err and "autorun" in err


def test_a_reference_recipe_is_identified_but_never_installed(tmp_path, card):
    """A reference entry identifies something and is never installed. The JJOS
    family was modelled this way before it was dropped; the guard stays tested so
    re-adding a reference family cannot silently become installable."""
    path = tmp_path / "ref-os.yaml"
    path.write_text(
        "id: ref-os\nname: Reference OS\nkind: os\nstatus: reference\n"
        "device: [mpc1000, mpc2500]\n"
        "summary: An OS image, not a card install.\n"
        "notes: os image only\n"
        "source: {type: manual}\n"
        "requires: {firmware: [], hardware: [240x128-screen]}\n"
        "hosts: [jjos-free]\n"
    )
    recipe = Recipe.load(path)
    assert recipe.is_reference and not recipe.verified
    assert recipe.devices == ["mpc1000", "mpc2500"]
    assert recipe.hardware == ["240x128-screen"]
    assert recipe.hosts == ["jjos-free"]

    row = resolve.evaluate(recipe, card, FakeGitHub({}))
    assert row.state == resolve.REVIEW
    assert "os image only" in row.reason


# ------------------------------------------------ cross-device file compatibility
def test_compat_table_answers_jjos_question():
    from pathlib import Path

    from mpcpm import compat

    table = Path(__file__).resolve().parent.parent / "registry/compat/compat.yaml"
    readers = compat.load(table)
    ids = [r.id for r in compat.query(readers, reads="jjos")]
    assert "mpc-simple" in ids and "mpc-600-s" in ids
    assert all(r.device == "mpc-sample" for r in compat.query(readers, device="mpc-sample"))
    assert compat.query(readers, reads="mpc4000")[0].id == "mpc-simple"


def test_runmpc_catalogue_maps_to_entries(tmp_path):
    import json

    from mpcpm.catalog import load_runmpc

    path = tmp_path / "items.json"
    path.write_text(json.dumps([{
        "slug": "thing", "name": "Thing", "category": "app",
        "summary": "does stuff", "devices": ["mpc-sample", "mpc-live"],
        "firmware": "1.3.0.12 or 1.4.0.8", "cost": "paid",
        "links": {"home": "https://github.com/a/b"},
    }]))
    entry = load_runmpc(path)[0]
    assert entry.kind == "os"
    assert entry.repo == "a/b"
    assert entry.price == "paid"
    assert entry.devices == ["mpc-sample", "mpc-live"]
    assert entry.firmware == [{"version": "1.3.0.12"}, {"version": "1.4.0.8"}]


def test_github_repo_parses_the_host_not_a_substring():
    """CWE-20: a link only counts as GitHub if GitHub is its host."""
    from mpcpm.catalog import github_repo

    assert github_repo("https://github.com/a/b") == "a/b"
    assert github_repo("https://github.com/a/b/") == "a/b"
    assert github_repo("https://github.com/a/b.git") == "a/b"
    assert github_repo("https://github.com/a/b/tree/main") == "a/b"
    assert github_repo("https://www.github.com/a/b") == "a/b"
    assert github_repo("github.com/a/b") == "a/b"
    assert github_repo("https://github.com/a") == ""
    assert github_repo("") == ""
    # The substring check the alert was filed against accepted both of these.
    assert github_repo("https://evil.example/github.com/a/b") == ""
    assert github_repo("https://github.com.evil.example/a/b") == ""
    assert github_repo("https://gitlab.com/github.com/a/b") == ""


# ------------------------------------------------ watched manual projects
def test_install_survives_a_filesystem_without_permissions(tmp_path, card, monkeypatch):
    """exFAT has no chmod; an install must not die on a permission error mid-write."""
    from pathlib import Path as _P

    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.sh": b"#!/bin/sh\n"})

    def boom(self, mode):
        raise PermissionError("chmod not supported")

    monkeypatch.setattr(_P, "chmod", boom, raising=False)
    install.apply(recipe, archive, "sha", card, "1.0")
    assert (card.root / "autorun/a.sh").read_bytes() == b"#!/bin/sh\n"


def test_manual_item_without_watch_is_honest_about_it(tmp_path, card):
    path = tmp_path / "x.yaml"
    path.write_text(
        "id: x\nname: X\nkind: mod\nstatus: verified\nsource: {type: manual}\n"
        "requires: {firmware: ['1.4.0.8']}\n"
        "install:\n  - {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}\n"
    )
    row = resolve.evaluate(Recipe.load(path), card, FakeGitHub({}))
    assert row.state == resolve.REVIEW
    assert "manual download" in row.reason
    assert "no page to watch" in row.reason or "install with" in row.reason


def test_watched_manual_item_tracks_its_page(tmp_path, card, monkeypatch):
    from mpcpm import source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    page = tmp_path / "shop.html"
    page.write_text("Ember build 0.15.2 available")
    path = tmp_path / "ember.yaml"
    path.write_text(
        "id: ember\nname: EMBER\nkind: mod\nstatus: draft\n"
        "source: {type: manual}\n"
        f"watch: {{url: '{page}', pattern: 'build ([0-9.]+)'}}\n"
        "requires: {firmware: ['1.4.0.8']}\n"
    )
    recipe = Recipe.load(path)
    assert recipe.watch_url == str(page)
    assert recipe.watch_pattern == "build ([0-9.]+)"

    gh = FakeGitHub({})
    fresh = resolve.evaluate(recipe, card, gh)
    assert fresh.state == resolve.REVIEW
    assert "manual download" in fresh.reason
    assert "page last changed" not in fresh.reason
    # The reading also carries when it was read, so the page can say its age.
    assert fresh.watch_read_at and abs(time.time() - fresh.watch_read_at) < 10

    state = card.state()
    state["installed"]["ember"] = {"version": "0.15.2", "sha256": "x", "files": [],
                                   "installed_at": 0, "source_url": "", "watch": "0.15.2"}
    card.save_state(state)
    current = resolve.evaluate(recipe, card, gh)
    assert current.state == resolve.CURRENT
    assert current.reason == ""

    page.write_text("Ember build 0.16.0 available")
    (tmp_path / "cache" / "watch.json").unlink()
    moved = resolve.evaluate(recipe, card, gh)
    assert moved.state == resolve.UPDATE
    assert "grab the new build" in moved.reason
    assert "page last changed" not in moved.reason


def test_a_dead_watched_page_is_not_retried_on_every_refresh(tmp_path, monkeypatch):
    """One dead shop page must not cost a timeout per UI refresh."""
    from mpcpm import source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs.get("timeout")))
        raise source.httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(source.httpx, "get", fake_get)

    for _ in range(3):
        with pytest.raises(source.SourceError):
            source.watch_token("https://shop.example/build")

    assert len(calls) == 1, "a failed page must be remembered, not fetched again"
    timeout = calls[0][1]
    assert (timeout.connect, timeout.read) == (3.0, 8.0)


def test_a_watch_failure_expires_and_recovers(tmp_path, monkeypatch):
    from mpcpm import source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(source, "WATCH_FAIL_TTL", 0)

    def down(url, **kwargs):
        raise source.httpx.ConnectError("unreachable")

    monkeypatch.setattr(source.httpx, "get", down)
    with pytest.raises(source.SourceError):
        source.watch_token("https://shop.example/build")
    assert source.watch_read("https://shop.example/build") is None

    class Ok:
        status_code = 200
        text = "Ember build 0.16.0 available"

    monkeypatch.setattr(source.httpx, "get", lambda url, **kw: Ok())
    token, display = source.watch_token("https://shop.example/build",
                                        pattern="build ([0-9.]+)")
    assert (token, display) == ("0.16.0", "0.16.0")
    when = source.watch_read("https://shop.example/build")
    assert when and abs(time.time() - when) < 10


def test_state_carries_the_age_of_a_watched_page_reading(tmp_path, card, monkeypatch):
    """The page can only say how stale a watched reading is if state() sends it."""
    from pathlib import Path

    from mpcpm import server as web
    from mpcpm import source
    from mpcpm import stock as stock_module

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    reg_dir = tmp_path / "registry"
    reg_dir.mkdir()
    page = tmp_path / "shop.html"
    page.write_text("Ember build 0.16.0 available")
    (reg_dir / "ember.yaml").write_text(
        "id: ember\nname: EMBER\nkind: mod\nstatus: verified\n"
        "source: {type: manual}\n"
        f"watch: {{url: '{page}', pattern: 'build ([0-9.]+)'}}\n"
        "requires: {firmware: ['1.4.0.8']}\n"
        "install:\n"
        "  - {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}\n"
    )
    app = web.App(Registry.load(reg_dir), card, github=FakeGitHub({}))
    # The warm-up sweep runs behind the request now: wait for it to land, then read.
    st = app.state()
    deadline = time.time() + 3
    while time.time() < deadline:
        rows = {r["id"]: r for r in st["rows"]}
        if rows.get("ember", {}).get("watch_read_at"):
            break
        time.sleep(0.05)
        st = app.state()
    rows = {r["id"]: r for r in st["rows"]}
    assert "ember" in rows
    assert rows["ember"]["manual"] is True
    assert rows["ember"]["watch_read_at"]
    assert abs(time.time() - rows["ember"]["watch_read_at"]) < 15
    # The Catalogue row for a watched manual project is where the age mostly shows
    # (drafts have no Card row), so it carries the same reading and no value line.
    cat = {r["id"]: r for r in st["catalogue"]}
    assert "watch_note" not in cat["ember"]
    assert cat["ember"]["manual"] is True
    assert cat["ember"]["watch_read_at"]
    assert abs(time.time() - cat["ember"]["watch_read_at"]) < 15


def test_open_launches_only_files_this_tool_staged(tmp_path, card, monkeypatch):
    from pathlib import Path

    from mpcpm import server as web

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    app = web.App(registry, card, github=FakeGitHub({}))
    monkeypatch.setattr(web, "_launch", lambda p: "stub-open")

    # Nothing staged for this id.
    with pytest.raises(RegistryError):
        app.open_tool("mp-forge")

    # A staged file inside the tools folder is launched.
    tools = card.root / "_mpcpm" / "tools" / "mp-forge"
    tools.mkdir(parents=True)
    (tools / "MP.Forge_0.1.15_amd64.AppImage").write_bytes(b"x")
    state = card.state()
    state["staged"] = {"mp-forge": {
        "version": "0.1.15", "sha256": "x", "staged_at": 0,
        "file": "_mpcpm/tools/mp-forge/MP.Forge_0.1.15_amd64.AppImage"}}
    card.save_state(state)
    result = app.open_tool("mp-forge")
    assert result["ok"] and result["how"] == "stub-open"

    # A stored path pointing outside the tools folder is refused.
    state["staged"]["mp-forge"]["file"] = "../../etc/passwd"
    card.save_state(state)
    with pytest.raises(RegistryError):
        app.open_tool("mp-forge")


def test_a_carried_installer_leaves_through_the_trash_and_comes_back(card):
    """A carried tool is a file on the card, so it leaves the same way a package does."""
    from mpcpm import install

    tool_folder = card.root / "_mpcpm" / "tools" / "sample-scope"
    tool_folder.mkdir(parents=True)
    archive = tool_folder / "SampleScope-1.2.0-macos.zip"
    archive.write_bytes(b"zip")
    # Opening an installer unpacks it here, and that has to leave with the archive:
    # a removal that took only the zip would strand an unrecorded folder.
    unpacked = tool_folder / "SampleScope.app" / "Contents" / "MacOS" / "SampleScope"
    unpacked.parent.mkdir(parents=True)
    unpacked.write_bytes(b"app")
    state = card.state()
    state["staged"] = {"sample-scope": {
        "version": "1.2.0", "sha256": "abc", "staged_at": 0,
        "file": "_mpcpm/tools/sample-scope/SampleScope-1.2.0-macos.zip"}}
    card.save_state(state)

    out = install.uncarry("sample-scope", card)
    assert out["version"] == "1.2.0" and out["files"] == 2
    assert not archive.exists() and not unpacked.exists(), "the folder moves, not a copy"
    assert not tool_folder.exists(), "the tool's folder goes with it"
    assert "sample-scope" not in (card.state().get("staged") or {})
    assert (card.root / out["trash"]).is_dir()

    trash = [t for t in install.trashed(card) if t["id"] == "sample-scope"]
    assert trash and trash[0]["kind"] == "removed" and trash[0]["version"] == "1.2.0"

    back = install.restore(card, "sample-scope")
    assert back["restored"] == 2
    assert archive.is_file() and unpacked.is_file(), "both the archive and what was unpacked"
    assert card.state()["staged"]["sample-scope"]["version"] == "1.2.0"


def test_uncarrying_something_that_is_not_carried_says_so(card):
    from mpcpm import install

    with pytest.raises(install.InstallError, match="not carried"):
        install.uncarry("mp-forge", card)


def test_reveal_shows_the_file_without_running_it(tmp_path, card, monkeypatch):
    """Open runs a carried installer; Show folder is the answer to "where is it"."""
    from pathlib import Path

    from mpcpm import server as web

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    app = web.App(registry, card, github=FakeGitHub({}))
    shown: list[str] = []
    monkeypatch.setattr(web, "_reveal", lambda p: shown.append(str(p)) or "stub-reveal")

    tools = card.root / "_mpcpm" / "tools" / "sample-scope"
    tools.mkdir(parents=True)
    (tools / "SampleScope-1.2.0-macos.zip").write_bytes(b"x")
    state = card.state()
    state["staged"] = {"sample-scope": {
        "version": "1.2.0", "sha256": "x", "staged_at": 0,
        "file": "_mpcpm/tools/sample-scope/SampleScope-1.2.0-macos.zip"}}
    card.save_state(state)

    result = app.reveal_tool("sample-scope")
    assert result["ok"] and result["how"] == "stub-reveal"
    assert shown and shown[0].endswith("SampleScope-1.2.0-macos.zip")

    # Same refusal as open: a stored path outside the tools folder never reaches it.
    state["staged"]["sample-scope"]["file"] = "../../etc/passwd"
    card.save_state(state)
    before = len(shown)
    with pytest.raises(RegistryError):
        app.reveal_tool("sample-scope")
    assert len(shown) == before


def test_nothing_carried_is_a_message_not_a_launch(tmp_path, card, monkeypatch):
    from pathlib import Path

    from mpcpm import server as web

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")
    app = web.App(registry, card, github=FakeGitHub({}))
    monkeypatch.setattr(web, "_reveal", lambda p: "never")
    with pytest.raises(RegistryError, match="not carried"):
        app.reveal_tool("mp-forge")


# ------------------------------------------------ stock firmware monitor
def test_stock_firmware_parse_and_relation():
    from mpcpm import stock

    html = ('<script>{"mpc-sample":{"name":"MPC Sample","fw":"1.4.0"},'
            '"force":{"name":"Force","fw":"3.10.1"}}</script>')
    models = stock.parse(html)
    assert models["mpc-sample"].version == "1.4.0"
    assert models["force"].name == "Force"

    # A card on 1.4.0.8 is on the 1.4.0 series the source publishes.
    assert stock.series("1.4.0.8") == "1.4.0"
    assert stock.relation("1.4.0.8", "1.4.0") == "current"
    assert stock.relation("1.3.0.12", "1.4.0") == "newer available"
    assert stock.relation(None, "1.4.0") == "unknown"


# ------------------------------------------------ emulator hand-off
def test_emulator_bundle_has_boot_files_and_no_user_data(tmp_path, card):
    import zipfile

    from mpcpm import emulate

    (card.root / "autorun").mkdir(exist_ok=True)
    (card.root / "autorun/autorun.sh").write_text("#!/bin/sh\n")
    (card.root / "firmware/melodee").mkdir(parents=True, exist_ok=True)
    (card.root / "firmware/melodee/autorun.sh").write_text("x")
    (card.root / "Samples").mkdir()
    (card.root / "Samples/kick.wav").write_bytes(b"RIFF")

    paths = emulate.boot_paths(card)
    assert "autorun" in paths and "firmware" in paths
    assert "Samples" not in paths and ".mpcpm" not in paths

    bundle, files, size = emulate.build_bundle(card, tmp_path / "bundle.zip")
    names = zipfile.ZipFile(bundle).namelist()
    assert "autorun/autorun.sh" in names
    assert "firmware/melodee/autorun.sh" in names
    assert not any(n.startswith("Samples/") for n in names)
    assert files >= 2 and size > 0


def test_emulator_preflight_blocks_a_card_with_nothing_to_boot(tmp_path):
    from mpcpm import emulate

    root = tmp_path / "EMPTY"
    root.mkdir()
    empty = Card(root)
    empty.init("1.4.0.8")
    check = emulate.preflight(empty)
    assert check.ok is False
    assert "no autorun" in check.blockers[0]


def test_emulator_preflight_flags_a_1_4_card_against_a_1_3_kit(card):
    from mpcpm import emulate

    (card.root / "autorun").mkdir(exist_ok=True)
    check = emulate.preflight(card)  # card fixture is on 1.4.0.8
    assert check.ok is False
    assert any("1.3.0" in b for b in check.blockers)




# ------------------------------------------------ recipe inspection
def test_inspect_suggests_a_root_system_and_flags_leftovers():
    from mpcpm.inspect import suggest

    result = suggest(["autorun.sh", "autorun/autorun.json", "README.md"])
    targets = [s["to"] for s in result["steps"]]
    assert targets == ["autorun.sh", "autorun"]
    assert any("README" in n for n in result["notes"])


def test_inspect_strips_wrapper_and_marks_user_data():
    from mpcpm.inspect import suggest

    result = suggest(["DFOS/autorun.sh", "DFOS/autorun/a.sh", "DFOS/tracker/song.mo3"])
    steps = {s["to"]: s for s in result["steps"]}
    assert steps["autorun"]["from"] == "DFOS/autorun"
    assert steps["tracker"]["skip_if_exists"] == ["tracker"]
    assert any("wrapper" in n for n in result["notes"])


def test_inspect_flags_installer_shape_and_launcher_furniture():
    from mpcpm.inspect import suggest

    installer = suggest(["autorun.sh"])
    assert any("self-removing" in n for n in installer["notes"])

    furnished = suggest(["x/autorun/a.sh", "x/autorun/mods/Me/sampleboot.inplace",
                         "x/autorun/mods/Me/sampleboot.txt"])
    assert any("inplace" in n for n in furnished["notes"])
    assert any("sampleboot.txt" in n for n in furnished["notes"])


# ------------------------------------------------ local web UI
def test_web_ui_serves_the_dashboard_and_state(tmp_path, card, monkeypatch):
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from pathlib import Path

    from mpcpm import server
    from mpcpm import stock as stock_module
    from mpcpm import resolve as resolve_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    # Watched pages are fetched with a bare httpx.get and a 25 s timeout, so a
    # registry entry with a watch_url would reach the network from a "no network"
    # test - and hang for the full timeout where egress is blackholed instead of
    # refused. Stub the token lookup so the state endpoint stays hermetic.
    monkeypatch.setattr(resolve_module, "watch_token",
                        lambda url, pattern=None, ttl=None: ("tok123456789", "v1"))

    registry = Registry.load(Path(__file__).resolve().parent.parent / "registry")

    # Non-card targets (desktop/browser/docs) only appear in the catalogue via
    # imported drafts, and registry/drafts*/ is gitignored - a fresh clone has
    # none of them. Inject one so this invariant is checked on every checkout
    # instead of only on a working tree that happens to carry generated data.
    import dataclasses

    base = next(r for r in registry if not r.is_reference)
    fixture = dataclasses.replace(base, id="fixture-desktop",
                                  name="Fixture Desktop Tool",
                                  runs_on=["desktop"], repo="vesahc/mpcpm")
    registry._recipes[fixture.id] = fixture

    app = server.App(registry, card, github=FakeGitHub({}))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        page = urllib.request.urlopen(base + "/", timeout=10).read().decode()
        assert "mpcpm" in page and "/api/state" in page

        state = json.load(urllib.request.urlopen(base + "/api/state", timeout=10))
        assert state["card"]["path"] == str(card.root)
        assert state["card"]["firmware"] == "1.4.0.8"
        # The selector picks a stock line; the card still says which build it is on.
        assert state["card"]["series"] == "1.4.x"
        assert isinstance(state["rows"], list)
        # One entry per line, newest first - not one per point build.
        lines = state["firmware_options"]
        assert "1.4.x" in lines and "1.3.x" in lines
        assert all(v.endswith(".x") for v in lines) and len(lines) == len(set(lines))
        assert lines == sorted(lines, key=lambda v: [int(x) if x.isdigit() else 0
                                                    for x in v.split(".")], reverse=True)
        assert isinstance(state["kinds"], list)
        assert state["catalogue"] and all(r["kind"] for r in state["catalogue"])
        assert "trash" in state and "items" in state["trash"]
        assert all("released" in r for r in state["rows"])
        # The page logs this line at boot: it is how a "why is that banner
        # showing" question gets answered with data.
        assert state["build"]["registry"] and state["build"]["recipes"] >= 1
        assert isinstance(state["build"]["drafts"], bool)
        # A catalogue row has to say whether it is on this card or only installable.
        assert all("installed" in c for c in state["catalogue"])
        # The catalogue lists versions and says which rows are card installs.
        assert all("latest" in c and "target" in c for c in state["catalogue"])
        # Every row carries where it came from; the page links the name to it.
        assert all("repo_url" in r and "homepage" in r for r in state["rows"])
        assert any(r["repo_url"] for r in state["rows"])

        # Clearing the trash stays a deliberate CLI act: one named row can go from the
        # page, a list or a wildcard cannot.
        import urllib.error

        req = urllib.request.Request(base + "/api/empty-trash", method="POST",
                                     data=b"{}", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("empty-trash must not be reachable from the page")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
        # The per-row delete exists, and refuses a call that names nothing.
        req = urllib.request.Request(base + "/api/trash-delete", method="POST",
                                     data=b"{}", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("a trash delete must name the row it deletes")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        # Non-card software is listed but marked as not installed here.
        assert any(r["target"] != "card" for r in state["catalogue"])
        assert all(r["target"] in ("card", "desktop", "browser", "docs", "other")
                   for r in state["catalogue"])
        # Every row that has a repo exposes a link.
        assert any(r["repo_url"] for r in state["catalogue"])
        tools = json.load(urllib.request.urlopen(base + "/api/tools", timeout=10))["tools"]
        assert tools and all(t["repo_url"] for t in tools)
        assert all("latest" in t for t in tools)
        # Drafts without a watch page stay out of the dashboard; watched ones show.
        assert all(r["verified"] or r["installed"] for r in state["rows"])
        # A row may only describe something the catalogue knows about (drafts are
        # generated and gitignored, so this must not name a specific one).
        assert all(r["id"] in {c["id"] for c in state["catalogue"]} for r in state["rows"])
        # The page compares these strings, so they must be the bare values.
        assert {r["state"] for r in state["rows"]} <= {
            "current", "update", "new", "held", "review", "unknown", "error"}

        req = urllib.request.Request(
            base + "/api/sync", method="POST",
            data=json.dumps({"ids": ["does-not-exist"]}).encode(),
            headers={"Content-Type": "application/json"})
        answer = json.load(urllib.request.urlopen(req, timeout=10))
        assert answer["ok"] is False
        assert "unknown package" in answer["errors"][0]

        req = urllib.request.Request(
            base + "/api/firmware", method="POST",
            data=json.dumps({"firmware": "1.3.0.12"}).encode(),
            headers={"Content-Type": "application/json"})
        assert json.load(urllib.request.urlopen(req, timeout=10))["ok"] is True
        assert card.firmware == "1.3.0.12"

        # Seed an installed launcher the way the CLI would leave it, then remove it.
        (card.root / "autorun").mkdir(exist_ok=True)
        (card.root / "autorun/mpc-select").write_text("")
        (card.root / "autorun/autorun.sh").write_text("")
        seeded = card.state()
        seeded["installed"]["mpselector"] = {
            "version": "1.3.0", "sha256": "x",
            "files": ["autorun/mpc-select", "autorun/autorun.sh"],
            "installed_at": 0, "source_url": ""}
        card.save_state(seeded)

        req = urllib.request.Request(
            base + "/api/remove", method="POST",
            data=json.dumps({"id": "mpselector"}).encode(),
            headers={"Content-Type": "application/json"})
        removed = json.load(urllib.request.urlopen(req, timeout=10))
        assert removed["ok"] is True
        assert "mpselector" not in card.state()["installed"]
        assert not (card.root / "autorun/mpc-select").exists()
    finally:
        httpd.shutdown()
        httpd.server_close()







def test_the_page_deletes_one_trash_row_and_never_the_whole_trash(tmp_path, card, monkeypatch):
    """The button works over HTTP, and it only ever removes the row it was given."""
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from mpcpm import resolve as resolve_module
    from mpcpm import server as server_module
    from mpcpm import stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    monkeypatch.setattr(resolve_module, "watch_token",
                        lambda url, pattern=None, ttl=None: ("tok", "v1"))

    recipe = write_recipe(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"0123456789"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")
    install.uninstall(recipe, card)
    registry = Registry.load(tmp_path)

    app = server_module.App(registry, card, github=FakeGitHub({}))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_module.make_handler(app))
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(path, body):
        req = urllib.request.Request(base + path, method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    try:
        entries = json.load(urllib.request.urlopen(
            base + "/api/state", timeout=10))["trash"]["entries"]
        # The page sends this back, so it has to be on the row.
        assert len(entries) == 1 and entries[0]["trash"].startswith(".mpcpm/trash/")

        out = post("/api/trash-delete", {"trash": entries[0]["trash"]})
        assert out["ok"] and out["deleted"] == "thing"
        after = json.load(urllib.request.urlopen(base + "/api/state", timeout=10))["trash"]
        assert after["items"] == 0 and after["bytes"] == 0 and after["entries"] == []
        assert card.removed["thing"]["trash"] is None

        # A key that names nothing is answered, not raised at the page.
        missed = post("/api/trash-delete", {"trash": ".mpcpm/trash/nope"})
        assert missed["ok"] is False and "nothing in the trash" in missed["errors"][0]
    finally:
        httpd.shutdown()


def test_a_handler_that_throws_answers_json_and_prints_the_traceback(tmp_path, card,
                                                                   monkeypatch, capsys):
    """The page has nowhere to put a traceback; the terminal is where the reason lives."""
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from mpcpm import resolve as resolve_module
    from mpcpm import server as server_module
    from mpcpm import stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    monkeypatch.setattr(resolve_module, "watch_token",
                        lambda url, pattern=None, ttl=None: ("tok", "v1"))
    write_recipe(tmp_path)
    registry = Registry.load(tmp_path)

    app = server_module.App(registry, card, github=FakeGitHub({}))

    def boom(key):
        raise RuntimeError("the card went away mid-delete")

    monkeypatch.setattr(app, "trash_delete", boom)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_module.make_handler(app))
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            base + "/api/trash-delete", method="POST",
            data=json.dumps({"trash": ".mpcpm/trash/x"}).encode(),
            headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=10)
        assert err.value.code == 500
        body = json.loads(err.value.read())
        assert body["ok"] is False and "went away" in body["errors"][0]
        # Swallowing it into a 500 without printing is how a crash becomes a mystery.
        assert "Traceback" in capsys.readouterr().err
    finally:
        httpd.shutdown()


# --------------------------------------------------------------- parking
def _installed_system(card, rid="thing", folder="autorun/mods/Thing", root_files=False):
    """A card with SampleBoot on it and one OS installed in the menu."""
    (card.root / "autorun/sampleboot").mkdir(parents=True, exist_ok=True)
    (card.root / "autorun/sampleboot/sampleboot.sh").write_text("#!/bin/sh\n")
    base = card.root / folder
    (base / "autorun").mkdir(parents=True, exist_ok=True)
    (base / "autorun.sh").write_text("#!/bin/sh\n")
    (base / "autorun/autorun.sh").write_text("#!/bin/sh\n")
    files = [f"{folder}/autorun.sh", f"{folder}/autorun/autorun.sh"]
    state = card.state()
    state["installed"][rid] = {"version": "0.1.1", "sha256": "0" * 64,
                              "files": files, "installed_at": 0.0, "source_url": None}
    card.save_state(state)
    return base


def test_park_hides_a_system_this_firmware_cannot_run(tmp_path, card):
    """Renamed out of the menu, never deleted, and undoable from the state."""
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.3.0.12"')
    _installed_system(card)
    registry = Registry.load(tmp_path)

    ready, unclear = park.candidates(registry, card, "1.4.0.8")
    assert [c.id for c in ready] == ["thing"] and not unclear

    done, refused = park.park(card, ready, "1.4.0.8")
    assert not refused
    assert done[0]["hidden"] == "autorun/mods/_Thing"
    assert not (card.root / "autorun/mods/Thing").exists()
    # The bytes are still there - this is a rename, not a removal.
    assert (card.root / "autorun/mods/_Thing/autorun/autorun.sh").is_file()
    assert card.parked["thing"]["folder"] == "autorun/mods/Thing"
    # Once hidden it is no longer offered: the menu already ignores it.
    assert park.candidates(registry, card, "1.4.0.8")[0] == []

    back, missing = park.unpark(card)
    assert not missing and back[0]["to"] == "autorun/mods/Thing"
    assert (card.root / "autorun/mods/Thing/autorun.sh").is_file()
    assert card.parked == {}


def test_a_parked_build_keeps_tracking_its_release(tmp_path, card, monkeypatch):
    """Parked means off the menu, not forgotten: a release that runs here is an
    offer, and one that does not is still worth saying out loud."""
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing", firmware='{version: "1.4.0.8", min: "0.2.0"}')
    _installed_system(card)                      # 0.1.1, the build that does not run on 1.4
    registry = Registry.load(tmp_path)
    ready, _ = park.candidates(registry, card, "1.4.0.8")
    park.park(card, ready, "1.4.0.8")

    # The newest release still needs 0.2.0, so the parked row reports no update...
    app = server.App(registry, card, github=FakeGitHub({"a/b": "0.1.1"}))
    row = next(r for r in app.state()["rows"] if r["id"] == "thing")
    assert row["parked"] is True and row["not_compatible"] is True
    assert row["newer"] is None and row["state"] == "held"

    # ...and a release that does run on the card's firmware is an actual update.
    app = server.App(registry, card, github=FakeGitHub({"a/b": "0.2.0"}))
    row = next(r for r in app.state()["rows"] if r["id"] == "thing")
    assert row["state"] == "update" and row["newer"] == "0.2.0"


def test_updating_a_parked_build_unparks_the_folder_first(tmp_path, card, monkeypatch):
    """Install writes the claimed paths, so the hidden folder has to come back -
    otherwise the card ends up with the parked copy *and* a live one beside it."""
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing",
                 firmware='{version: "1.4.0.8", min: "0.2.0"}')
    _installed_system(card)
    registry = Registry.load(tmp_path)
    ready, _ = park.candidates(registry, card, "1.4.0.8")
    park.park(card, ready, "1.4.0.8")
    assert (card.root / "autorun/mods/_Thing").is_dir()

    monkeypatch.setattr(server, "install_row", lambda row, card, github, dry_run=False:
                        {"id": row.recipe.id, "ok": True, "files": 2, "version": "0.2.0"})
    app = server.App(registry, card, github=FakeGitHub({"a/b": "0.2.0"}))
    out = app.sync(["thing"])

    assert out["ok"] is True, out
    assert out["results"][0]["unparked"] is True
    assert card.parked == {}
    assert (card.root / "autorun/mods/Thing").is_dir()
    assert not (card.root / "autorun/mods/_Thing").exists()


def test_a_failed_update_leaves_the_build_parked(tmp_path, card, monkeypatch):
    """Unparking is part of the install: if the download fails, put it back."""
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing",
                 firmware='{version: "1.4.0.8", min: "0.2.0"}')
    _installed_system(card)
    registry = Registry.load(tmp_path)
    ready, _ = park.candidates(registry, card, "1.4.0.8")
    park.park(card, ready, "1.4.0.8")

    def boom(row, card, github, dry_run=False):
        raise install.InstallError("download failed")

    monkeypatch.setattr(server, "install_row", boom)
    app = server.App(registry, card, github=FakeGitHub({"a/b": "0.2.0"}))
    out = app.sync(["thing"])

    assert out["ok"] is False
    assert "thing" in card.parked
    assert (card.root / "autorun/mods/_Thing").is_dir()
    assert not (card.root / "autorun/mods/Thing").exists()


def test_park_leaves_what_the_firmware_runs_alone(tmp_path, card):
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.3.0.12", "1.4.0.8"')
    _installed_system(card)
    ready, unclear = park.candidates(Registry.load(tmp_path), card, "1.4.0.8")
    assert ready == [] and unclear == []


def test_park_refuses_on_a_card_without_sampleboot(tmp_path, card):
    """The `_` hide is SampleBoot's convention: do not invent one for another menu."""
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.3.0.12"')
    _installed_system(card)
    (card.root / "autorun/sampleboot/sampleboot.sh").unlink()
    (card.root / "autorun/sampleboot").rmdir()

    assert "no boot menu" in park.launcher_problem(card)
    ready, unclear = park.candidates(Registry.load(tmp_path), card, "1.4.0.8")
    assert ready == [] and "no boot menu" in unclear[0]
    done, _ = park.park(card, [], "1.4.0.8")
    assert done == [] and (card.root / "autorun/mods/Thing").is_dir()


def test_park_reports_a_system_it_cannot_hide(tmp_path, card):
    """A root install has no menu folder to rename, so it is said, not guessed."""
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.3.0.12"')
    (card.root / "autorun/sampleboot").mkdir(parents=True)
    (card.root / "autorun/sampleboot/sampleboot.sh").write_text("#!/bin/sh\n")
    (card.root / "WaveGrid").mkdir()
    state = card.state()
    state["installed"]["thing"] = {"version": "0.1.1", "sha256": "0" * 64,
                                   "files": ["WaveGrid/autorun.sh"],
                                   "installed_at": 0.0, "source_url": None}
    card.save_state(state)

    ready, unclear = park.candidates(Registry.load(tmp_path), card, "1.4.0.8")
    assert ready == []
    assert "remove it first" in unclear[0]


def test_the_page_offers_parking_from_the_same_list_it_would_write(tmp_path, card, monkeypatch):
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.3.0.12"')
    _installed_system(card)
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    state = app.state()
    assert [c["id"] for c in state["park"]["ready"]] == ["thing"]
    assert state["park"]["problem"] is None

    result = app.park()
    assert result["ok"] and result["parked"][0]["id"] == "thing"
    assert app.state()["park"]["ready"] == []
    assert app.state()["park"]["parked"][0]["id"] == "thing"


def test_park_works_in_the_other_direction(tmp_path, card):
    """`--for` is a target, not a downgrade: 1.4-only builds park on a 1.3 card too."""
    write_recipe(tmp_path, id="thing", name="Thing", firmware='"1.4.0.8"')
    _installed_system(card)
    card.set_firmware("1.3.0.12")
    registry = Registry.load(tmp_path)

    # The target decides, not the card: asked about 1.4 the build is fine...
    ready, _ = park.candidates(registry, card, "1.4.0.8")
    assert ready == []

    # ...and asked about 1.3, the firmware the card is actually on, it is refused.
    ready, _ = park.candidates(registry, card, "1.3.0.12")
    assert [c.id for c in ready] == ["thing"]
    assert "built for 1.4.0.8" in ready[0].reason


# ------------------------------------------------------- checksum provenance
def test_provenance_is_recorded_and_survives_to_the_row(tmp_path, card):
    """"installed" must not read as "verified": say who published the hash."""
    from mpcpm.source import Release

    recipe = write_recipe(tmp_path, firmware='"1.4.0.8"')
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/autorun.sh": b"#!/bin/sh\n"})

    install.apply(recipe, archive, "deadbeef", card, "1.0", checksum_source="none")
    entry = json.loads((card.root / ".mpcpm/state.json").read_text())["installed"]["thing"]
    assert entry["checksum_source"] == "none"
    assert entry["sha256"] == "deadbeef"      # the hash we got, unverified upstream


class _OneRelease:
    """Enough of GitHub for resolve.evaluate: one release, no assets needed."""

    def __init__(self, version="1.0"):
        self.version = version

    def latest_release(self, repo):
        return Release(repo=repo, tag="v" + self.version, version=self.version, assets=[])

    def repo_stats(self, repo):
        return {}


def test_a_release_that_publishes_no_checksum_says_so_on_the_row(tmp_path, card):
    from mpcpm import resolve

    recipe = write_recipe(tmp_path, firmware='"1.4.0.8"')
    registry = Registry.load(tmp_path)
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/autorun.sh": b"#!/bin/sh\n"})
    install.apply(recipe, archive, "deadbeef", card, "1.0", checksum_source="none")

    row = resolve.evaluate(registry.get("thing"), card, _OneRelease("1.0"))
    assert row.installed == "1.0"
    assert row.checksum == "none"

    # An install from before provenance existed is "unknown", not "verified"...
    state = card.state(); state["installed"]["thing"].pop("checksum_source")
    card.save_state(state)
    assert resolve.evaluate(registry.get("thing"), card, _OneRelease("1.0")).checksum is None


# ------------------------------------------------------------ firmware preview
def test_a_preview_answers_for_a_firmware_the_card_is_not_on(tmp_path, card):
    """`plan --firmware 1.3.0.12` on a 1.4 card: the gate asks about 1.3, nothing changes."""
    from mpcpm import resolve

    write_recipe(tmp_path, firmware='"1.3.0.12"')      # this build is 1.3-only
    registry = Registry.load(tmp_path)
    assert card.firmware == "1.4.0.8"

    refused = resolve.evaluate(registry.get("thing"), card, _OneRelease())
    assert refused.state == resolve.HELD
    assert "built for 1.3.0.12" in refused.reason

    allowed = resolve.evaluate(registry.get("thing"), card, _OneRelease(), "1.3.0.12")
    assert allowed.state == resolve.NEW

    # A preview must not report the firmware it was asked about as the card's.
    other = resolve.evaluate(registry.get("thing"), card, _OneRelease(), "1.4.0.8")
    assert other.state == resolve.HELD
    assert "asked about 1.4.0.8" in other.reason and "card is on" not in other.reason

    # The preview is read-only: the card still records 1.4.0.8 afterwards.
    assert card.firmware == "1.4.0.8"


# ------------------------------------------------------- trash in the page
def test_the_page_can_restore_what_it_emptied(tmp_path, card, monkeypatch):
    """Remove moves to the trash; the page offers the undo for each package."""
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    recipe = write_recipe(tmp_path, id="thing", name="Thing")
    archive = make_zip(tmp_path / "r.zip", {"thing-1.0/autorun/a.bin": b"a"})
    install.apply(recipe, archive, "deadbeef", card, "1.0")

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({"a/b": "1.0"}))
    assert app.remove("thing")["ok"] is True

    trash = app.state()["trash"]
    assert trash["items"] == 1
    # A row that says "thing" is not something to recognise on a card page.
    assert trash["entries"][0]["name"] == "Thing"
    assert trash["entries"][0]["bytes"] > 0

    out = app.restore("thing")
    assert out["ok"] is True and out["restored"] == 1
    assert (card.root / "autorun/a.bin").is_file()
    assert app.state()["trash"]["items"] == 0


def test_restoring_something_that_is_not_there_is_a_message_not_a_crash(tmp_path, card, monkeypatch):
    from mpcpm import server

    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path)
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({"a/b": "1.0"}))
    out = app.restore("nothing-here")
    assert out["ok"] is False and "nothing removed" in out["errors"][0]



def test_a_promoted_recipe_shadows_its_generated_draft(tmp_path):
    """Promoting a draft must not break the registry for anyone who imported first.

    The draft stays behind in a gitignored directory, so the same id lands twice.
    That used to stop every command; the committed recipe is the one that counts.
    """
    from mpcpm.registry import Registry

    (tmp_path / "drafts").mkdir()
    recipe = {
        "id": "thing", "name": "Thing", "kind": "mod", "status": "verified",
        "source": {"type": "github", "repo": "a/b", "asset": r"\.zip$"},
        "requires": {"firmware": ["1.4.0.8"]},
        "install": [{"mode": "tree", "from": "autorun", "to": "autorun",
                     "claims": ["autorun"]}],
    }
    draft = dict(recipe, status="draft")
    draft.pop("install")
    (tmp_path / "thing.yaml").write_text(yaml.safe_dump(recipe, sort_keys=False))
    (tmp_path / "drafts" / "thing.yaml").write_text(yaml.safe_dump(draft, sort_keys=False))

    registry = Registry.load(tmp_path)
    assert len(registry) == 1
    assert registry.get("thing").verified, "the committed recipe wins over the draft"

    # Two real recipes with one id is still an error: that is an author mistake.
    (tmp_path / "copy.yaml").write_text(yaml.safe_dump(recipe, sort_keys=False))
    try:
        Registry.load(tmp_path)
    except Exception as exc:            # noqa: BLE001 - the message is the assertion
        assert "duplicate recipe id" in str(exc)
    else:
        raise AssertionError("two committed recipes with one id must not load")


# ------------------------------------------------ the firmware selector's list
def test_the_selector_offers_a_stock_line_once_however_many_builds(tmp_path, card):
    from mpcpm import server

    write_recipe(tmp_path, id="a", firmware='"1.3.0.12", "1.4.0.8"')
    write_recipe(tmp_path, id="b", firmware='"1.3.0.13"')
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    assert app.firmware_options(None) == ["1.4.x", "1.3.x"]
    # The builds are still known: that is what a line resolves back to.
    assert app.firmware_builds() == ["1.4.0.8", "1.3.0.13", "1.3.0.12"]


def test_picking_a_line_records_the_build_this_card_is_on(tmp_path, card):
    from mpcpm import server

    write_recipe(tmp_path, id="a", firmware='"1.3.0.12", "1.4.0.8"')
    write_recipe(tmp_path, id="b", firmware='"1.3.0.13"')
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    # Card is on 1.4.0.8: re-picking its own line must not move it to another build.
    assert app.set_firmware("1.4.x")["firmware"] == "1.4.0.8"
    assert card.firmware == "1.4.0.8"
    # Another line resolves to the newest build anything states for it.
    answer = app.set_firmware("1.3.x")
    assert answer == {"ok": True, "firmware": "1.3.0.13", "series": "1.3.x"}
    assert card.firmware == "1.3.0.13"
    # A point build is still accepted as itself - the CLI and old links do that.
    assert app.set_firmware("1.4.0.8")["firmware"] == "1.4.0.8"


# ------------------------------------------------------ which card is the page on
def test_the_page_lists_the_mounted_cards_and_marks_the_current_one(tmp_path, card,
                                                                  monkeypatch):
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    # The helper is what decides "looks like a card"; the endpoint adds the card
    # being served and removes the duplicate when it is mounted too.
    monkeypatch.setattr(server, "find_mounted_cards", lambda: [other, card.root])
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    data = app.cards()
    assert data["current"] == str(card.root)
    assert [c["path"] for c in data["cards"]] == [str(card.root), str(other.resolve())]
    assert [c["current"] for c in data["cards"]] == [True, False]
    assert data["cards"][1]["firmware"] == "1.3.0.12"
    assert data["cards"][1]["initialised"] is True


def test_switching_cards_reads_the_other_one_without_a_restart(tmp_path, card):
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    (other / "autorun" / "mods").mkdir(parents=True)
    write_recipe(tmp_path, id="thing")
    github = FakeGitHub({})
    app = server.App(Registry.load(tmp_path), card, github=github)

    answer = app.choose_card(str(other))
    assert answer["ok"] is True
    assert app.card.root == other.resolve()
    # The next state request is about the new card, not the old reading.
    assert app.state()["card"]["path"] == str(other.resolve())
    assert app.state()["card"]["firmware"] == "1.3.0.12"


def test_switching_cards_refuses_what_is_not_a_card(tmp_path, card):
    from mpcpm import server

    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    empty = tmp_path / "Downloads"
    empty.mkdir()

    assert app.choose_card(str(tmp_path / "nope"))["ok"] is False
    answer = app.choose_card(str(empty))
    assert answer["ok"] is False
    assert "does not look like a card" in answer["errors"][0]
    # Still on the card it started with.
    assert app.card.root == card.root


def test_switching_cards_waits_for_an_install_to_finish(tmp_path, card):
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    app.sync_job["running"] = True

    answer = app.choose_card(str(other))
    assert answer["ok"] is False
    assert "install is running" in answer["errors"][0]
    assert app.card.root == card.root


def test_the_folder_dialog_is_unavailable_without_a_desktop_session(tmp_path, card):
    """A server over SSH cannot open a window on the machine looking at the page."""
    from mpcpm import server

    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    monkeypatch_platform = None  # noqa: F841 - the check is the answer below
    if __import__("sys").platform != "darwin":
        answer = app.ask_for_card()
        assert answer["ok"] is False
        assert "no desktop session" in answer["errors"][0]


def test_a_folder_chosen_in_the_dialog_becomes_the_card(tmp_path, card):
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    app._ask_for_folder = lambda: (str(other), "picked")

    answer = app.ask_for_card()
    assert answer["ok"] is True
    assert app.card.root == other.resolve()
    assert answer["card"]["firmware"] == "1.3.0.12"


def test_a_cancelled_dialog_switches_nothing(tmp_path, card):
    from mpcpm import server

    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    app._ask_for_folder = lambda: (None, "cancelled")

    assert app.ask_for_card() == {"ok": False, "cancelled": True}
    assert app.card.root == card.root


def test_a_card_that_is_unplugged_is_reported_not_crashed(tmp_path, card):
    """One card at a time: swapping volumes leaves the page pointed at a gone path."""
    from mpcpm import card as card_module
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    assert app.choose_card(str(other))["ok"] is True

    import shutil

    shutil.rmtree(other)
    with pytest.raises(card_module.CardError) as exc:
        app.state()
    assert "is not mounted any more" in str(exc.value)
    # ...and the panel offers nothing, rather than a row that cannot work.
    assert app.cards()["cards"] == []


# ------------------------------------------------- remembered cards, not just mounted
def test_remembered_cards_are_newest_first_and_unique(tmp_path):
    from mpcpm import card as card_module

    a, b = tmp_path / "A", tmp_path / "B"
    for path in (a, b, a):
        card_module.remember_card(path)
    assert [e["path"] for e in card_module.remembered_cards()] == [a.resolve(), b.resolve()]


def test_a_broken_cards_file_is_no_cards(tmp_path):
    from mpcpm import card as card_module

    card_module.CARDS_FILE.write_text("{not json")
    assert card_module.remembered_cards() == []
    # The first version of this file held plain paths, and still reads.
    card_module.CARDS_FILE.write_text('{"cards": [1, "/x/y"]}')
    assert [str(e["path"]) for e in card_module.remembered_cards()] == ["/x/y"]


def test_choosing_a_card_remembers_it_for_next_time(tmp_path, card):
    from mpcpm import card as card_module
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    assert app.choose_card(str(other))["ok"] is True
    assert card_module.remembered_cards()[0]["path"] == other.resolve()


def test_a_card_that_is_not_plugged_in_is_remembered_but_not_offered(tmp_path, card,
                                                                    monkeypatch):
    """One card at a time: an unplugged card is not a choice, only a memory for later."""
    from mpcpm import card as card_module
    from mpcpm import server

    gone = tmp_path / "OLD"
    gone.mkdir()
    Card(gone).init("1.3.0.12")
    card_module.remember_card(gone)
    shutil.rmtree(gone)
    monkeypatch.setattr(server, "find_mounted_cards", lambda: [])
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    # Not a row, because pressing it could not work...
    assert [e["path"] for e in app.cards()["cards"]] == [str(card.root)]
    # ...but the memory survives, so plugging it back in offers it again.
    gone.mkdir()
    Card(gone).init("1.3.0.12")
    assert [e["path"] for e in app.cards()["cards"]] == [str(card.root), str(gone.resolve())]


def test_a_remounted_card_is_the_same_card_at_a_new_path(tmp_path, card, monkeypatch):
    """macOS mounts the same volume as /Volumes/X and later /Volumes/X-1."""
    from mpcpm import card as card_module
    from mpcpm import server

    first = tmp_path / "MPC4GB"
    first.mkdir()
    Card(first).init("1.4.0.8")
    write_recipe(tmp_path, id="thing")
    monkeypatch.setattr(server, "find_mounted_cards", lambda: [first])
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    assert app.choose_card(str(first))["ok"] is True

    # The volume comes back under another name: same card, same id, new path.
    moved = tmp_path / "MPC4GB-1"
    first.rename(moved)
    monkeypatch.setattr(server, "find_mounted_cards", lambda: [moved])
    paths = [c["path"] for c in app.cards()["cards"]]
    assert paths.count(str(moved.resolve())) == 1
    assert str(first.resolve()) not in paths
    # ...and the memory was re-pointed, not duplicated.
    assert [e["path"] for e in card_module.remembered_cards()] == [moved.resolve()]


def test_a_formatted_card_drops_out_of_the_remembered_list(tmp_path, card, monkeypatch):
    from mpcpm import card as card_module
    from mpcpm import server

    old = tmp_path / "OLD"
    old.mkdir()
    Card(old).init("1.3.0.12")
    card_module.remember_card(old, "abc123")
    shutil.rmtree(old)                        # formatted: the volume is there, empty
    old.mkdir()
    monkeypatch.setattr(server, "find_mounted_cards", lambda: [])
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    paths = [c["path"] for c in app.cards()["cards"]]
    assert str(old.resolve()) not in paths
    assert card_module.remembered_cards() == []


def test_forgetting_a_card_touches_only_the_list(tmp_path, card):
    from mpcpm import card as card_module
    from mpcpm import server

    other = tmp_path / "OTHER"
    other.mkdir()
    Card(other).init("1.3.0.12")
    write_recipe(tmp_path, id="thing")
    card_module.remember_card(card.root)          # what `serve` does for its own card
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    assert app.choose_card(str(other))["ok"] is True

    # The card being shown is not something to forget, and neither is a stranger.
    assert app.forget_card(str(other))["ok"] is False
    assert app.forget_card(str(tmp_path / "nowhere"))["ok"] is False
    assert app.forget_card(str(card.root))["ok"] is True
    assert path_of(card_module.remembered_cards())[0] == other.resolve()
    # Nothing on the card changed: its state still names the same firmware.
    assert Card(other).firmware == "1.3.0.12"


def path_of(entries):
    return [e["path"] for e in entries]


# --------------------------------------------------- the header's boot-menu label
def test_the_header_names_the_boot_menu_with_the_recipes_name(tmp_path, card):
    """The page calls it a boot menu; the header showed the raw id instead."""
    from mpcpm import server

    write_recipe(tmp_path, id="sampleboot", name="SampleBoot", kind="launcher")
    (card.root / "autorun" / "sampleboot").mkdir(parents=True)
    (card.root / "autorun" / "sampleboot" / "sampleboot.sh").write_text("#!/bin/sh\n")

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    state = app.state()["card"]
    assert state["launcher"] == "sampleboot"
    assert state["launcher_name"] == "SampleBoot"


def test_the_header_has_no_name_for_a_menu_no_recipe_covers(tmp_path, card):
    from mpcpm import server

    (card.root / "autorun" / "sampleboot").mkdir(parents=True)
    (card.root / "autorun" / "sampleboot" / "sampleboot.sh").write_text("#!/bin/sh\n")
    write_recipe(tmp_path, id="other", name="Other")

    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))
    state = app.state()["card"]
    assert state["launcher"] == "sampleboot"
    assert state["launcher_name"] == ""
# ------------------------------------------- a cached release says how old it is
def test_a_release_from_the_disk_cache_carries_its_read_time(tmp_path, monkeypatch):
    """The page has to say when a value was read, or it reads as current forever."""
    from mpcpm import source as src

    monkeypatch.setattr(src, "CACHE", tmp_path)
    read_at = time.time() - 3600
    (tmp_path / "releases.json").write_text(json.dumps({
        "a/b": {"at": read_at, "tag": "v1.2.0", "version": "1.2.0",
                "published": "2026-12-01T00:00:00Z", "assets": []},
    }))
    release = src.GitHub().cached_release("a/b")
    assert release is not None and release.version == "1.2.0"
    assert release.cached_at == read_at


def test_a_row_carries_when_its_release_was_read(tmp_path, card):
    read_at = time.time() - 7200

    class CachedGitHub:
        def cached_release(self, repo):
            return Release(repo=repo, tag="v1.0", version="1.0", assets=[],
                           cached_at=read_at)

        def cached_stats(self, repo):
            return {}

    recipe = write_recipe(tmp_path)
    row = resolve.evaluate(recipe, card, CachedGitHub(), cached_only=True)
    assert row.cached_at == read_at


def test_a_stale_version_is_marked_in_the_cli(tmp_path, card, capsys):
    """Past a day the row says when the release was read instead of implying live."""
    from mpcpm import cli

    class CachedGitHub:
        def cached_release(self, repo):
            return Release(repo=repo, tag="v1.0", version="1.0", assets=[],
                           cached_at=time.time() - 3 * 86400)

        def cached_stats(self, repo):
            return {}

    recipe = write_recipe(tmp_path)
    row = resolve.evaluate(recipe, card, CachedGitHub(), cached_only=True)
    cli.render([row], card, Registry.load(tmp_path))
    assert "release read 3 days ago" in capsys.readouterr().out
# --------------------------------------------- the recipes the wheel ships with
def test_a_installed_copy_seeds_its_recipes_once(tmp_path, monkeypatch):
    """The wheel carries the recipes; a first run copies them somewhere writable."""
    from mpcpm import registry as reg

    shipped = tmp_path / "share" / "mpcpm" / "registry"
    (shipped / "compat").mkdir(parents=True)
    (shipped / "thing.yaml").write_text("id: thing\n")
    (shipped / "compat" / "compat.yaml").write_text("readers: []\n")
    home = tmp_path / "home"

    monkeypatch.setattr(reg, "checkout_registry_dir", lambda: None)
    monkeypatch.setattr(reg, "shipped_registry_dir", lambda: shipped)
    monkeypatch.setattr(reg.Path, "home", staticmethod(lambda: home))

    target = reg.default_registry_dir()
    assert target == home / ".config" / "mpcpm" / "registry"
    assert (target / "thing.yaml").read_text() == "id: thing\n"
    assert (target / "compat" / "compat.yaml").is_file()

    # Second run: the user's directory is authoritative and is never rewritten,
    # because `import` and hand-written recipes live there too.
    (target / "thing.yaml").write_text("id: thing\nedited: true\n")
    assert reg.default_registry_dir() == target
    assert "edited" in (target / "thing.yaml").read_text()


def test_with_no_checkout_and_no_shipped_copy_nothing_is_created(tmp_path, monkeypatch):
    from mpcpm import registry as reg

    monkeypatch.setattr(reg, "checkout_registry_dir", lambda: None)
    monkeypatch.setattr(reg, "shipped_registry_dir", lambda: None)
    monkeypatch.setattr(reg.Path, "home", staticmethod(lambda: tmp_path))
    assert reg.default_registry_dir() == tmp_path / ".config" / "mpcpm" / "registry"


def test_the_seeded_copy_is_the_verified_set_and_no_drafts(tmp_path):
    """What a fresh install gets: the verified recipes, not a generated draft tree."""
    from mpcpm import registry as reg

    checkout = reg.checkout_registry_dir()
    assert checkout is not None, "this test reads the checkout's registry"
    # What the wheel actually carries: the committed recipes and the compat
    # tables, never the generated drafts directories.
    source = tmp_path / "shipped"
    source.mkdir()
    for path in checkout.glob("*.yaml"):
        shutil.copy2(path, source / path.name)
    shutil.copytree(checkout / "compat", source / "compat")
    target = tmp_path / "registry"

    assert reg.seed_registry(source, target) is True
    seeded = Registry.load(target)
    assert len([r for r in seeded if r.verified]) == 50
    assert not [r for r in seeded if not r.verified]
    assert not (target / "drafts").exists()
    # Never overwrites: the second call is a no-op.
    assert reg.seed_registry(source, target) is False


# ------------------------------------------------------- a token mpcpm keeps
def test_a_token_file_is_read_and_environment_wins(tmp_path, monkeypatch):
    from mpcpm import source as src

    store = tmp_path / "token"
    store.write_text("from-file\n")
    monkeypatch.setattr(src, "TOKEN_FILE", store)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert src.token_from_file() == "from-file"
    assert src.GitHub().token == "from-file"
    monkeypatch.setenv("GITHUB_TOKEN", "from-env")
    assert src.GitHub().token == "from-env"


def test_a_missing_token_file_is_not_an_error(tmp_path, monkeypatch):
    from mpcpm import source as src

    monkeypatch.setattr(src, "TOKEN_FILE", tmp_path / "nope")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert src.token_from_file() is None
    assert src.GitHub().token is None


def test_mpcpm_auth_writes_a_private_file_and_never_echoes_it(tmp_path, monkeypatch,
                                                             capsys):
    from mpcpm import cli
    from mpcpm import source as src

    store = tmp_path / "token"
    monkeypatch.setattr(src, "TOKEN_FILE", store)
    monkeypatch.setattr(cli, "TOKEN_FILE", store)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    assert cli.main(["auth"]) == 0
    assert "no token" in capsys.readouterr().out

    assert cli.main(["auth", "ghp_secret_value"]) == 0
    out = capsys.readouterr().out
    assert "ghp_secret_value" not in out
    assert store.read_text().strip() == "ghp_secret_value"
    assert store.stat().st_mode & 0o777 == 0o600

    assert cli.main(["auth"]) == 0
    out = capsys.readouterr().out
    assert str(store) in out and "ghp_secret_value" not in out


# ----------------------------------------------------- a token from the page
def test_the_page_can_save_a_token_and_reports_where_it_came_from(tmp_path, monkeypatch):
    from mpcpm import server
    from mpcpm import source as src

    store = tmp_path / "token"
    monkeypatch.setattr(src, "TOKEN_FILE", store)
    monkeypatch.setattr(server, "TOKEN_FILE", store)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    write_recipe(tmp_path, id="thing")
    app = server.App(Registry.load(tmp_path), card, github=FakeGitHub({}))

    assert app.token_info() == {"source": ""}
    assert app.save_token("   ")["ok"] is False

    answer = app.save_token("ghp_from_the_page")
    assert answer["ok"] is True
    assert store.read_text().strip() == "ghp_from_the_page"
    assert store.stat().st_mode & 0o777 == 0o600
    assert app.token_info() == {"source": str(store)}
    # The answer carries the path, never the token.
    assert "ghp_from_the_page" not in str(answer)
# ------------------------------------------------- a card mounted read-only
def test_a_read_only_card_is_a_sentence_not_a_traceback(tmp_path, card):
    """macOS mounts a card read-only after an unclean eject; the first write used to
    raise OSError from the middle of the backup."""
    import os

    from mpcpm import install as install_module

    archive = make_zip(tmp_path / "thing.zip", {"thing/autorun/app.bin": "x"})
    recipe = write_recipe(tmp_path, id="thing")
    # `.mpcpm` is where the probe writes: making it read-only stands in for the whole
    # volume being mounted that way, which is what macOS does after an unclean eject.
    state_dir = card.root / ".mpcpm"
    state_dir.chmod(0o555)
    try:
        with pytest.raises(install_module.InstallError) as exc:
            install_module.apply(recipe, archive, "sha", card, "1.0")
        message = str(exc.value)
        assert "cannot be written to" in message
        assert "write protection" in message
    finally:
        state_dir.chmod(0o755)


# ------------------------------------------ one package, a build per firmware line
VARIANT_RECIPE = """
id: {id}
name: {name}
kind: mod
status: verified
summary: test
source:
  type: github
  repo: i/m
  asset: ^minimod-1\\.4-standard\\.zip$
requires:
  firmware: ["1.4.0.8"]
variants:
{variants}
install:
- {{mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}}
"""

MINIMOD_VARIANTS = """- firmware: ["1.4.0.8"]
  asset: ^minimod-1\\.4-standard\\.zip$
  label: 1.4 build
- firmware: ["1.3.0.12"]
  asset: ^minimod-1\\.3-standard\\.zip$
  label: 1.3 build"""

PINNED_VARIANTS = """- firmware: ["1.4.0.8"]
  asset: ^OS-.*\\.zip$
  label: 1.4 build
- firmware: ["1.3.0.12"]
  release: v1.6D
  asset: ^OS-.*\\.zip$
  label: 1.3 build"""


def write_variant_recipe(tmp_path, id="thing", variants=MINIMOD_VARIANTS):
    path = tmp_path / f"{id}.yaml"
    path.write_text(VARIANT_RECIPE.format(id=id, name="Thing", variants=variants))
    return Recipe.load(path)


class VariantGitHub:
    """Releases keyed by tag, so a pin and the newest release can differ."""

    def __init__(self, repo, releases, latest):
        self.repo = repo
        self.releases = releases
        self.latest = latest
        self.asked = []

    def latest_release(self, repo):
        return self.releases[self.latest]

    def release_at(self, repo, tag):
        self.asked.append(tag)
        return self.releases[tag]

    def cached_release(self, repo):
        return self.releases.get(self.latest)

    def cached_release_at(self, repo, tag):
        return self.releases.get(tag)

    def repo_stats(self, repo):
        return {}

    from mpcpm.source import GitHub as _GitHub

    pick_asset = _GitHub.pick_asset      # pure: pattern against the release's assets

    def published_sha256(self, release, pattern, asset):
        return None


def _release(version, *assets):
    from mpcpm.source import Asset

    return Release(repo="i/m", tag="v" + version, version=version,
                   assets=[Asset(name=a, url="https://example/" + a, size=1) for a in assets])


def test_variants_pick_the_build_for_the_cards_own_line(tmp_path):
    recipe = write_variant_recipe(tmp_path)
    assert recipe.asset_for("1.4.0.8") == r"^minimod-1\.4-standard\.zip$"
    assert recipe.asset_for("1.3.0.12") == r"^minimod-1\.3-standard\.zip$"
    # A point build inside a line still resolves to that line's build.
    assert recipe.asset_for("1.3.0.11") == r"^minimod-1\.3-standard\.zip$"
    assert recipe.variant_label_for("1.3.0.12") == "1.3 build"
    # The union of the variants is what the gate reads.
    assert {r.version for r in recipe.firmware_claims} == {"1.4.0.8", "1.3.0.12"}


def test_a_line_with_no_variant_is_held_and_the_reason_names_the_lines(tmp_path, card):
    recipe = write_variant_recipe(tmp_path)
    card.record_firmware("1.5.0.2")
    github = VariantGitHub("i/m", {"latest": _release("0.12.0", "minimod-1.4-standard.zip")},
                           "latest")
    row = resolve.evaluate(recipe, card, github)
    assert row.state == resolve.State.HELD
    assert "1.4.0.8" in row.reason and "1.3.0.12" in row.reason


def test_a_1_3_card_is_judged_by_its_own_build_not_the_newest_one(tmp_path, card):
    """MINIMOD's shape: one release, one asset per line."""
    recipe = write_variant_recipe(tmp_path)
    card.record_firmware("1.3.0.12")
    github = VariantGitHub("i/m", {"latest": _release(
        "0.12.0", "minimod-1.3-standard.zip", "minimod-1.4-standard.zip")}, "latest")

    row = resolve.evaluate(recipe, card, github)
    assert row.state == resolve.State.NEW
    assert row.asset == r"^minimod-1\.3-standard\.zip$"
    assert "1.3 build" in row.reason
    asset = github.pick_asset(github.latest_release("i/m"), row.asset)
    assert asset.name == "minimod-1.3-standard.zip"


def test_a_pinned_variant_is_compared_against_its_own_release(tmp_path, card):
    """MPC 600 S's shape: 1.6D for 1.3, 2.1A for 1.4, as different releases."""
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    assert recipe.release_pin_for("1.4.0.8") is None
    assert recipe.release_pin_for("1.3.0.12") == "v1.6D"
    assert recipe.pinned_tags == ["v1.6D"]

    releases = {"v1.6D": _release("1.6D", "OS-1.6D.zip"),
                "v2.1A": _release("2.1A", "OS-2.1A.zip")}
    github = VariantGitHub("i/m", releases, "v2.1A")

    card.record_firmware("1.3.0.12")
    row = resolve.evaluate(recipe, card, github)
    # 1.6D is the newest release this card can run: nothing is "available".
    assert row.latest == "1.6D"
    assert row.state == resolve.State.NEW
    assert github.asked == ["v1.6D"]

    card.record_firmware("1.4.0.8")
    github.asked.clear()
    row = resolve.evaluate(recipe, card, github)
    assert row.latest == "2.1A"
    assert row.release_tag is None


def test_install_fetches_the_build_the_row_was_judged_on(tmp_path, card):
    """The install has to use the pinned release and asset, not the newest release."""
    from mpcpm import cli

    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    releases = {"v1.6D": _release("1.6D", "OS-1.6D.zip"),
                "v2.1A": _release("2.1A", "OS-2.1A.zip")}
    github = VariantGitHub("i/m", releases, "v2.1A")
    card.record_firmware("1.3.0.12")
    row = resolve.evaluate(recipe, card, github)

    result = cli.install_row(row, card, github, dry_run=True)
    assert result["version"] == "1.6D"
    assert result["asset"] == "OS-1.6D.zip"


def test_a_variant_without_firmware_is_refused(tmp_path):
    bad = """- asset: ^x\\.zip$"""
    with pytest.raises(RegistryError):
        write_variant_recipe(tmp_path, variants=bad)


VARIANT_STEPS_RECIPE = """
id: hs
name: HS
kind: launcher
status: verified
summary: test
source:
  type: github
  repo: i/h
  asset: ^hs-.*\\.zip$
requires:
  firmware: ["1.4.0.8"]
variants:
- firmware: ["1.3.0.12"]
  asset: ^hs-1\\.3\\.zip$
  label: 1.3 build
  install:
  - {mode: tree, from: autorun, to: autorun, claims: ['autorun']}
- firmware: ["1.4.0.8"]
  asset: ^hs-1\\.4\\.zip$
  label: 1.4 build
  install:
  - {mode: file, from: autorun.sh, to: autorun.sh, claims: ['autorun.sh']}
  - {mode: tree, from: boot, to: boot, claims: ['boot']}
  - {mode: tree, from: os, to: os, claims: ['os']}
install:
- {mode: tree, from: autorun, to: autorun, claims: ['autorun']}
"""


def test_a_variant_can_replace_the_install_steps_for_its_line(tmp_path, card):
    """HS Boot's shape: one line's archive is a tree, the other's is root files."""
    import dataclasses

    from mpcpm import install as install_module

    path = tmp_path / "hs.yaml"
    path.write_text(VARIANT_STEPS_RECIPE)
    recipe = Recipe.load(path)

    assert [s.dst for s in recipe.steps_for(None, "1.3.0.12")] == ["autorun"]
    assert [s.dst for s in recipe.steps_for(None, "1.4.0.8")] == [
        "autorun.sh", "boot", "os"]
    # Without a firmware the recipe's own steps are the fallback.
    assert [s.dst for s in recipe.steps_for(None)] == ["autorun"]
    # Claims follow the line: a 1.4 card is not made to clash on autorun/.
    assert recipe.claims_for(None, "1.3.0.12") == {"autorun", "@boot"}
    assert recipe.claims_for(None, "1.4.0.8") == {
        "autorun.sh", "boot", "os", "@boot"}
    assert recipe.claims_for(None) == {"autorun", "autorun.sh", "boot", "os", "@boot"}
    assert set(recipe.install_destinations) == {"autorun", "autorun.sh", "boot", "os"}

    # Hosting remaps the variant's own steps, not the recipe's default ones.
    recipe = dataclasses.replace(recipe, hosted={"mpselector": {"base": "firmware/{id}"}})
    assert [s.dst for s in recipe.steps_for("mpselector", "1.4.0.8")] == [
        "firmware/hs/autorun.sh", "firmware/hs/boot", "firmware/hs/os"]
    assert recipe.claims_for("mpselector", "1.4.0.8") == {"firmware/hs"}

    # The install itself follows the card's line.
    card.record_firmware("1.4.0.8")
    archive = make_zip(tmp_path / "hs-1.4.zip", {
        "autorun.sh": b"#!/bin/sh\n", "boot/hsboot": b"bin", "os/README.txt": b"os"})
    changes = install_module.plan(recipe, archive, card, "1.0")
    assert {c.rel for c in changes} == {"autorun.sh", "boot/hsboot", "os/README.txt"}
    install_module.apply(recipe, archive, "deadbeef", card, "1.0")
    assert (card.root / "autorun.sh").exists()
    assert (card.root / "boot/hsboot").exists()
    assert (card.root / "os/README.txt").exists()
    assert not (card.root / "autorun").exists()


def test_a_variant_install_without_claims_is_refused(tmp_path):
    bad = """- firmware: ["1.4.0.8"]
  asset: ^x\\.zip$
  install:
  - {mode: tree, from: autorun, to: autorun}"""
    with pytest.raises(RegistryError):
        write_variant_recipe(tmp_path, variants=bad)


def test_hs_boot_is_recognised_as_the_launcher_on_both_lines(tmp_path):
    """HS Boot lays its files out differently on 1.3 and 1.4; either identifies it."""
    for rels in (("autorun/boot/hsboot", "autorun/autorun.json"),
                 ("boot/hsboot", "autorun.json")):
        root = tmp_path / ("card-" + rels[1].replace("/", "-"))
        for rel in rels:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        assert Card(root).detect_launcher() == "hs-boot"
    bare = tmp_path / "bare"
    (bare / "autorun").mkdir(parents=True)
    assert Card(bare).detect_launcher() is None


def test_a_pinned_line_says_it_is_pinned_and_names_the_release_it_trails(tmp_path, card):
    """A pin is not "up to date": the row names the tag and what upstream has reached."""
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    releases = {"v1.6D": _release("1.6D", "OS-1.6D.zip"),
                "v2.1A": _release("2.1A", "OS-2.1A.zip")}
    github = VariantGitHub("i/m", releases, "v2.1A")

    assert resolve.pin_summary(recipe) == "1.4.x follows latest, 1.3.x pinned to v1.6D"
    assert resolve.pin_summary(recipe, "2.1A") == (
        "1.4.x follows latest, 1.3.x pinned to v1.6D (upstream is at 2.1A)")

    card.record_firmware("1.3.0.12")
    row = resolve.evaluate(recipe, card, github)
    assert row.pin == "v1.6D"
    # 2.1A is newer than the pinned 1.6D, so the pinned line trails upstream.
    assert row.pin_behind == "2.1A"

    # The 1.4 line follows latest: it is not pinned and trails nothing.
    card.record_firmware("1.4.0.8")
    row = resolve.evaluate(recipe, card, github)
    assert row.pin is None and row.pin_behind is None


def test_a_pinned_line_reads_its_behind_warning_from_the_cache_too(tmp_path, card):
    """The page is cache-only; the warning has to come from cached releases."""
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    releases = {"v1.6D": _release("1.6D", "OS-1.6D.zip"),
                "v2.1A": _release("2.1A", "OS-2.1A.zip")}
    github = VariantGitHub("i/m", releases, "v2.1A")
    card.record_firmware("1.3.0.12")
    row = resolve.evaluate(recipe, card, github, cached_only=True)
    assert row.pin == "v1.6D" and row.pin_behind == "2.1A"


def test_the_page_state_carries_the_pin_for_rows_and_catalogue(tmp_path, card, monkeypatch):
    from mpcpm import server, stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    releases = {"v1.6D": _release("1.6D", "OS-1.6D.zip"),
                "v2.1A": _release("2.1A", "OS-2.1A.zip")}
    github = VariantGitHub("i/m", releases, "v2.1A")
    card.record_firmware("1.3.0.12")
    app = server.App(Registry.load(tmp_path), card, github=github)
    state = app.state()
    row = next(r for r in state["rows"] if r["id"] == "thing")
    assert row["pin"] == "1.4.x follows latest, 1.3.x pinned to v1.6D (upstream is at 2.1A)"
    assert row["pin_behind"] == "2.1A"
    entry = next(r for r in state["catalogue"] if r["id"] == "thing")
    assert entry["pin"] == row["pin"] and entry["pin_behind"] == "2.1A"


def test_a_pin_shared_by_every_line_reads_as_one_sentence(tmp_path):
    """HS Boot pins both lines to the same preview; that is one sentence, not two."""
    recipe = write_variant_recipe(tmp_path, variants="""- firmware: ["1.4.0.8"]
  release: v0.3.0
  asset: ^x\\.zip$
- firmware: ["1.3.0.12"]
  release: v0.3.0
  asset: ^x\\.zip$""")
    assert resolve.pin_summary(recipe) is None
    assert resolve.pin_summary(recipe, "0.4.0") == "pinned to v0.3.0 (upstream is at 0.4.0)"


# ------------------------------------------ setting, moving and removing a pin
PLAIN_PIN_RECIPE = """# One archive for both lines: the project states both stock builds.
id: plain
name: Plain
kind: os
status: verified
summary: test
source:
  type: github
  repo: i/p
  asset: ^plain-.*\\.zip$
requires:
  firmware:
  - 1.4.0.8
  - 1.3.0.12
notes: pinned by hand in a test
install:
- {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}
"""


def _write_text(tmp_path, text, name="plain"):
    path = tmp_path / f"{name}.yaml"
    path.write_text(text)
    return Recipe.load(path)


class PinGitHub:
    """Answers release lookups from a dict of tag → Release."""

    def __init__(self, releases):
        self.releases = releases
        self.asked = []

    def release_at(self, repo, tag):
        self.asked.append(tag)
        if tag not in self.releases:
            raise SourceError(f"https://api.github.com/repos/{repo}/releases/tags/{tag}: not found")
        return self.releases[tag]

    def latest_release(self, repo, refresh=False):
        raise AssertionError("the pin commands should not need the newest release")

    def newest_matching_release(self, repo, pattern):
        hits = [r for r in self.releases.values()
                if any(re.search(pattern, a.name) for a in r.assets)]
        return max(hits, key=lambda r: source_version_key(r.version)) if hits else None


def source_version_key(version):
    from mpcpm.source import version_key

    return version_key(version)


def _release_listing(calls=None):
    """A fake GitHub HTTP layer serving a release list and per-tag lookups."""

    class Resp:
        def __init__(self, payload, status=200):
            self.status_code = status
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    payloads: list = []

    def fake_get(url, **kwargs):
        if calls is not None:
            calls.append(url)
        if "/releases/tags/" in url:
            want = url.rsplit("/", 1)[-1]
            for rel in payloads:
                tag = rel["tag_name"]
                if tag == want or tag.lstrip("vV") == want.lstrip("vV"):
                    return Resp(rel)
            return Resp({"message": "Not Found"}, 404)
        if "/releases?" in url:
            return Resp(payloads)
        raise AssertionError(url)

    return fake_get, payloads


def _rel(tag, *assets, draft=False):
    return {"tag_name": tag, "draft": draft, "published_at": "2026-12-01T00:00:00Z",
            "assets": [{"name": a, "browser_download_url": f"https://example/{a}", "size": 1}
                       for a in assets]}


def test_pinning_a_line_adds_a_variants_block_and_leaves_the_other_line_alone(tmp_path):
    """A recipe with no variants gets the minimum block: the pinned line and its sibling."""
    recipe = _write_text(tmp_path, PLAIN_PIN_RECIPE)
    assert recipe.variants == []

    text = pins.pin_text(recipe, "1.3.x", "v1.5")
    pinned = _write_text(tmp_path, text)
    assert pinned.release_pin_for("1.3.0.12") == "v1.5"
    assert pinned.release_pin_for("1.4.0.8") is None
    assert {r.version for r in pinned.firmware_claims} == {"1.4.0.8", "1.3.0.12"}
    assert resolve.pin_summary(pinned) == "1.4.x follows latest, 1.3.x pinned to v1.5"

    # The block sits after requires:, as the registry's own recipes keep it, and
    # every line outside it - the header comment, notes:, install: - is untouched.
    assert "# One archive for both lines" in text
    assert "notes: pinned by hand in a test" in text
    head, _, rest = text.partition("variants:")
    assert head.rstrip().endswith("- 1.3.0.12")
    assert "install:\n- {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}" in rest
    assert rest.split("\nnotes:", 1)[0] == (
        "\n- firmware: [1.4.0.8]\n- firmware: [1.3.0.12]\n  release: v1.5")


def test_the_variants_block_a_pin_adds_is_removed_with_that_pin(tmp_path):
    """Pin then unpin on a recipe that had no variants restores the file as it was."""
    recipe = _write_text(tmp_path, PLAIN_PIN_RECIPE)
    text = pins.pin_text(recipe, "1.3.x", "v1.5")
    _write_text(tmp_path, text)
    again = pins.unpin_text(_write_text(tmp_path, text), "1.3.x")
    assert again == PLAIN_PIN_RECIPE


def test_a_requires_entry_with_a_minimum_survives_the_scaffold(tmp_path):
    """A per-build minimum the recipe wrote is not flattened when the block is added."""
    text = PLAIN_PIN_RECIPE.replace(
        "  - 1.4.0.8\n", "  - version: 1.4.0.8\n    min: v0.8.0+\n")
    recipe = _write_text(tmp_path, text)
    pinned = _write_text(tmp_path, pins.pin_text(recipe, "1.3.x", "v1.5"))
    req = pinned.requirement_for("1.4.0.8")
    assert req is not None and req.min_release == "v0.8.0+"
    assert pinned.release_pin_for("1.3.0.12") == "v1.5"
    assert pinned.release_pin_for("1.4.0.8") is None


def test_moving_a_line_pin_touches_only_that_variants_tag(tmp_path):
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    text = recipe.path.read_text()
    moved = _write_text(tmp_path, pins.pin_text(recipe, "1.3.x", "v1.7"))
    assert moved.release_pin_for("1.3.0.12") == "v1.7"
    assert moved.release_pin_for("1.4.0.8") is None

    # The 1.4 variant still carries its own asset and label, and no tag.
    old_14 = "- firmware: [\"1.4.0.8\"]\n  asset: ^OS-.*\\.zip$\n  label: 1.4 build"
    assert old_14 in text
    assert "- firmware: [1.4.0.8]\n  asset: ^OS-.*\\.zip$\n  label: 1.4 build" in moved.path.read_text()
    # And the label and asset on the pinned variant survived too.
    assert moved.variant_label_for("1.3.0.12") == "1.3 build"
    assert moved.asset_for("1.3.0.12") == r"^OS-.*\.zip$"


def test_unpinning_one_line_keeps_the_other_lines_pin(tmp_path):
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    freed = _write_text(tmp_path, pins.unpin_text(recipe, "1.3.x"))
    assert freed.release_pin_for("1.3.0.12") is None
    assert freed.variant_label_for("1.3.0.12") == "1.3 build"
    # A per-line build statement stays in the recipe as a variants block, with no
    # pin left to summarise: both lines follow latest.
    assert freed.variants and freed.pinned_tags == []
    assert resolve.pin_summary(freed) is None


def test_pinning_one_line_of_a_shared_pin_splits_the_variant(tmp_path):
    """One variant on both lines (hdslave Reverie) splits so the other line keeps its tag."""
    recipe = write_variant_recipe(tmp_path, variants="""- firmware: ["1.3.0.12", "1.4.0.8"]
  release: v0.6.9
  asset: ^Reverie-.*-MPC-Sample\\.zip$
  label: MPC Sample build""")
    split = _write_text(tmp_path, pins.pin_text(recipe, "1.3.x", "v0.7.0"))
    assert split.release_pin_for("1.3.0.12") == "v0.7.0"
    assert split.release_pin_for("1.4.0.8") == "v0.6.9"
    assert split.asset_for("1.3.0.12") == r"^Reverie-.*-MPC-Sample\.zip$"
    assert resolve.pin_summary(split) == (
        "1.4.x pinned to v0.6.9, 1.3.x pinned to v0.7.0")


def test_unpinning_one_line_of_a_shared_pin_frees_only_that_line(tmp_path):
    recipe = write_variant_recipe(tmp_path, variants="""- firmware: ["1.3.0.12", "1.4.0.8"]
  release: v0.6.9
  asset: ^Reverie-.*-MPC-Sample\\.zip$
  label: MPC Sample build""")
    split = _write_text(tmp_path, pins.unpin_text(recipe, "1.3.x"))
    assert split.release_pin_for("1.3.0.12") is None
    assert split.release_pin_for("1.4.0.8") == "v0.6.9"
    assert split.variant_label_for("1.3.0.12") == "MPC Sample build"


def test_a_pin_refuses_a_line_the_recipe_does_not_claim(tmp_path):
    one_line = _write_text(tmp_path, PLAIN_PIN_RECIPE.replace(
        "  - 1.4.0.8\n  - 1.3.0.12\n", "  - 1.4.0.8\n"), name="one-line")
    with pytest.raises(RegistryError) as exc:
        pins.resolve_line(one_line, "1.3")
    assert "does not claim 1.3.x" in str(exc.value) and "1.4.x" in str(exc.value)
    # A series name, a point build and the x-suffix all arrive at the same line.
    assert pins.resolve_line(one_line, "1.4.0.8") == "1.4.x"
    assert pins.resolve_line(one_line, "1.4.x") == "1.4.x"
    assert pins.resolve_line(one_line, "1.4") == "1.4.x"
    with pytest.raises(RegistryError):
        pins.resolve_line(one_line, "1banana")


def test_a_pin_refuses_a_tag_that_publishes_no_build_for_the_line(tmp_path):
    recipe = _write_text(tmp_path, PLAIN_PIN_RECIPE)
    github = PinGitHub({"v1.5": _release("1.5", "plain-1.5.dmg")})
    with pytest.raises(RegistryError) as exc:
        pins.check_tag(recipe, "1.3.x", "v1.5", github)
    assert "no build for 1.3.x" in str(exc.value) and "plain-1.5.dmg" in str(exc.value)
    # A tag the repo does not have is not written either.
    with pytest.raises(SourceError):
        pins.check_tag(recipe, "1.3.x", "v9.9", github)
    # A tag whose asset matches the line's pattern is accepted and its canonical tag returned.
    ok = PinGitHub({"v1.5": _release("1.5", "plain-1.5.zip")})
    assert pins.check_tag(recipe, "1.3.x", "v1.5", ok).tag == "v1.5"


def test_latest_pin_lookup_picks_the_newest_release_with_a_build_for_the_line(tmp_path, monkeypatch):
    """Reverie's shape: the newest tag is an SP-16 build, so the lookup must skip it."""
    from mpcpm import source

    calls: list = []
    fake_get, payloads = _release_listing(calls)
    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(source.httpx, "get", fake_get)
    payloads += [
        _rel("v0.9.0", "Reverie-0.9-SP16.zip"),
        _rel("v0.7.0", "Reverie-0.7-MPC-Sample.zip", "SHA256SUMS.txt"),
        _rel("v0.6.9", "Reverie-0.6.9-MPC-Sample.zip"),
        _rel("v9.9.9", "Reverie-9.9-MPC-Sample.zip", draft=True),
    ]
    github = source.GitHub(token="test-token")
    recipe = _write_text(tmp_path, PLAIN_PIN_RECIPE.replace(
        "asset: ^plain-.*\\.zip$", "asset: ^Reverie-.*-MPC-Sample\\.zip$"), name="rev")
    got = pins.newest_tag(recipe, "1.3.x", github)
    assert got.tag == "v0.7.0" and got.version == "0.7.0"

    # The release list is cached: a second instance reads it without a request.
    before = len(calls)
    again = source.GitHub(token="test-token").cached_newest_matching(
        "i/p", r"^Reverie-.*-MPC-Sample\.zip$")
    assert again is not None and again.tag == "v0.7.0"
    assert len(calls) == before


def test_latest_pin_refuses_when_the_release_tag_is_the_only_line_discriminator(tmp_path):
    """MPC 600 S ships one asset pattern for both lines; the newest match is the 1.4 build."""
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    github = PinGitHub({"v1.7": _release("1.7", "OS-1.7.zip")})
    with pytest.raises(RegistryError) as exc:
        pins.newest_tag(recipe, "1.3.x", github)
    assert "--release" in str(exc.value) and "1.4.x" in str(exc.value)
    assert github.asked == []


def test_pin_latest_is_allowed_when_each_line_has_its_own_asset_pattern(tmp_path):
    """MINIMOD's shape: the 1.3 pattern names 1.3's build, so the lookup can pin it."""
    recipe = write_variant_recipe(tmp_path, variants=MINIMOD_VARIANTS)
    github = PinGitHub({"v0.12.0": _release("0.12.0", "minimod-1.3-standard.zip",
                                            "minimod-1.4-standard.zip"),
                        "v0.13.0": _release("0.13.0", "minimod-1.4-standard.zip")})
    got = pins.newest_tag(recipe, "1.3.x", github)
    assert got.tag == "v0.12.0"


def test_the_pin_command_writes_the_recipe_and_names_the_new_shape(tmp_path, monkeypatch, capsys):
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    github = PinGitHub({"v1.7": _release("1.7", "OS-1.7.zip")})
    monkeypatch.setattr(cli, "GitHub", lambda *a, **k: github)

    assert cli.main(["--registry", str(tmp_path), "pin", "thing",
                     "--line", "1.3", "--release", "v1.7"]) == 0
    out = capsys.readouterr().out
    assert "1.3.x pinned to v1.7 (was v1.6D)" in out
    assert "1.4.x follows latest, 1.3.x pinned to v1.7" in out
    fresh = Recipe.load(recipe.path)
    assert fresh.release_pin_for("1.3.0.12") == "v1.7"
    assert fresh.release_pin_for("1.4.0.8") is None

    # Already at that tag: said, nothing written.
    before = recipe.path.read_text()
    assert cli.main(["--registry", str(tmp_path), "pin", "thing",
                     "--line", "1.3", "--release", "v1.7"]) == 0
    assert "already pinned to v1.7" in capsys.readouterr().out
    assert recipe.path.read_text() == before


def test_the_pin_command_dry_run_and_unpin(tmp_path, monkeypatch, capsys):
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    github = PinGitHub({"v1.7": _release("1.7", "OS-1.7.zip")})
    monkeypatch.setattr(cli, "GitHub", lambda *a, **k: github)
    before = recipe.path.read_text()

    assert cli.main(["--registry", str(tmp_path), "pin", "thing",
                     "--line", "1.3", "--release", "v1.7", "--dry-run"]) == 0
    assert "would pin thing 1.3.x: pinned to v1.7 (was v1.6D)" in capsys.readouterr().out
    assert recipe.path.read_text() == before

    assert cli.main(["--registry", str(tmp_path), "unpin", "thing", "--line", "1.3"]) == 0
    out = capsys.readouterr().out
    assert "1.3.x unpinned (was v1.6D)" in out
    fresh = Recipe.load(recipe.path)
    assert fresh.release_pin_for("1.3.0.12") is None
    # Unpinning again is a refusal, and nothing is rewritten.
    after = recipe.path.read_text()
    assert cli.main(["--registry", str(tmp_path), "unpin", "thing", "--line", "1.3"]) == 2
    assert "not pinned" in capsys.readouterr().err
    assert recipe.path.read_text() == after


def test_the_pin_command_refuses_bad_arguments(tmp_path, monkeypatch, capsys):
    write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    monkeypatch.setattr(cli, "GitHub", lambda *a, **k: PinGitHub({}))
    assert cli.main(["--registry", str(tmp_path), "pin", "thing",
                     "--line", "1.5", "--release", "v1"]) == 2
    assert "does not claim 1.5.x" in capsys.readouterr().err
    assert cli.main(["--registry", str(tmp_path), "pin", "thing", "--line", "1.3"]) == 2
    assert "--latest" in capsys.readouterr().err
    assert cli.main(["--registry", str(tmp_path), "pin", "thing",
                     "--line", "1.3", "--release", "v1", "--latest"]) == 2
    assert "not both" in capsys.readouterr().err


class ListedGitHub(VariantGitHub):
    """A client that knows the release list, unlike the bare test doubles."""

    def __init__(self, repo, releases, latest, matching_tag):
        super().__init__(repo, releases, latest)
        self.matching_tag = matching_tag

    def newest_matching_release(self, repo, pattern):
        return self.releases[self.matching_tag]

    def cached_newest_matching(self, repo, pattern):
        return self.releases[self.matching_tag]


def test_a_pinned_line_trails_the_newest_release_with_a_build_not_the_newest_tag(tmp_path, card):
    """With a release list the warning names 1.7, not the SP-16 2.1A that passed it by."""
    recipe = write_variant_recipe(tmp_path, variants=PINNED_VARIANTS)
    releases = {"v1.6D": _release("1.6D", "OS-1.6D.zip"),
                "v1.7": _release("1.7", "OS-1.7.zip"),
                "v2.1A": _release("2.1A", "OS-2.1A.zip")}
    github = ListedGitHub("i/m", releases, "v2.1A", "v1.7")
    card.record_firmware("1.3.0.12")
    row = resolve.evaluate(recipe, card, github)
    assert row.pin == "v1.6D" and row.pin_behind == "1.7"

    cached_row = resolve.evaluate(recipe, card, github, cached_only=True)
    assert cached_row.pin_behind == "1.7"


def test_the_github_release_list_is_filtered_cached_and_version_ordered(tmp_path, monkeypatch):
    from mpcpm import source

    calls: list = []
    fake_get, payloads = _release_listing(calls)
    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(source.httpx, "get", fake_get)
    payloads += [
        _rel("v1.0.0", "tool.zip"),
        _rel("draft-one", "tool.zip", draft=True),
        _rel("v0.9.0", "other.zip"),
    ]
    github = source.GitHub(token="test-token")
    releases = github.releases("o/r")
    assert [r.tag for r in releases] == ["v1.0.0", "v0.9.0"]
    assert len(calls) == 1
    # A second read comes from the cache, and no matching build means None.
    assert github.newest_matching_release("o/r", r"^tool\.zip$").tag == "v1.0.0"
    assert github.newest_matching_release("o/r", r"^nothing\.zip$") is None
    assert len(calls) == 1
    assert github.cached_newest_matching("o/r", r"^other\.zip$").tag == "v0.9.0"


class SlowGitHub:
    """Answers a release slowly, and only from the cache once the sleep is done."""

    def __init__(self, delay=0.8):
        import threading

        self.delay = delay
        self.calls = []
        self.done = threading.Event()
        self._lock = threading.Lock()

    def latest_release(self, repo):
        with self._lock:
            self.calls.append(repo)
        time.sleep(self.delay)
        if repo == "a/b":
            self.done.set()
        return Release(repo=repo, tag="v1.0", version="1.0", assets=[])

    def cached_release(self, repo):
        if repo == "a/b" and self.done.is_set():
            return Release(repo=repo, tag="v1.0", version="1.0", assets=[])
        return None

    def cached_stats(self, repo):
        return {}

    def repo_stats(self, repo):
        return {}


def test_the_first_state_request_does_not_wait_for_the_prefetch(tmp_path, card, monkeypatch):
    """The first paint of a run pays for the cache, not for one network timeout."""
    import threading

    from mpcpm import server, stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path)
    card.record_firmware("1.4.0.8")
    github = SlowGitHub(delay=0.8)
    app = server.App(Registry.load(tmp_path), card, github=github)

    started = time.perf_counter()
    state = app.state()
    took = time.perf_counter() - started
    assert took < 0.5, f"state() waited {took:.2f}s for the prefetch"
    row = next(r for r in state["rows"] if r["id"] == "thing")
    assert row["state"] == "unknown"
    assert "not read yet" in row["reason"]

    # A second request mid-sweep starts nothing: the sweep is still single-flight.
    app.state()
    assert github.calls.count("a/b") == 1

    # Once the background lookup has landed, the next request reads it.
    assert github.done.wait(3.0)
    deadline = time.time() + 3.0
    while time.time() < deadline:
        state = app.state()
        row = next(r for r in state["rows"] if r["id"] == "thing")
        if row["state"] == "new":
            break
        time.sleep(0.05)
    assert row["state"] == "new" and row["latest"] == "1.0"
    assert github.calls.count("a/b") == 1


def test_tools_without_releases_are_not_counted_as_unreadable(tmp_path, card, monkeypatch):
    from mpcpm import server, stock as stock_module
    from mpcpm.source import SourceError

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    d = tmp_path / "reg"
    d.mkdir()
    for rid, repo in (("no-rel", "a/no-rel"), ("dead", "a/dead")):
        (d / f"{rid}.yaml").write_text(
            f"id: {rid}\nname: {rid}\nkind: tool\nstatus: draft\n"
            f"source: {{type: github, repo: {repo}, asset: '\\.zip$'}}\n"
            "runs_on: [desktop]\nrequires: {firmware: []}\n")

    class GH:
        def latest_release(self, repo):
            if repo == "a/no-rel":
                raise SourceError(f"{repo}: no releases published")
            raise SourceError("API rate limit exceeded")

    app = server.App(Registry.load(d), card, github=GH())
    out = {t["id"]: t for t in app.tools()}
    assert out["no-rel"]["no_release"] is True and out["no-rel"]["error"] == ""
    assert out["dead"]["error"] == "API rate limit exceeded"
    assert out["dead"]["no_release"] is False


def test_an_adopted_manual_copy_reports_a_newer_build_on_its_page(tmp_path, card, monkeypatch):
    from mpcpm import source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    page = tmp_path / "feed.xml"
    page.write_text("<title>/MPC-Simple-1.0-Beta-17.zip</title>")
    path = tmp_path / "simple.yaml"
    path.write_text(
        "id: simple\nname: Simple\nkind: os\nstatus: verified\n"
        "source: {type: manual}\n"
        f"watch: {{url: '{page}', pattern: '<title>(.*?)</title>'}}\n"
        "requires: {firmware: ['1.3.0.12']}\n"
        "install:\n"
        "  - {mode: tree, from: autorun, to: autorun, claims: ['autorun']}\n")
    recipe = Recipe.load(path)
    st = card.state()
    st["installed"]["simple"] = {
        "version": "1.0b5", "sha256": "", "checksum_source": None, "files": [],
        "claims": ["autorun"], "launcher": None, "installed_at": 0, "source_url": None}
    card.save_state(st)
    row = resolve.evaluate(recipe, card, FakeGitHub({}))
    assert row.state == resolve.State.UPDATE
    assert "newer build" in row.reason


def test_a_manual_os_installs_from_a_hand_downloaded_archive(tmp_path, card):
    """MPC Simple's shape: a verified manual recipe whose payload sits in SD Card/."""
    from argparse import Namespace

    from mpcpm import cli

    path = tmp_path / "mpc-simple.yaml"
    path.write_text(
        "id: mpc-simple\nname: MPC Simple\nkind: os\nstatus: verified\n"
        "source: {type: manual}\nrequires: {firmware: ['1.3.0.12']}\n"
        "install:\n"
        "  - {mode: file, from: 'SD Card/autorun.sh', to: autorun.sh, claims: ['autorun.sh']}\n"
        "  - {mode: tree, from: 'SD Card/autorun', to: autorun, claims: ['autorun']}\n"
        "  - {mode: tree, from: 'SD Card/MPC-Simple', to: MPC-Simple, claims: ['MPC-Simple']}\n"
    )
    recipe = Recipe.load(path)
    assert recipe.claims_for(None) == {"autorun", "autorun.sh", "MPC-Simple", "@boot"}
    # A root install even when a launcher is on the card: the Quick Start keeps
    # MPC-Simple at the card root and moves only autorun/ into the menu folder,
    # and a hosted block would prefix every step, burying MPC-Simple inside it.
    assert recipe.hosted == {}
    assert [s.dst for s in recipe.steps_for("sampleboot")] == [
        "autorun.sh", "autorun", "MPC-Simple"]

    archive = make_zip(tmp_path / "MPC-Simple-1.0-Beta-17.zip", {
        "MPC Simple Quick Start.pdf": b"pdf",
        "windows-10-usb-fix.cmd": b"cmd",
        "SD Card/autorun/launcher.sh": b"#!/bin/sh\n",
        "SD Card/autorun.sh": b"#!/bin/sh\n",
        "SD Card/MPC-Simple/System/mpcsimple": b"bin",
        "SD Card/MPC-Simple/Models/htdemucs-4s.bin": b"model",
    })
    card.record_firmware("1.3.0.12")
    rc = cli.cmd_add(Namespace(registry=str(tmp_path), card=str(card.root),
                               id="mpc-simple", archive=str(archive),
                               version="1.0 Beta 17"))
    assert rc == 0
    assert (card.root / "autorun/launcher.sh").read_bytes() == b"#!/bin/sh\n"
    assert (card.root / "autorun.sh").exists()
    assert (card.root / "MPC-Simple/System/mpcsimple").exists()
    assert (card.root / "MPC-Simple/Models/htdemucs-4s.bin").exists()
    # The PDFs and the Windows helper sit outside SD Card/ and are not installed.
    assert not (card.root / "MPC Simple Quick Start.pdf").exists()
    assert not (card.root / "windows-10-usb-fix.cmd").exists()
    state = json.loads((card.root / ".mpcpm/state.json").read_text())
    assert state["installed"]["mpc-simple"]["version"] == "1.0 Beta 17"


# ------------------------------------------ the prefetch fills the caches in parallel
def test_concurrent_release_cache_writes_merge_instead_of_erasing_each_other(tmp_path, monkeypatch):
    """A lookup that read releases.json before a sibling wrote must not put its old
    snapshot back: the prefetch runs these from a pool, and a dropped entry kept a
    pinned tag's reading six days old while its neighbours refreshed."""
    from mpcpm import source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")

    class Resp:
        status_code = 200
        text = "{}"

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def payload(tag):
        return {"tag_name": tag, "published_at": "2026-12-01T00:00:00Z",
                "assets": [{"name": f"{tag}.zip",
                            "browser_download_url": f"https://example/{tag}.zip",
                            "size": 1}]}

    started = threading.Event()
    release_first = threading.Event()

    def fake_get(url, **kwargs):
        tag = url.rsplit("/", 1)[-1]
        if tag == "vA":
            started.set()
            assert release_first.wait(5)
        return Resp(payload(tag))

    monkeypatch.setattr(source.httpx, "get", fake_get)
    gh = source.GitHub(token="test-token")
    errors: list = []

    def first():
        try:
            gh.release_at("o/r", "vA")
        except Exception as exc:      # noqa: BLE001 - surfaced by the assertion
            errors.append(exc)

    worker = threading.Thread(target=first)
    worker.start()
    assert started.wait(5)
    gh.release_at("o/r", "vB")        # lands while the first lookup is still in flight
    release_first.set()
    worker.join(5)
    assert not errors

    cache = source.GitHub(token="test-token")._cache_read()
    assert "o/r@vA" in cache and "o/r@vB" in cache
    assert cache["o/r@vA"]["tag"] == "vA" and cache["o/r@vB"]["tag"] == "vB"


def test_concurrent_watch_writes_keep_both_pages(tmp_path, monkeypatch):
    """watch.json has the same read-modify-write shape and the same pool writers."""
    from mpcpm import source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")

    started = threading.Event()
    release_first = threading.Event()

    class Resp:
        status_code = 200

        def __init__(self, text):
            self.text = text

    def fake_get(url, **kwargs):
        if url.endswith("/a"):
            started.set()
            assert release_first.wait(5)
        return Resp(f"build 1.0 at {url}")

    monkeypatch.setattr(source.httpx, "get", fake_get)
    out: dict = {}

    def first():
        out["a"] = source.watch_token("https://shop.example/a", pattern=r"build ([0-9.]+)")

    worker = threading.Thread(target=first)
    worker.start()
    assert started.wait(5)
    source.watch_token("https://shop.example/b", pattern=r"build ([0-9.]+)")
    release_first.set()
    worker.join(5)

    cache = source._read_watch_cache(source.CACHE / "watch.json")
    assert "https://shop.example/a" in cache and "https://shop.example/b" in cache
    assert cache["https://shop.example/a"]["token"] == "1.0"
    assert cache["https://shop.example/b"]["token"] == "1.0"


# ------------------------------------------ the page repaints while a sweep runs
class BlockingGitHub:
    """Blocks the first lookup of one repo until released, and records refresh flags."""

    def __init__(self, block_repo="a/b"):
        self.block_repo = block_repo
        self.started = threading.Event()
        self.gate = threading.Event()
        self.calls = []

    def latest_release(self, repo, refresh=False):
        self.calls.append((repo, refresh))
        if repo == self.block_repo:
            self.started.set()
            assert self.gate.wait(5)
        return Release(repo=repo, tag="v1.0.0", version="1.0.0", assets=[])

    def cached_release(self, repo):
        return None

    def repo_stats(self, repo):
        return {}


def test_state_reports_a_warm_sweep_and_a_forced_sweep_ignores_the_window(tmp_path, card, monkeypatch):
    """The page polls build.prefetching; Check app updates bypasses the TTL window."""
    from mpcpm import server, stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="a", name="A", kind="os", repo="a/b")
    gh = BlockingGitHub()
    app = server.App(Registry.load(tmp_path), card, github=gh)
    app._prefetched_at = time.time()          # inside PREFETCH_EVERY: a plain sweep skips
    app._prefetch()
    time.sleep(0.1)
    assert gh.calls == [], "the debounce window should still hold a plain sweep"

    app.refresh_releases()                    # force ignores the window
    assert gh.started.wait(5)
    assert app.state()["build"]["prefetching"] is True
    assert ("a/b", True) in gh.calls, "the forced sweep asks GitHub again, not the cache"

    gh.gate.set()
    deadline = time.time() + 5
    while app._prefetching and time.time() < deadline:
        time.sleep(0.02)
    assert not app._prefetching
    assert app.state()["build"]["prefetching"] is False


def test_the_refresh_route_starts_a_forced_sweep_and_answers(tmp_path, card, monkeypatch):
    import urllib.request
    from http.server import ThreadingHTTPServer

    from mpcpm import server, stock as stock_module

    monkeypatch.setattr(stock_module, "fetch", lambda *a, **k: {})
    write_recipe(tmp_path, id="a", name="A", kind="os", repo="a/b")
    gh = BlockingGitHub()
    app = server.App(Registry.load(tmp_path), card, github=gh)
    app._prefetched_at = time.time()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def post():
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/refresh", data=b"{}", method="POST",
                headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=10).read())

        body = post()
        assert body["ok"] is True and body["prefetching"] is True
        assert gh.started.wait(5)
        assert ("a/b", True) in gh.calls
        # A second press while the sweep is in flight is answered, and starts nothing more.
        calls_before = len(gh.calls)
        assert post()["ok"] is True
        assert len(gh.calls) == calls_before
    finally:
        gh.gate.set()
        httpd.shutdown()
        deadline = time.time() + 5
        while app._prefetching and time.time() < deadline:
            time.sleep(0.02)


def test_the_daemon_pool_runs_jobs_on_daemon_threads_and_retires_its_workers():
    """Ctrl-C used to wait on non-daemon pool workers; these die with the process."""
    from mpcpm.server import _DaemonPool

    pool = _DaemonPool(2)
    gate = threading.Event()
    seen: list = []

    def job(i):
        seen.append(threading.current_thread())
        assert gate.wait(5)
        return i

    futures = [pool.submit(job, i) for i in range(4)]
    time.sleep(0.15)
    workers = list({id(t): t for t in seen}.values())
    assert len(workers) == 2, "at most max_workers threads, not one per job"
    assert all(t.daemon for t in workers)
    gate.set()
    assert sorted(f.result(5) for f in futures) == [0, 1, 2, 3]
    # Exceptions travel through the Future, not into the worker loop.
    err = pool.submit(lambda: 1 / 0)
    assert isinstance(err.exception(5), ZeroDivisionError)
    with _DaemonPool(2) as mapper:
        assert list(mapper.map(lambda x: x * 2, [1, 2, 3])) == [2, 4, 6]
    pool.shutdown()
    deadline = time.time() + 5
    while any(t.is_alive() for t in workers) and time.time() < deadline:
        time.sleep(0.02)
    assert not any(t.is_alive() for t in workers), "shutdown retires idle workers"


# ------------------------------------------ the CI release inventory
INVENTORY_RECIPE = """
id: thing
name: Thing
kind: os
status: verified
summary: test
source:
  type: github
  repo: a/b
  asset: ^pkg-.*\\.zip$
  sha256_asset: ^SHA256SUMS\\.txt$
requires:
  firmware: ["1.3.0.12", "1.4.0.8"]
variants:
- firmware: ["1.4.0.8"]
  asset: ^pkg-.*\\.zip$
- firmware: ["1.3.0.12"]
  release: v1.0
  asset: ^pkg-.*\\.zip$
install:
- {mode: tree, from: 'autorun', to: 'autorun', claims: ['autorun']}
"""


def _inv_entry(tag, version, assets, sha=None):
    entry = {"tag": tag, "version": version, "published": "2026-12-01T00:00:00Z",
             "degraded": False,
             "assets": [{"name": n, "url": f"https://example/{n}", "size": 1} for n in assets]}
    if sha:
        entry["sha256"] = sha
    return entry


def _inventory(generated_epoch, entries):
    return {"generated": "2026-12-22T00:00:00Z",
            "generated_epoch": generated_epoch, "entries": entries}


def _inventory_env(tmp_path, monkeypatch, registry_releases=None):
    """Isolate CACHE, the registry dir and the inventory memo for one test."""
    from mpcpm import registry as reg, source

    monkeypatch.setattr(source, "CACHE", tmp_path / "cache")
    (tmp_path / "registry").mkdir(exist_ok=True)
    monkeypatch.setattr(reg, "default_registry_dir", lambda: tmp_path / "registry")
    monkeypatch.setattr(source, "_INVENTORY_MEMO", {"stamp": None, "data": None})
    if registry_releases is not None:
        (tmp_path / "registry" / "releases.json").write_text(json.dumps(registry_releases))
    return tmp_path / "registry"


def _atomic_json(path, payload):
    """Write like mpcpm does (tmp + replace), so a same-size rewrite changes the inode."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload))
    tmp.replace(path)


def test_release_checksums_survive_the_cache_and_answer_without_a_request(monkeypatch):
    from mpcpm import source

    rel = Release(repo="a/b", tag="v1.0", version="1.0",
                  assets=[Asset("thing.zip", "https://example/thing.zip", 1)],
                  sha256={"thing.zip": "a" * 64})
    back = Release.from_cache("a/b", rel.as_cache())
    assert back.sha256 == {"thing.zip": "a" * 64}

    def boom(*a, **k):
        raise AssertionError("no request expected for a recorded checksum")
    monkeypatch.setattr(source.httpx, "get", boom)
    gh = source.GitHub(token="x")
    assert gh.published_sha256(back, r"\.sha256$", back.assets[0]) == "a" * 64


def test_the_inventory_answers_latest_tag_list_and_checksum_reads_without_a_request(tmp_path, monkeypatch):
    from mpcpm import source

    gen = time.time() - 3600     # past the 15-minute ttl, inside INVENTORY_TTL (8 h)
    entries = {
        "a/b": _inv_entry("v2.0.0", "2.0.0", ["pkg-2.zip"], {"pkg-2.zip": "b" * 64}),
        "a/b@v1.0": _inv_entry("v1.0", "1.0", ["pkg-1.zip"]),
        "a/b~releases": {"releases": [_inv_entry("v2.0.0", "2.0.0", ["pkg-2.zip"]),
                                      _inv_entry("v1.0", "1.0", ["pkg-1.zip"])]},
    }
    _inventory_env(tmp_path, monkeypatch, _inventory(gen, entries))

    def boom(*a, **k):
        raise AssertionError("the inventory should answer without a request")
    monkeypatch.setattr(source.httpx, "get", boom)
    gh = source.GitHub(token="x")
    latest = gh.latest_release("a/b")
    assert latest.version == "2.0.0"
    # the reading carries the snapshot's generated time, so the page's age is honest
    assert latest.cached_at == pytest.approx(gen)
    assert latest.sha256 == {"pkg-2.zip": "b" * 64}
    pinned = gh.release_at("a/b", "v1.0")
    assert pinned.version == "1.0" and pinned.tag == "v1.0"
    listed = gh.releases("a/b")
    assert [r.version for r in listed] == ["2.0.0", "1.0"]
    assert gh.published_sha256(latest, r"pkg-2\.zip\.sha256$", latest.assets[0]) == "b" * 64


def test_an_inventory_older_than_its_ttl_is_ignored_and_github_is_asked(tmp_path, monkeypatch):
    from mpcpm import source

    gen = time.time() - 20 * 3600
    _inventory_env(tmp_path, monkeypatch,
                   _inventory(gen, {"a/b": _inv_entry("v2.0.0", "2.0.0", ["pkg-2.zip"])}))
    calls = []

    class Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return [{"tag_name": "v3.0.0", "published_at": "2026-12-22T00:00:00Z",
                     "assets": [{"name": "pkg-3.zip", "browser_download_url":
                                 "https://example/pkg-3.zip", "size": 1}]}]

    def fake_get(url, **kwargs):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(source.httpx, "get", fake_get)
    gh = source.GitHub(token="x")
    got = gh.latest_release("a/b")
    assert got.version == "3.0.0" and calls, "a stale snapshot must fall through to the API"
    assert gh.cached_release("a/b").version == "3.0.0"


def test_a_local_read_and_a_snapshot_merge_by_recency(tmp_path, monkeypatch):
    from mpcpm import source

    gen = time.time() - 2 * 3600
    _inventory_env(tmp_path, monkeypatch,
                   _inventory(gen, {"a/b": _inv_entry("v2.0.0", "2.0.0", ["pkg.zip"])}))
    cache = tmp_path / "cache"
    cache.mkdir(parents=True)
    local = {"a/b": _inv_entry("v2.1.0", "2.1.0", ["pkg.zip"]),
             "c/d": _inv_entry("v1.0", "1.0", ["other.zip"])}
    local["a/b"]["at"] = gen + 60
    local["c/d"]["at"] = gen
    _atomic_json(cache / "releases.json", local)

    gh = source.GitHub(token="x")
    assert gh.cached_release("a/b").version == "2.1.0"   # local read is newer
    assert gh.cached_release("c/d").version == "1.0"     # local-only key

    local["a/b"]["at"] = gen - 3600                      # local read is older
    _atomic_json(cache / "releases.json", local)
    gh2 = source.GitHub(token="x")
    assert gh2.cached_release("a/b").version == "2.0.0"  # snapshot wins


def test_fetch_inventory_writes_the_cache_copy_and_only_when_it_is_getting_old(tmp_path, monkeypatch):
    from mpcpm import source

    _inventory_env(tmp_path, monkeypatch)
    now = time.time()
    payload = _inventory(now, {"a/b": _inv_entry("v2.0.0", "2.0.0", ["pkg.zip"])})
    calls = []

    class Resp:
        status_code = 200

        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

    def fake_get(url, **kwargs):
        calls.append(url)
        return Resp(payload)

    monkeypatch.setattr(source.httpx, "get", fake_get)
    gh = source.GitHub(token="x")
    assert gh.fetch_inventory() is True
    dest = tmp_path / "cache" / "inventory.json"
    assert dest.exists() and len(calls) == 1
    assert gh.latest_release("a/b").version == "2.0.0"
    assert len(calls) == 1, "the fetched snapshot answers without the API"

    assert gh.fetch_inventory() is False and len(calls) == 1, "fresh copy: no fetch"

    stale_tmp = dest.with_suffix(".stale")
    stale_tmp.write_text(json.dumps(_inventory(now - 20 * 3600,
                                               {"a/b": _inv_entry("v2.0.0", "2.0.0", ["pkg.zip"])})))
    stale_tmp.replace(dest)       # atomic like the real writer: same-size writes in one tick still change inode
    payload = _inventory(now + 10, {"a/b": _inv_entry("v2.2.0", "2.2.0", ["pkg.zip"])})
    assert gh.fetch_inventory() is True and len(calls) == 2
    assert gh.latest_release("a/b").version == "2.2.0"

    monkeypatch.setattr(source.httpx, "get", lambda url, **k: Resp({"nope": True}))
    assert gh.fetch_inventory(refresh=True) is False, "a payload without entries is rejected"


class InvGitHub:
    """Answers the inventory builder's lookups and records the refresh flags."""

    def __init__(self):
        self.calls = []

    def latest_release(self, repo, refresh=False):
        self.calls.append(("latest", repo, refresh))
        return Release(repo=repo, tag="v2.0.0", version="2.0.0",
                       published="2026-12-01T00:00:00Z",
                       assets=[Asset("pkg-2.zip", "https://example/pkg-2.zip", 10)])

    def release_at(self, repo, tag, refresh=False):
        self.calls.append(("tag", repo, tag, refresh))
        return Release(repo=repo, tag=tag, version="1.0",
                       assets=[Asset("pkg-1.zip", "https://example/pkg-1.zip", 5)])

    def releases(self, repo, refresh=False):
        self.calls.append(("list", repo, refresh))
        return [self.latest_release(repo), self.release_at(repo, "v1.0")]

    def published_sha256(self, release, pattern, asset):
        release.sha256[asset.name] = "d" * 64
        return release.sha256[asset.name]


def test_inventory_build_records_latest_pinned_tags_lists_and_checksums(tmp_path):
    from mpcpm import inventory

    (tmp_path / "thing.yaml").write_text(INVENTORY_RECIPE)
    gh = InvGitHub()
    generated = 1700000000.0
    snap = inventory.build(Registry.load(tmp_path), gh, now=generated)

    assert snap["generated_epoch"] == generated
    assert snap["generated"] == "2023-11-14T22:13:20Z"
    entries = snap["entries"]
    assert set(entries) == {"a/b", "a/b@v1.0", "a/b~releases"}
    assert {e["at"] for e in entries.values()} == {generated}
    assert entries["a/b"]["tag"] == "v2.0.0"
    assert entries["a/b"]["sha256"] == {"pkg-2.zip": "d" * 64}
    assert entries["a/b@v1.0"]["sha256"] == {"pkg-1.zip": "d" * 64}
    assert len(entries["a/b~releases"]["releases"]) == 2
    assert ("latest", "a/b", True) in gh.calls
    assert ("tag", "a/b", "v1.0", True) in gh.calls
    assert ("list", "a/b", True) in gh.calls


def test_the_inventory_command_writes_the_snapshot(tmp_path, monkeypatch, capsys):
    from mpcpm import cli, inventory

    (tmp_path / "thing.yaml").write_text(INVENTORY_RECIPE)
    out = tmp_path / "releases.json"
    monkeypatch.setattr(cli, "GitHub", lambda *a, **k: InvGitHub())
    monkeypatch.setattr(inventory, "build", lambda registry, github, now=None: {
        "generated": "2026-12-22T00:00:00Z", "generated_epoch": 1797900000.0,
        "entries": {"a/b": _inv_entry("v2.0.0", "2.0.0", ["pkg.zip"]),
                    "a/b@v1.0": _inv_entry("v1.0", "1.0", ["pkg.zip"]),
                    "a/b~releases": {"releases": []}}})

    assert cli.main(["--registry", str(tmp_path), "inventory", "--out", str(out)]) == 0
    assert "1 repos, 1 pinned tags, 1 release lists" in capsys.readouterr().out
    saved = json.loads(out.read_text())
    assert saved["entries"]["a/b"]["version"] == "2.0.0"
    assert saved["generated_epoch"] == 1797900000.0

"""Tests for recognising what is already on a card. No network needed.

The card under test is shaped like a real one: SampleBoot in `autorun/sampleboot/`,
systems in `autorun/mods/<Name-version>/`, their own `sampleboot.txt` labels, and
the launcher's detected-firmware stamp or boot log.
"""

from __future__ import annotations

from types import SimpleNamespace as Namespace
from urllib.parse import urlsplit

import pytest

from mpcpm import cli, install, recognise, resolve
from mpcpm.card import Card, CardError
from mpcpm.registry import Registry
from mpcpm.source import Release

RECIPE = """
id: {id}
name: {name}
kind: {kind}
status: {status}
summary: test
source:
{source}
requires:
  firmware: {firmware}
{extra}
{install}
"""

HOSTED = """
hosted:
  sampleboot:
    base: 'autorun/mods/{{id}}'
"""


def write_recipe(root, id, name, kind="os", status="verified", steps=None,
                 extra="", hosted=False, repo=None, firmware='["1.3.0.12"]'):
    steps = steps if steps is not None else [
        "  - {mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}",
    ]
    if repo:
        source = f"  type: github\n  repo: {repo}\n  asset: '\\\\.zip$'"
    else:
        source = "  type: manual"
    text = RECIPE.format(id=id, name=name, kind=kind, status=status, source=source,
                         firmware=firmware,
                         extra=(HOSTED.format() if hosted else "") + extra,
                         install=("install:\n" + "\n".join(steps)) if steps else "install: []")
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{id}.yaml"
    path.write_text(text)
    return path


def put(root, rel, content=""):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def build_card(tmp_path, firmware="b6584cba 1.3.0.12"):
    """A card the way SampleBoot leaves it, plus folders it does not own."""
    root = tmp_path / "CARD"
    root.mkdir()
    put(root, "autorun/autorun.sh", "#!/bin/sh\n")
    put(root, "autorun/sampleboot/sampleboot.sh", "#!/bin/sh\n")
    # SampleBoot ships this lookup table in every release; it names every
    # firmware the launcher knows, not the one this card is running.
    put(root, "autorun/sampleboot/firmware.txt",
        "b6584cba76e416e432ad202509099d34373dc2c3d6a8fb625f5678bf0193b508 1.3.0.12\n"
        "473fb7260e597e61cc55d9d30595eb9d9aa1304ff1b88960e633ad19457dc91a 1.4.0.8\n")
    if firmware:
        put(root, "autorun/sampleboot/detected-firmware.txt", firmware + "\n")
    put(root, "autorun/mods/_template/sampleboot.txt", "template\n")
    put(root, "autorun/mods/README.txt", "readme\n")
    put(root, "autorun/mods/SampQOL-0.3.0/sampleboot.txt", "SampQOL 0.3.0\n")
    put(root, "autorun/mods/SampQOL-0.3.0/mpcqol.so", "so")
    put(root, "autorun/mods/Melodee-0.5.1/sampleboot.txt", "Melodee\n")
    put(root, "autorun/mods/Melodee-0.5.1/melodee/VERSION", "0.5.1\n")
    put(root, "autorun/mods/MPCTRACKER/sampleboot.txt", "MPCTRACKER\n")
    put(root, "autorun/mods/BeatTrain/sampleboot.txt", "BeatTrain\n")
    put(root, "autorun/mods/MPC-Simple-1.0b5/sampleboot.txt", "MPC Simple 1.0b5\n")
    # The user's own material, at the card root and inside a package's folder.
    put(root, "tracker/songs/demo.txt", "song\n")
    return Card(root)


def build_registry(tmp_path):
    root = tmp_path / "registry"
    write_recipe(root, "sampqol", "SampQOL OS", hosted=True,
                 extra='names: ["SampQOL", "SampQOL OS"]\n')
    write_recipe(root, "melodee", "Melodee", hosted=True)
    write_recipe(root, "mpctracker", "MPCTRACKER", hosted=True, steps=[
        "  - {mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}",
        "  - {mode: tree, from: '*/tracker', to: 'tracker', claims: ['tracker']}",
    ])
    write_recipe(root, "mpc-simple", "MPC Simple", status="draft", steps=[])
    write_recipe(root, "sampleboot", "SampleBoot", kind="launcher", steps=[
        "  - {mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}",
        "  - {mode: file, from: '*/autorun.sh', to: 'autorun.sh', claims: ['autorun.sh']}",
    ])
    return Registry.load(root)


def entry_for(scan, path_end):
    return next(e for e in scan if e.path.endswith(path_end))


# ---- the firmware stamp ---------------------------------------------------

def test_firmware_is_read_from_the_launcher_stamp(tmp_path):
    card = build_card(tmp_path)
    assert card.firmware_recorded is None
    assert card.firmware == "1.3.0.12"
    assert card.firmware_source == "autorun/sampleboot/detected-firmware.txt"


def test_a_recorded_firmware_wins_over_the_stamp(tmp_path):
    card = build_card(tmp_path)
    card.init("1.4.0.8")
    assert card.firmware == "1.4.0.8"
    assert card.firmware_source == "recorded"


def test_the_lookup_table_is_not_the_cards_firmware(tmp_path):
    """`firmware.txt` names every firmware SampleBoot knows, both stock builds."""
    card = build_card(tmp_path, firmware=None)
    table = (card.root / "autorun/sampleboot/firmware.txt").read_text()
    assert "1.4.0.8" in table
    assert card.detect_firmware() == (None, None)
    assert card.firmware is None


def test_a_stamp_that_is_not_a_version_is_ignored(tmp_path):
    card = build_card(tmp_path, firmware="no version here")
    assert card.detect_firmware() == (None, None)
    assert card.firmware is None


def test_an_older_sampleboot_firmware_is_read_from_the_boot_log(tmp_path):
    card = build_card(tmp_path, firmware=None)
    put(card.root, "autorun/sampleboot/last-boot.log",
        "sampleboot-ui: stock binary sha256 (unreadable), firmware unknown\n"
        "sampleboot-ui: stock binary sha256 b6584cba, firmware 1.3.0.12\n")
    assert card.firmware == "1.3.0.12"
    assert card.firmware_source == "autorun/sampleboot/last-boot.log"


def test_a_boot_log_with_unknown_firmware_is_ignored(tmp_path):
    card = build_card(tmp_path, firmware=None)
    put(card.root, "autorun/sampleboot/last-boot.log",
        "sampleboot-ui: stock binary sha256 b6584cba, firmware unknown\n")
    assert card.detect_firmware() == (None, None)


def test_boot_history_is_the_last_resort_for_an_older_card(tmp_path):
    card = build_card(tmp_path, firmware=None)
    put(card.root, "autorun/sampleboot/boot-history.log",
        "===== boot 1\n"
        "sampleboot-ui: stock binary sha256 aaa, firmware 1.3.0.12\n"
        "===== boot 2\n"
        "sampleboot-ui: stock binary sha256 bbb, firmware 1.4.0.8\n")
    assert card.firmware == "1.4.0.8"
    assert card.firmware_source == "autorun/sampleboot/boot-history.log"


def test_an_unknown_reading_does_not_fall_back_to_an_older_boot(tmp_path):
    card = build_card(tmp_path, firmware="b6584cba unknown")
    put(card.root, "autorun/sampleboot/boot-history.log",
        "sampleboot-ui: stock binary sha256 aaa, firmware 1.3.0.12\n")
    assert card.detect_firmware() == (None, None)


def test_no_stamp_means_no_detected_firmware(tmp_path):
    card = build_card(tmp_path, firmware=None)
    assert card.firmware is None
    assert card.firmware_source is None


# ---- what the scan finds --------------------------------------------------

def test_scan_matches_labels_and_reads_versions(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    scan = recognise.scan(card, registry)

    sampqol = entry_for(scan, "SampQOL-0.3.0")
    assert sampqol.id == "sampqol"
    assert sampqol.version == "0.3.0"
    assert sampqol.status == recognise.FOUND

    # The label has no version, so the folder name supplies it.
    melodee = entry_for(scan, "Melodee-0.5.1")
    assert melodee.id == "melodee"
    assert melodee.version == "0.5.1"
    assert melodee.evidence == "folder name"

    # Neither the label nor the folder carries one: say so rather than guess.
    tracker = entry_for(scan, "MPCTRACKER")
    assert tracker.id == "mpctracker"
    assert tracker.version is None


def test_scan_skips_the_menus_own_scaffolding(tmp_path):
    card = build_card(tmp_path)
    scan = recognise.scan(card, build_registry(tmp_path))
    paths = {e.path for e in scan}
    assert "autorun/mods/_template" not in paths
    assert not any(e.path == "autorun/mods" for e in scan)


def test_scan_reports_a_folder_in_no_recipe(tmp_path):
    card = build_card(tmp_path)
    scan = recognise.scan(card, build_registry(tmp_path))
    beat = entry_for(scan, "BeatTrain")
    assert beat.status == recognise.UNRECOGNISED
    assert beat.recipe is None
    assert beat.adoptable is False


def test_a_menu_label_is_a_prefix_and_nothing_more(tmp_path):
    """`MPC Simple` must not claim `MPC Simplest Tool`."""
    card = build_card(tmp_path)
    put(card.root, "autorun/mods/MPC Simplest Tool/sampleboot.txt", "MPC Simplest Tool\n")
    scan = recognise.scan(card, build_registry(tmp_path))
    entry = entry_for(scan, "MPC Simplest Tool")
    assert entry.status == recognise.UNRECOGNISED


def test_scan_reports_a_draft_on_the_card_without_offering_adopt(tmp_path):
    card = build_card(tmp_path)
    scan = recognise.scan(card, build_registry(tmp_path))
    simple = entry_for(scan, "MPC-Simple-1.0b5")
    assert simple.id == "mpc-simple"
    assert simple.version == "1.0b5"
    assert simple.status == recognise.DRAFT
    assert simple.adoptable is False


def test_the_launcher_is_reported_and_can_be_recorded(tmp_path):
    card = build_card(tmp_path)
    scan = recognise.scan(card, build_registry(tmp_path))
    boot = entry_for(scan, "autorun/sampleboot")
    assert boot.id == "sampleboot"
    assert boot.status == recognise.FOUND
    # It can be recorded from what is on the card; the menu directory is not taken.
    assert boot.adoptable is True


def test_a_recorded_package_is_managed_not_found(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    recognise.adopt(entry_for(recognise.scan(card, registry), "SampQOL-0.3.0"), card)
    scan = recognise.scan(card, registry)
    assert entry_for(scan, "SampQOL-0.3.0").status == recognise.MANAGED


# ---- adopting -------------------------------------------------------------

def test_adopt_records_the_menu_folder_and_not_the_users_files(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    entry = entry_for(recognise.scan(card, registry), "MPCTRACKER")
    record = recognise.adopt(entry, card)

    assert record["version"] == "unknown"
    assert record["checksum_source"] is None
    assert record["launcher"] == "sampleboot"
    assert record["found"]["path"] == "autorun/mods/MPCTRACKER"
    assert set(record["files"]) == {
        "autorun/mods/MPCTRACKER/sampleboot.txt",
    }
    # The songs at the card root are not the package's.
    assert "tracker/songs/demo.txt" not in record["files"]
    assert card.installed["mpctracker"]["files"] == record["files"]


def test_adopt_names_the_card_root_folder_it_left_alone(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    entry = entry_for(recognise.scan(card, registry), "MPCTRACKER")
    left = recognise.data_left_alone(entry, card)
    assert [item["path"] for item in left] == ["tracker"]
    assert "keeps your work" in left[0]["why"]


def test_adopt_refuses_something_not_on_the_card(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    entry = recognise.Found(path="autorun/mods/SampQOL-0.3.0", label="SampQOL",
                            status=recognise.FOUND, version="0.3.0",
                            recipe=registry.get("sampqol"), adoptable=False)
    with pytest.raises(CardError):
        recognise.adopt(entry, card)


def test_remove_after_adopt_takes_only_the_adopted_files(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    recipe = registry.get("mpctracker")
    recognise.adopt(entry_for(recognise.scan(card, registry), "MPCTRACKER"), card)

    install.uninstall(recipe, card, trash=True)

    assert not (card.root / "autorun/mods/MPCTRACKER").exists()
    # Recorded before the adopt, still there after the remove.
    assert (card.root / "tracker/songs/demo.txt").is_file()


def test_an_unknown_version_is_not_a_permanent_update(tmp_path):
    """Adopted with no version on the card: say that, do not report a phantom update."""
    card = build_card(tmp_path)
    root = tmp_path / "registry2"
    write_recipe(root, "tracker2", "MPCTRACKER", repo="a/b")
    registry = Registry.load(root)
    recognise.adopt(entry_for(recognise.scan(card, registry), "MPCTRACKER"), card)

    class GitHub:
        def latest_release(self, repo):
            return Release(repo, "v0.2.0", "0.2.0", [])

        def repo_stats(self, repo):
            return {}

    row = resolve.evaluate(registry.get("tracker2"), card, GitHub())
    assert row.state == resolve.State.CURRENT
    assert "version not stated" in row.reason


def test_an_adopted_version_is_compared_like_any_other(tmp_path):
    card = build_card(tmp_path)
    root = tmp_path / "registry2"
    write_recipe(root, "sampqol2", "SampQOL OS", repo="a/b",
                 extra='names: ["SampQOL"]\n')
    registry = Registry.load(root)
    recognise.adopt(entry_for(recognise.scan(card, registry), "SampQOL-0.3.0"), card)

    class GitHub:
        def latest_release(self, repo):
            return Release(repo, "v0.5.1", "0.5.1", [])

        def repo_stats(self, repo):
            return {}

    row = resolve.evaluate(registry.get("sampqol2"), card, GitHub())
    assert row.state == resolve.State.UPDATE
    assert row.installed == "0.3.0"
    assert "adopted" in row.reason


def test_forget_drops_an_adopted_record_and_keeps_the_files(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    recognise.adopt(entry_for(recognise.scan(card, registry), "SampQOL-0.3.0"), card)
    assert "sampqol" in card.installed

    cli.cmd_forget(Namespace(card=str(card.root), ids="sampqol", dry_run=False))

    assert "sampqol" not in card.installed
    assert (card.root / "autorun/mods/SampQOL-0.3.0/mpcqol.so").is_file()


def test_forget_refuses_a_record_mpcpm_wrote_itself(tmp_path):
    card = build_card(tmp_path)
    entry = {"version": "0.5.1", "sha256": "a" * 64, "files": [], "checksum_source": "none"}
    state = card.state()
    state.setdefault("installed", {})["sampqol"] = entry
    card.save_state(state)

    cli.cmd_forget(Namespace(card=str(card.root), ids="sampqol", dry_run=False))

    # Dropping this record would leave files nothing can name, so it stays.
    assert card.installed["sampqol"]["sha256"] == "a" * 64


def build_reinstall_registry(tmp_path):
    """Two menus that claim the same boot entry, so only one can be on a card."""
    root = tmp_path / "registry3"
    for rid, name, repo in (("sampleboot", "SampleBoot", "a/b"),
                            ("mpselector", "MP Selector", "c/d")):
        write_recipe(root, rid, name, kind="launcher", repo=repo, steps=[
            "  - {mode: file, from: '*/autorun.sh', to: 'autorun.sh', "
            "claims: ['autorun.sh']}",
        ])
    return Registry.load(root)


class FakeGitHub:
    def latest_release(self, repo):
        return Release(repo, "v1.0.6", "1.0.6", [])

    def repo_stats(self, repo):
        return {}


def test_the_firmware_selector_works_on_a_card_that_was_never_initialised(tmp_path):
    card = build_card(tmp_path, firmware=None)
    assert card.firmware_recorded is None

    card.record_firmware("1.4.0.8")

    assert card.firmware == "1.4.0.8"
    assert card.firmware_source == "recorded"
    assert card.state().get("created")


def test_recording_a_firmware_keeps_records_that_are_already_there(tmp_path):
    """Not `init`: a state file someone wrote by hand must survive a new firmware."""
    card = build_card(tmp_path)
    state = card.state()
    state["installed"]["thing"] = {"version": "1.0", "files": []}
    card.save_state(state)  # no `created` key, as a hand-written file would be

    card.record_firmware("1.4.0.8")

    assert "thing" in card.installed
    assert card.state().get("created")


def test_a_found_build_is_not_labelled_incompatible_with_itself(tmp_path):
    """The gate says what mpcpm would install; the package is already there."""
    card = build_card(tmp_path)  # 1.3.0.12
    root = tmp_path / "registry5"
    write_recipe(root, "sampqol", "SampQOL OS", repo="a/b", hosted=True,
                 extra='names: ["SampQOL"]\n', firmware='["1.4.0.8"]')
    registry = Registry.load(root)

    rows = resolve.evaluate_all(registry, card, FakeGitHub())
    marked = recognise.mark(rows, recognise.scan(card, registry))

    sampqol = next(r for r in marked if r.recipe.id == "sampqol")
    assert sampqol.state == resolve.State.FOUND
    assert sampqol.not_compatible is False
    assert "the recipe claims 1.4.0.8" in sampqol.reason
    assert "outside it" in sampqol.reason


def test_a_tombstone_does_not_offer_a_reinstall_that_would_clash(tmp_path):
    card = build_card(tmp_path)
    registry = build_reinstall_registry(tmp_path)
    state = card.state()
    state.setdefault("installed", {})["mpselector"] = {
        "version": "1.3.1", "sha256": "a" * 64, "files": [],
        "claims": ["@boot"], "launcher": "mpselector"}
    state.setdefault("removed", {})["sampleboot"] = {"removed_at": 0, "version": "1.0.5"}
    card.save_state(state)

    rows = resolve.annotate_reinstalls(
        resolve.evaluate_all(registry, card, FakeGitHub()), card)

    boot = next(r for r in rows if r.recipe.id == "sampleboot")
    assert boot.state == resolve.State.REMOVED
    assert boot.reinstallable is False
    assert "a reinstall would be refused" in boot.reason
    assert "the boot slot" in boot.reason
    assert "remove MP Selector first" in boot.reason


def test_a_tombstone_on_a_free_boot_slot_still_offers_itself(tmp_path):
    card = build_card(tmp_path)
    registry = build_reinstall_registry(tmp_path)
    state = card.state()
    state.setdefault("removed", {})["sampleboot"] = {"removed_at": 0, "version": "1.0.5"}
    card.save_state(state)

    rows = resolve.annotate_reinstalls(
        resolve.evaluate_all(registry, card, FakeGitHub()), card)

    boot = next(r for r in rows if r.recipe.id == "sampleboot")
    assert boot.state == resolve.State.REMOVED
    assert boot.reinstallable is True


def test_a_removal_record_outranks_a_folder_that_is_still_there(tmp_path):
    """Record and filesystem disagree: say both rather than flip the row to found."""
    card = build_card(tmp_path)
    root = tmp_path / "registry4"
    write_recipe(root, "sampqol", "SampQOL OS", repo="a/b", hosted=True,
                 extra='names: ["SampQOL"]\n')
    registry = Registry.load(root)
    state = card.state()
    state.setdefault("removed", {})["sampqol"] = {"removed_at": 0, "version": "0.2.0"}
    card.save_state(state)

    rows = resolve.evaluate_all(registry, card, FakeGitHub())
    marked = recognise.mark(rows, recognise.scan(card, registry))

    sampqol = next(r for r in marked if r.recipe.id == "sampqol")
    assert sampqol.state == resolve.State.REMOVED
    assert "the folder is still at autorun/mods/SampQOL-0.3.0" in sampqol.reason


def test_a_found_row_is_reported_and_never_actionable(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    scan = recognise.scan(card, registry)
    rows = [resolve.Row(registry.get(rid), resolve.State.NEW, None, "9.9.9")
            for rid in ("sampqol", "melodee", "mpc-simple")]
    marked = recognise.mark(rows, scan)

    sampqol = next(r for r in marked if r.recipe.id == "sampqol")
    assert sampqol.state == resolve.State.FOUND
    assert sampqol.installed == "0.3.0"
    # The command is a hint for a terminal, not a sentence on the row: the page has
    # the button right there.
    assert sampqol.hint == "mpcpm adopt sampqol"
    assert "adopt" not in sampqol.reason
    assert "latest 9.9.9" in sampqol.reason
    # Nothing that installs may pick it up: it is already on the card.
    assert sampqol.actionable is False
    assert all(r.actionable is False for r in marked)


def test_mark_leaves_recorded_packages_alone(tmp_path):
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    recognise.adopt(entry_for(recognise.scan(card, registry), "SampQOL-0.3.0"), card)
    scan = recognise.scan(card, registry)
    row = resolve.Row(registry.get("sampqol"), resolve.State.CURRENT, "0.3.0", "0.3.0")
    marked = recognise.mark([row], scan)
    assert marked[0].state == resolve.State.CURRENT


# ---- the page never waits on the network --------------------------------

def _cold_page_registry(tmp_path):
    """One recipe that is not on the card, so its row is the resolved one."""
    root = tmp_path / "registry6"
    write_recipe(root, "elsewhere", "Elsewhere", repo="x/y")
    return Registry.load(root)


def test_a_page_load_never_waits_on_the_network(tmp_path, monkeypatch):
    from mpcpm import server

    card = build_card(tmp_path)
    registry = _cold_page_registry(tmp_path)
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    monkeypatch.setattr(server.stock, "cached", lambda *a, **k: None)

    class Cold:
        """Every cache miss, and a request would be a failure of the design."""

        def cached_release(self, repo):
            return None

        def cached_stats(self, repo):
            return {}

        def latest_release(self, repo):
            raise AssertionError("a page load asked GitHub for a release")

        def repo_stats(self, repo):
            raise AssertionError("a page load asked GitHub for stars")

    state = server.App(registry, card, Cold()).state()
    row = next(r for r in state["rows"] if r["id"] == "elsewhere")
    assert row["state"] == "unknown"
    assert "not read yet" in row["reason"]
    assert state["stock"] == {"pending": True}


def test_the_stock_strip_carries_where_to_get_the_firmware(tmp_path, monkeypatch):
    """The relation is the link, and it points at Akai, not at the tracker read here."""
    from mpcpm import server, stock

    card = build_card(tmp_path)
    registry = _cold_page_registry(tmp_path)
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})
    monkeypatch.setattr(server.stock, "cached", lambda *a, **k: {
        "mpc-sample": stock.StockFirmware(slug="mpc-sample", name="MPC Sample",
                                          version="1.4.0.8")})

    class Cold:
        def cached_release(self, repo):
            return None

        def cached_stats(self, repo):
            return {}

        def latest_release(self, repo):
            raise AssertionError("a page load asked GitHub for a release")

    state = server.App(registry, card, Cold()).state()
    assert state["stock"]["version"] == "1.4.0.8"
    assert state["stock"]["update_page"] == stock.UPDATE_PAGE
    # Akai's own page, not the tracker this version is read from. The host is
    # compared whole: `"akaipro.com" in url` passes for akai pro.com.example.
    assert urlsplit(state["stock"]["update_page"]).hostname == "www.akaipro.com"
    assert stock.UPDATE_PAGE != stock.DEFAULT_URL


def test_a_page_load_serves_what_is_already_cached(tmp_path, monkeypatch):
    from mpcpm import server

    card = build_card(tmp_path)
    registry = _cold_page_registry(tmp_path)
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})

    class Warm:
        def cached_release(self, repo):
            return Release(repo, "v1.2.3", "1.2.3", [])

        def cached_stats(self, repo):
            return {"stars": 7}

        def latest_release(self, repo):
            raise AssertionError("a page load asked GitHub for a release")

    state = server.App(registry, card, Warm()).state()
    row = next(r for r in state["rows"] if r["id"] == "elsewhere")
    assert row["state"] == "new"
    assert row["latest"] == "1.2.3"
    assert row["stars"] == 7


def test_a_launcher_is_adoptable_and_does_not_claim_its_menu(tmp_path):
    """SampleBoot's own files are the menu folder and the entry, never autorun/mods."""
    card = build_card(tmp_path)
    registry = build_registry(tmp_path)

    boot = entry_for(recognise.scan(card, registry), "autorun/sampleboot")
    assert boot.adoptable is True

    record = recognise.adopt(boot, card)
    assert "autorun/sampleboot/sampleboot.sh" in record["files"]
    assert "autorun/autorun.sh" in record["files"]      # the entry beside the folder
    assert not any(f.startswith("autorun/mods/") for f in record["files"])

    left = [item["path"] for item in recognise.data_left_alone(boot, card)]
    assert left == ["autorun/mods"]


def test_updating_an_adopted_package_retires_the_folder_it_came_from(tmp_path):
    """A hand-named folder is not where the recipe writes; the old one must go."""
    import zipfile

    card = build_card(tmp_path)
    registry = build_registry(tmp_path)
    recognise.adopt(entry_for(recognise.scan(card, registry), "SampQOL-0.3.0"), card)

    archive = tmp_path / "sampqol.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("SampQOL-0.5.2/autorun/autorun.sh", "#!/bin/sh\n")

    install.apply(registry.get("sampqol"), archive, "0" * 64, card, "0.5.2")

    assert not (card.root / "autorun/mods/SampQOL-0.3.0").exists()
    assert (card.root / "autorun/mods/sampqol/autorun/autorun.sh").is_file()
    trashed = [p.name for p in (card.root / ".mpcpm/trash").iterdir()]
    assert len(trashed) == 1 and trashed[0].endswith("-sampqol-old")
    assert card.installed["sampqol"]["retired"]["path"] == "autorun/mods/SampQOL-0.3.0"

    # It is in the trash where a person can see it, and not restorable: putting the
    # old folder back beside the new one is the duplicate the update just retired.
    listed = install.trashed(card)
    assert [item["kind"] for item in listed] == ["superseded"]
    with pytest.raises(install.InstallError):
        install.restore(card, "sampqol")
    assert (card.root / "autorun/mods/sampqol/autorun/autorun.sh").is_file()

    cleared = install.empty_trash(card, everything=True)
    assert cleared["purged"]
    assert not any((card.root / ".mpcpm/trash").iterdir())
    assert install.trashed(card) == []


def test_an_adopted_record_claims_where_the_package_is(tmp_path):
    """Not what the recipe would install: MPC 600 S claims the card root, and does not."""
    card = build_card(tmp_path)
    root = tmp_path / "registry7"
    write_recipe(root, "rootos", "RootOS", hosted=False, steps=[
        "  - {mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}",
    ])
    registry = Registry.load(root)
    put(card.root, "autorun/mods/RootOS/sampleboot.txt", "RootOS 1.0\n")

    entry = entry_for(recognise.scan(card, registry), "autorun/mods/RootOS")
    record = recognise.adopt(entry, card)

    # It lives under the menu, so it owns that folder and not the boot slot.
    assert record["claims"] == ["autorun/mods/RootOS"]
    assert "@boot" not in record["claims"]


def test_a_clash_names_only_the_rows_in_it(tmp_path):
    card = build_card(tmp_path)
    registry = build_reinstall_registry(tmp_path)
    state = card.state()
    state.setdefault("installed", {}).update({
        "mpselector": {"version": "1.3.1", "sha256": "a" * 64, "files": [],
                       "claims": ["@boot"], "launcher": "mpselector"},
        "sampleboot": {"version": "1.0.6", "sha256": "b" * 64, "files": [],
                       "claims": ["@boot"], "launcher": "mpselector"},
    })
    card.save_state(state)

    rows = resolve.evaluate_all(registry, card, FakeGitHub())
    pairs = resolve.conflict_pairs(rows, card, {"sampleboot"})
    assert pairs and set(pairs[0][:2]) == {"mpselector", "sampleboot"}
    # The maths is unaffected by which side is which; what matters is that a caller
    # can tell whether its own row is one of the two.
    assert "thing" not in pairs[0][:2]

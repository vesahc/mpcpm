"""Tests for the card scan snapshot: paint the last reading, rescan behind it.

The cost being tested against is a walk of the card: a marker check per launcher,
one listing per menu, a label file per entry. Those are free on a warm card and are
a wake-up each behind USB or a sleeping volume, which is why the page draws the last
answer and takes a new one behind itself.
"""

from __future__ import annotations

import json
import time

import pytest

from mpcpm import recognise, server
from mpcpm.card import Card
from mpcpm.registry import Registry
from mpcpm.source import SourceError

RECIPE = """
id: {id}
name: {name}
kind: os
status: verified
summary: test
source:
  type: manual
requires:
  firmware: ["1.3.0.12"]
hosted:
  sampleboot:
    base: 'autorun/mods/{{id}}'
install:
  - {{mode: tree, from: '*/autorun', to: 'autorun', claims: ['autorun']}}
"""


def write_recipe(root, id="thing", name="Thing"):
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{id}.yaml"
    path.write_text(RECIPE.format(id=id, name=name))
    return path


class FakeGitHub:
    def latest_release(self, repo):
        raise SourceError(f"{repo}: no release in this test")


def put(root, rel, content=""):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """The prefetch runs on every state request; the firmware page is not a test."""
    monkeypatch.setattr(server.stock, "fetch", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def forget_parses(monkeypatch):
    """Each test starts without another test's parsed snapshot held in memory."""
    monkeypatch.setattr(recognise, "_snapshot_cache", {})


@pytest.fixture
def card(tmp_path):
    root = tmp_path / "CARD"
    root.mkdir()
    c = Card(root)
    # Shaped like a real card: SampleBoot, one system under its menu, labelled the
    # way the menu labels it.
    put(root, "autorun/sampleboot/sampleboot.sh", "#!/bin/sh\n")
    put(root, "autorun/mods/Thing-1.0/sampleboot.txt", "Thing 1.0\n")
    c.init("1.3.0.12")
    return c


def make_app(tmp_path, card):
    reg = tmp_path / "reg"
    write_recipe(reg)
    return server.App(Registry.load(reg), card, github=FakeGitHub())


def no_scan(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("the card was walked when a snapshot should have been used")

    monkeypatch.setattr(recognise, "scan", boom)


def count_scans(monkeypatch, wrap=None):
    calls = []

    def counted(card, registry):
        calls.append(time.time())
        return wrap(card, registry) if wrap else []

    monkeypatch.setattr(recognise, "scan", counted)
    return calls


# --------------------------------------------------------------- the snapshot
def test_a_scan_is_written_where_the_next_start_can_read_it(tmp_path, card):
    app = make_app(tmp_path, card)
    state = app.state()

    assert [e["id"] for e in state["found"]] == ["thing"]
    assert recognise.snapshot_path(card).is_file()
    stored, at = recognise.snapshot(card, app.registry)
    assert [e.id for e in stored] == ["thing"]
    assert at and abs(at - time.time()) < 60


def test_the_second_request_reads_the_snapshot_and_never_walks_the_card(tmp_path, card,
                                                                       monkeypatch):
    app = make_app(tmp_path, card)
    first = app.state()
    no_scan(monkeypatch)
    again = app.state()

    assert [e["id"] for e in again["found"]] == [e["id"] for e in first["found"]]
    # The recipe comes back attached to the entry, not as a bare id in a dict.
    assert again["found"][0]["name"] == "Thing"
    assert again["found"][0]["version"] == "1.0"


def test_a_page_load_walks_the_card_once_not_once_per_section(tmp_path, card,
                                                              monkeypatch):
    """`state()` and the catalogue both read what is on the card: one reading."""
    app = make_app(tmp_path, card)
    real = recognise.scan
    calls = count_scans(monkeypatch, wrap=real)
    state = app.state()

    assert len(calls) == 1
    assert state["catalogue"], "the catalogue still knows what the card holds"


def test_the_response_says_how_old_the_reading_is(tmp_path, card):
    app = make_app(tmp_path, card)
    state = app.state()

    assert state["scan"]["age"] < 5
    assert state["scan"]["stale"] is False
    assert state["scan"]["ms"] is not None
    assert state["build"]["ms"] > 0


def test_an_old_snapshot_is_painted_and_refreshed_behind_the_request(tmp_path, card,
                                                                   monkeypatch):
    app = make_app(tmp_path, card)
    app.state()
    # Age the snapshot past the refresh window, as a server left running overnight
    # would find it.
    snap = recognise.snapshot_path(card)
    data = json.loads(snap.read_text())
    data["at"] = time.time() - 3600
    data["entries"] = []               # the reading the page should paint first
    snap.write_text(json.dumps(data))

    real = recognise.scan
    calls = count_scans(monkeypatch, wrap=real)
    state = app.state()

    assert state["found"] == [], "the request must not wait for a fresh walk"
    assert state["scan"]["stale"] is True
    for _ in range(100):
        if calls:
            break
        time.sleep(0.02)
    assert calls, "a stale snapshot is refreshed in the background"
    # ...and the next request sees the fresh reading, not the old one.
    for _ in range(100):
        if app.state()["found"]:
            break
        time.sleep(0.02)
    assert [e["id"] for e in app.state()["found"]] == ["thing"]


def test_rescan_walks_the_card_even_with_a_young_snapshot(tmp_path, card, monkeypatch):
    app = make_app(tmp_path, card)
    app.state()
    real = recognise.scan
    calls = count_scans(monkeypatch, wrap=real)
    state = app.state(fresh_scan=True)

    assert len(calls) == 1
    assert [e["id"] for e in state["found"]] == ["thing"]
    assert state["scan"]["age"] == 0.0


# ----------------------------------------------------------- what it invalidates
def test_a_write_in_this_process_makes_the_next_request_scan_again(tmp_path, card,
                                                                  monkeypatch):
    """An install, a remove or an adopt changes the card: the snapshot cannot stand."""
    app = make_app(tmp_path, card)
    app.state()
    card.save_state(card.state())        # stands in for any write mpcpm makes
    real = recognise.scan
    calls = count_scans(monkeypatch, wrap=real)
    app.state()

    assert len(calls) == 1, "a write must not be followed by a stale card view"


def test_an_interaction_updates_the_reading_and_reconciles_it_behind(
        tmp_path, card, monkeypatch):
    """A write drops what it invalidated, and a real scan follows it in a thread."""
    app = make_app(tmp_path, card)
    app.state()
    # Something appears on the card the way another process would leave it.
    put(card.root, "autorun/mods/Other-2.0/sampleboot.txt", "Other 2.0\n")
    app._card_changed()

    # The action does not wait for a walk: that is the whole trade.
    calls = count_scans(monkeypatch)
    for _ in range(100):
        stored, _at = recognise.snapshot(card, app.registry)
        if "Other-2.0" in [e.label for e in stored]:
            break
        time.sleep(0.02)
    assert "Other-2.0" in [e.label for e in stored]
    # A page load still walks nothing: the reading is there.
    state = app.state()
    assert any(e["label"] == "Other-2.0" for e in state["found"])
    assert calls == []


def test_a_write_drops_the_entry_it_invalidated_before_any_walk(tmp_path, card,
                                                                monkeypatch):
    """Install or remove: the entry for that id stops claiming what it claimed."""
    app = make_app(tmp_path, card)
    assert [e["id"] for e in app.state()["found"]] == ["thing"]
    realise = recognise.scan
    monkeypatch.setattr(recognise, "scan", lambda card, registry: [])   # no rescan needed
    recognise.drop_snapshot(card, {"thing"})
    monkeypatch.setattr(recognise, "scan", realise)

    stored, at = recognise.snapshot(card, app.registry)
    assert stored == []
    # The reading's age is untouched: it is the same reading minus one fact.
    import json as _json
    assert at == _json.loads(recognise.snapshot_path(card).read_text())["at"]


def test_an_entry_whose_recipe_left_the_registry_is_still_reported(tmp_path, card):
    """The folder is on the card whether or not a recipe still describes it."""
    app = make_app(tmp_path, card)
    app.state()
    snap = recognise.snapshot_path(card)
    data = json.loads(snap.read_text())
    data["entries"][0]["recipe"] = "gone"
    snap.write_text(json.dumps(data))

    state = make_app(tmp_path, card).state()
    entry = state["found"][0]
    assert entry["status"] == "unrecognised"
    assert "no longer in the registry" in entry["reason"]


def test_a_missing_snapshot_is_a_scan_rather_than_a_blank_card(tmp_path, card,
                                                              monkeypatch):
    """A blank card view would offer an install on top of everything already there."""
    app = make_app(tmp_path, card)
    state = app.state()
    assert [e["id"] for e in state["found"]] == ["thing"]
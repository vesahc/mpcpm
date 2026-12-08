"""The author-identity gate, tested on the cases that decide whether it is useful.

The gate exists because a commit is credited to the account that owns its author
email: `97604420+vesahc@users.noreply.github.com` is a stranger's account, and 33
commits in this repo's history were credited to that person while every other check
stayed green. It has to catch that without ever standing in a contributor's way.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

import check_author_identity as gate  # noqa: E402


def entry(sha: str, email: str, subject: str = "a commit") -> str:
    return f"{sha}\x00{email}\x00{subject}"


def test_this_accounts_own_address_passes():
    assert gate.offenders([entry("a1", gate.CANONICAL)]) == []


def test_a_contributors_noreply_address_passes():
    # Their id, their login: nothing about this repo's account.
    assert gate.offenders([entry("a1", "12345678+someoneelse@users.noreply.github.com")]) == []


def test_a_plain_work_address_passes():
    assert gate.offenders([entry("a1", "someone@example.com")]) == []


def test_the_old_login_only_address_is_not_flagged():
    """GitHub resolves that one by login, so it credits the right person already."""
    assert gate.offenders([entry("a1", "vesahc@users.noreply.github.com")]) == []


def test_a_foreign_id_under_this_login_is_flagged():
    bad = gate.offenders([entry("7f99e7a", "97604420+vesahc@users.noreply.github.com",
                                "release notes: the last two row fixes")])
    assert bad == [("7f99e7a", "97604420+vesahc@users.noreply.github.com",
                    "release notes: the last two row fixes")]


def test_the_login_match_ignores_case():
    assert gate.offenders([entry("a1", "97604420+Vesahc@users.noreply.github.com")])


def test_malformed_log_lines_are_skipped_not_fatal():
    assert gate.offenders(["", "just a sha", "a\x00b"]) == []


def test_the_gate_passes_on_this_repositorys_history():
    """The history was rewritten to fix exactly this; it has to stay fixed."""
    out = subprocess.run([sys.executable, "scripts/check_author_identity.py", "--all"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr

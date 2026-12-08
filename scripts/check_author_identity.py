#!/usr/bin/env python3
"""Fail a commit that claims to be this account but carries a different GitHub id.

A GitHub noreply address is `<account id>+<login>@users.noreply.github.com`, and
GitHub credits a commit to whichever account owns that id. So a hand-written id is
not a cosmetic slip: mpcpm's history once carried 33 commits authored as
`97604420+vesahc@users.noreply.github.com`, which belongs to a stranger's account,
and the branch, blame and contributor graph attributed every one of them to that
person while the local `git log` read "vesahc".

The check is deliberately narrow. It only flags addresses that *claim* to be this
account (local part `vesahc`) while carrying an id that is not the right one, so a
contributor's own `12345+theirlogin@users.noreply.github.com` passes untouched.
Running it over the whole history is also fine: every commit that ever landed is
already authored correctly.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

CANONICAL = "100060589+vesahc@users.noreply.github.com"
# An id-bearing noreply address for this account, whatever the id says.
CLAIMS_TO_BE_HERE = re.compile(r"^\d+\+vesahc@users\.noreply\.github\.com$", re.I)


def offenders(entries: list[str]) -> list[tuple[str, str, str]]:
    """(sha, email, subject) for each commit whose address claims this account wrongly."""
    bad: list[tuple[str, str, str]] = []
    for line in entries:
        parts = line.split("\x00")
        if len(parts) != 3:
            continue
        sha, email, subject = parts
        if email == CANONICAL:
            continue
        if CLAIMS_TO_BE_HERE.match(email.strip()):
            bad.append((sha, email.strip(), subject))
    return bad


def git_log(revision_range: str) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--format=%h%x00%ae%x00%s", revision_range],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        raise SystemExit(f"git log failed for {revision_range!r}: {out.stderr.strip()}")
    return [line for line in out.stdout.splitlines() if line]


def range_for(base: str | None) -> str:
    """The commits worth checking: the new ones when there is a base, HEAD when not.

    A force-push event can name a `before` this clone has never seen, and a first push
    on a branch has none at all, so an unresolvable base falls back to the whole
    history rather than skipping the check.
    """
    if not base:
        return "HEAD"
    if subprocess.run(["git", "cat-file", "-e", f"{base}^{{commit}}"],
                      capture_output=True).returncode == 0:
        return f"{base}..HEAD"
    return "--all"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="base", default=None,
                        help="the commit the new work starts after (default: HEAD only)")
    parser.add_argument("--all", action="store_true", help="check every commit reachable")
    args = parser.parse_args()

    revision_range = "--all" if args.all else range_for(args.base)
    bad = offenders(git_log(revision_range))
    if not bad:
        return 0

    print(f"{len(bad)} commit(s) claim to be this account but carry a different GitHub id:\n")
    for sha, email, subject in bad:
        print(f"  {sha}  {email}")
        print(f"           {subject}")
    print(f"\nA noreply address is <account id>+<login>@users.noreply.github.com, and the id\n"
          f"decides whose face GitHub shows. This repo's is\n  {CANONICAL}\n"
          f"Read it from GET /users/vesahc; never hand-write it and never copy it from\n"
          f"another repo. Fix an affected commit with\n"
          f'  git commit --amend --author="vesahc <{CANONICAL}>"\n'
          f"or rebase the range, then push again.")
    return 1


if __name__ == "__main__":
    sys.exit(main())

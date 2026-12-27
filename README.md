# mpcpm

**Track what is on your Akai MPC Sample card, and know when it moves.**

Boot menus, alternative OSes, Plug-ins, mods and games for the MPC Sample are just
files on a microSD card, so they go stale silently. mpcpm keeps one list where every
row carries the state it has on *your* card: installed, current, update available,
held because your stock firmware refuses it, parked. Installing is how it acts on what
it finds. Works with MPC Sample cards on firmware 1.3.0.12 and 1.4.0.8.

Version **0.6.0**. What changed: [CHANGELOG.md](CHANGELOG.md).

[![Tests](https://github.com/vesahc/mpcpm/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/vesahc/mpcpm/actions/workflows/tests.yml)
[![Latest release](https://img.shields.io/github/v/release/vesahc/mpcpm?sort=semver)](https://github.com/vesahc/mpcpm/releases/latest)
[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)
[![Python >=3.10](https://img.shields.io/badge/python-%3E%3D3.10-blue)](https://www.python.org/downloads/)

## Why use it

An MPC Sample card ends up as a pile of folders from a dozen GitHub repos, each with
its own README and install rules. mpcpm turns that into one managed list for firmware
1.3.0.12 and 1.4.0.8 cards:

- **One view of the whole card.** See every OS, menu, mod, Plug-in, game and tool on
  the card, the version you have, the newest release, and whether a release fits your
  firmware without checking each project page.
- **Updates surface themselves.** A newer release shows on the row with its size and
  checksum; `plan` or a dry run shows what would download and where it would land before
  anything is written.
- **Fifty verified install recipes.** Each recipe was checked against the
  publisher's release: the archive, folder layout, checksum and destination for
  MP Selector, SampleBoot, Melodee or the stock 1.4 app. Tick several in the Catalogue
  and install them as one batch.
- **Clashes are caught first.** Two boot menus, or an OS and a menu that both want
  `autorun.sh`, are refused before a byte is written, with the package to remove named
  on the line.
- **Removal is reversible.** Remove moves files into `.mpcpm/trash/` and `restore` puts
  them back; Park hides a system from the boot menu without deleting anything. Only the
  separate `empty-trash` command is permanent.
- **Page or terminal, your choice.** `mpcpm serve` gives the clickable page;
  `check`, `plan` and `sync` do the same work in a script. Everything stays local except
  the GitHub lookups for release metadata.

> **Back up your card before any operation.** mpcpm writes files to a card the MPC boots
> from, and some packages add a boot script. It keeps a copy of every file it replaces,
> but only of what it wrote. `verified` means the install steps were checked, not that a
> package is safe. See [Safety and disclaimer](#safety-and-disclaimer).

## Install

Requires Python 3.10+. Download `mpcpm-0.6.0-py3-none-any.whl` from the
[releases page](https://github.com/vesahc/mpcpm/releases/latest), then:

```sh
python -m venv .venv && . .venv/bin/activate
pip install mpcpm-0.6.0-py3-none-any.whl
mpcpm --version
```

From a clone, `pip install -e .` does the same. The wheel carries the fifty
verified recipes and copies them to `~/.config/mpcpm/registry` on first run; a clone
reads `registry/` in the tree instead. `MPCPM_REGISTRY` overrides either.

## Quick start

Back up the card first. Plug it in and point mpcpm at it:

```sh
# macOS: cards mount under /Volumes; Linux: usually /media/$USER
mpcpm serve --card /Volumes/SAMPLER64
```

The page opens at http://127.0.0.1:8765. If one card is mounted, plain `mpcpm serve`
finds it; the **change** button on the page lists mounted and remembered cards, and can
open a Finder dialog or take a typed path. Every command also accepts `--card <path>`.

In the page:

1. Set the firmware selector to the card's line (SHIFT + PAD 8 -> Dev Enhancements).
2. **Import catalogue** adds the community catalogue (about 130 entries, mostly drafts
   to inspect). It is optional; the wheel already carries the 50 verified recipes.
3. The **Card** tab shows what is on this card. Open **Catalogue**, tick
   `installs to the card` (and any kind tab you want), tick the packages you want, and
   press **Install N selected**. A dry run shows sizes and checksums first.

![The Card view on a real card](docs/card-view.png)

Prefer a terminal? The same answers:

```sh
mpcpm check    # what is on the card, what each thing needs, what is blocked and why
mpcpm plan     # what an update would download, with sizes and checksums
mpcpm sync     # do it
```

## GitHub token (optional)

Anonymous GitHub allows 60 requests an hour. That is enough to browse and install the
verified recipes, but Import catalogue and refreshing many release checks can hit the
limit. A *fine-grained* personal access token with **Public Repositories (read-only)**
and nothing else raises it to 5000 an hour:

```sh
mpcpm auth <token>          # writes ~/.config/mpcpm/token, mode 0600
```

`GITHUB_TOKEN` and `GH_TOKEN` are read first if you would rather export one; `mpcpm auth`
alone says which source is in use. The page can save the same token from the log line
that reports the rate limit.

Even without a token, the release snapshot CI publishes (`registry/releases.json`,
refreshed hourly) answers the common lookups first and carries the authors'
published checksums, so a fresh install rarely needs those 60 requests.

## What the page does

The **Card** tab is this card and nothing else: what is on it (with Update and Remove),
what was taken off (with Reinstall or Forget), then parked builds and the trash. A package
that mpcpm never installed shows as **found** with **Adopt**, which records it without
touching a file. The **Catalogue** tab is everything the registry knows, sorted most
starred by default (newest release, type, needs attention, where it runs, and name are
also available), with a per-row action that fits: Install, Update, Adopt, or Carry for
something that lives on the computer. Installable rows carry a tick box, and the toolbar's
`Install N selected` button runs the ticked packages as one batch; a row blocked by a
clash says which package to remove instead of offering Install.

Four verbs, not four degrees of the same thing:

| Verb | What it does to the card | Way back |
|---|---|---|
| **Remove** | moves the files into `.mpcpm/trash/` and keeps the record that puts them back | `restore <id>` |
| **Park** | renames the menu folder to `_<name>` so the boot menu skips it. Nothing is deleted | `unpark` |
| **Forget** | drops mpcpm's record of an adopted package, or a removal record whose copy is gone. The files stay | `adopt` again |
| **Delete** | deletes one trash folder for good | none; `empty-trash --all` is the bulk form |

The page is one static file plus a JSON API on loopback, served from the same process.
The CLI stays the engine. [docs/guide.md](docs/guide.md) has the endpoint list, the
no-network-on-first-paint rule and the rest.

## Command line

| | |
|---|---|
| `mpcpm check [--firmware 1.3.0.12]` | what is on the card, what each thing needs, what is blocked and why |
| `mpcpm plan [--firmware …]` | the exact releases, sizes and checksums an install would use, written nothing |
| `mpcpm sync [--only id,id] [--dry-run]` | download, verify against the published checksum, install one or more packages |
| `mpcpm sync --only id --force-firmware` | try a build the gate refused; the override is recorded on the card |
| `mpcpm remove <id>` / `mpcpm restore <id>` | into the trash, and back out of it |
| `mpcpm purge <id>` | the same for a card with no record |
| `mpcpm adopt <ids>` / `mpcpm forget <id>` | record what a menu already put there, or drop that record |
| `mpcpm park --for 1.3.0.12` / `mpcpm unpark` | hide from the boot menu, and put it back |
| `mpcpm pin <id> --line 1.3 --release v1.6D` / `unpin <id> --line 1.3` | pin one firmware line to a release (`--latest` takes the newest with a build for it), or free it again. The other line is untouched |
| `mpcpm empty-trash <folder>` \| `--older-than 30` \| `--all` | the only permanent steps |
| `mpcpm recipes [--drafts] [--paid] [--host melodee]` | the registry, filtered |
| `mpcpm import` | clone the community catalogue into drafts |
| `mpcpm report <id>` | the paste-ready hardware evidence block |
| `mpcpm stock` | the newest Akai firmware, and how this card compares |
| `mpcpm compat` | which current software can read MPC2500-era project files |
| `mpcpm auth [token]` | keep a GitHub token for every command |

`--firmware` is the stock firmware the card is running (SHIFT + PAD 8 → Dev
Enhancements). It is a declaration, not a guess from a directory listing. If SampleBoot
is on the card it records what the device reported in
`autorun/sampleboot/detected-firmware.txt` (1.0.7 and newer) or `last-boot.log` (older
releases), and `check` uses that, saying where it came from.

## How it decides what you can install

- **Firmware gate, with a floor.** Not "does this support 1.4.0.8" but "does *this
  release*": Melodee runs on 1.4.0.8 from its own 0.8.0, SampQOL from 0.5.0.
- **An override is explicit and recorded.** `--only` is not consent. `--force-firmware`
  installs anyway and stores the gate's own words on the install entry.
- **Path claims.** `autorun/`, `autorun.sh` and `firmware/` have one owner, so two menus,
  or a menu plus a root-level OS, is refused before a byte is written.
- **Hosted installs.** The same archive lands in `firmware/<id>/` under MP Selector, in
  `autorun/mods/<Name>/` under SampleBoot, or at the card root with no menu.
- **Host gate and user data.** A plugin needs the thing it runs inside on the card, and
  `tracker/` (MPCTRACKER's songs) is created once and never overwritten.

[docs/guide.md](docs/guide.md#launchers-one-per-card-not-both) has the rest: recognition
of hand-built cards, `purge`, firmware detection, moving a card between firmwares, and
the launcher comparison table.

## Known gaps

- **JJOS-era hardware is out of scope** (CF cards, OS images). `mpcpm compat` still answers
  which current software reads those project files.
- **Extra root folders** some systems ship are not modelled, so those recipes stay drafts.
- **Firmware detection** reads a card declaration, SampleBoot's detected-firmware file, or
  its boot log. MP Selector writes nothing a computer can read.
- **In-app updaters** (Melodee and friends) are replaced folder-wise, not coordinated with.
- **Windows** runs `serve`, but the emulator preflight and `open` assume a POSIX host.

## Tests

`python -m pytest tests -q` runs the offline suite; CI runs it on Python 3.10, 3.12 and
3.13 (badge at the top). No network is needed for the archive, install, firmware gate,
catalogue import or card recognition tests.

## Safety and disclaimer

Back up your card before any operation. That is not boilerplate: this tool writes to a
card the MPC boots from, and one of the things it can write is a boot script.

**No warranty, and no responsibility for what a third-party package does.** mpcpm
downloads and extracts releases other people publish. `verified` means the install steps
were checked against the archive: where the files go, the checksum the release publishes,
the firmware it claims. It does not mean the package is safe, audited, or that it will
boot on your card. You install at your own risk, and the authors accept no liability for
data loss, a card that will not boot, or anything malicious inside a package you chose.

## Security

`pip-audit` and CodeQL run on every push and weekly, every action is pinned by commit
SHA, and the parts that matter are covered by tests rather than a scanner: absolute paths
and `..` entries in an archive are refused, symlinks are refused, and a download is
checked against the checksum its release publishes. Every install records **where its
checksum came from** (`upstream` or `none`), and a row installed without one says
`no sha256`, because an installed archive is not a verified one.

## License

MITNC-1.1, see [LICENSE](LICENSE): MIT-style terms for everyone except Excluded
Parties, AI labs that train or commission a general-purpose model on public work and
then either restrict public research while keeping their own models unrestricted, or
gate frontier access to an invitation-only or vetted group. The rule is conduct-based,
not a named company, and rights return 30 days after the conduct stops. Source-available,
not OSI Open Source. Fork it, ship it, sell it.

That covers this code only. The packages the recipes point at are other people's work
under their own terms; mpcpm references their releases and checks published hashes, it
does not bundle or relicense them. The imported catalogue is
[Sample Mods](https://samplemods.com/) data, CC BY 4.0, cloned at runtime and never
bundled. Not affiliated with, or endorsed by, Akai Professional or inMusic Brands.

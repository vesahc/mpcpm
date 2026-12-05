# mpcpm

A package manager for Akai MPC Sample SD cards.

Custom systems for the MPC Sample — boot menus, alternative OSes, mods — are all
just files on a microSD card. Nothing is flashed, so "updating" is copying new
files into the right place, keeping user data intact, and not installing a build
made for a different stock firmware. That is a package manager's job.

```
$ mpcpm check
  /Volumes/SAMPLER64
  firmware 1.4.0.8   launcher mpselector   registry 6 recipes

  GRIDZILLA             new      1.4.0     mpselector and gridzilla both claim 'autorun.sh' (blocks install)
  MPCTRACKER            new      0.1.1     not installed (1 path claim(s))
  Melodee               current  0.12.0    up to date
  MP Selector           current  1.3.0     up to date
  SampQOL OS            review   0.5.1     recipe not verified against a real release yet
  SampleBoot            held     1.0.6     built for 1.3.0.12; card is on 1.4.0.8

  1 ready · 3 held · nothing removed without --force
```

## Why this exists

Existing firmware trackers tell you a project shipped a release. They do not know
that the release is a 1.3.0.12 build you cannot run, or that it wants the same
`autorun.sh` your launcher already owns. Every awkward answer in this scene is a
dependency question in disguise:

- **Firmware gate.** ArpeggiGator and SampQOL patch the 1.3 stock app and cannot
  run on 1.4.0.8. SampleBoot is tested on 1.3.0.12 only. MP Selector is for
  1.4.0.8. A recipe declares what it was built for; the card declares what it is;
  anything else is *held*, not installed.
- **Path claims.** `autorun/`, `autorun.sh` and `firmware/` can only have one
  owner. Two launchers, or a launcher plus a root-level OS, is an impossible card
  and is refused before a byte is written.
- **Hosted installs.** Under MP Selector a system is not a root takeover, it is a
  folder inside `firmware/`. Same archive, different destination — decided from
  what is actually on the card.
- **User data.** MPCTRACKER keeps songs in `tracker/`. It gets created once and
  never overwritten.

## Install

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e .
```

## Use

```sh
mpcpm card init --card /Volumes/SAMPLER64 --firmware 1.4.0.8   # once per card
mpcpm check                                                    # what is there, what could be
mpcpm plan                                                     # the exact releases and their size
mpcpm sync --only melodee                                      # download, verify, install
mpcpm sync                                                     # everything safe
mpcpm remove mpctracker                                        # only files we installed
mpcpm lock                                                     # mpcpm.lock.json
```

`--firmware` is the stock firmware the card is running (SHIFT + PAD 8 → Dev
Enhancements shows it). It is a deliberate one-time declaration: guessing it from
a directory listing would be exactly the mistake this tool exists to prevent.

Nothing is deleted. Replaced files are copied to `.mpcpm/backup/<package>/<version>/`
first, and the installed set is recorded in `.mpcpm/state.json` on the card.

## Recipe format

One YAML file per project in `registry/`. `status: verified` means the archive
layout has been inspected and the install paths match; `draft` recipes are shown
but never installed.

```yaml
id: melodee
name: Melodee
kind: os                     # launcher | os | mod | tool
status: verified
source:
  type: github
  repo: keremimo/melodee-sample
  asset: '^Melodee-MPC-Sample-.*\.zip$'
  sha256_asset: '\.sha256$'  # use the author's own checksum file when published
requires:
  firmware: ["1.3.0.12", "1.4.0.8"]
hosted:                      # where it goes when a launcher owns the card root
  mpselector:
    base: 'firmware/{id}'
install:
  - mode: file
    from: 'autorun.sh'
    to: 'autorun.sh'
    claims: ["autorun.sh"]
  - mode: tree
    from: 'autorun'
    to: 'autorun'
    claims: ["autorun"]
```

`from` is a glob against archive paths (`*/WaveGrid` handles both
`WaveGrid/…` and `PROJECT-1.0/WaveGrid/…`). `claims` are card-relative paths the
package owns; identical claims across two packages is a conflict.

## Known gaps

- **SampleBoot hosting.** SampleBoot wants `autorun/mods/<name>/` plus a
  `sampleboot.txt` naming file. Not implemented, so under SampleBoot a root-level
  system is reported as a clash rather than installed into the menu. This is the
  biggest missing feature.
- **Firmware detection.** Manual declaration only. SampleBoot ships
  `autorun/sampleboot/firmware.txt`, a map of stock-app hashes to versions
  (`473fb726… 1.4.0.8`) — a card-side check is possible when someone with every
  firmware build to hand can test it.
- **In-app updaters.** Melodee updates itself, except under SampleBoot. The
  manager does not disable or coordinate with that yet.
- **Windows card paths** and a GUI. The CLI is the engine; the menu bar app is
  a thin layer over `check`/`sync`.

## Tests

```sh
python -m pytest tests -q
```

13 tests, no network: archive layout parsing, hosted remaps, the firmware gate,
user-data preservation, symlink refusal, conflict detection, version ordering.

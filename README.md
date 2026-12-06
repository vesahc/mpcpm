# mpcpm

**MPC package manager** — know what is on your Akai MPC Sample card, and when it
moves.

Current version: **0.2.0** — see [CHANGELOG.md](CHANGELOG.md) for what changed.

Custom systems for the MPC Sample — boot menus, alternative OSes, plugins and
mods — are all just files on a microSD card, so they go stale silently: nothing
tells you that a project you installed in October shipped a release, and nothing
tells you whether that release runs on the stock firmware you are on. Tracking
what you have is the job here; installing is how it acts on what it finds.

```
$ mpcpm check
  /Volumes/SAMPLER64
  firmware 1.4.0.8   launcher mpselector   registry 96 recipes

  GRIDZILLA             new      1.4.0     mpselector and gridzilla both claim 'autorun.sh' (blocks install)
  MPCTRACKER            new      0.1.1     not installed (1 path claim(s))
  SampleBoot            new      1.0.6     mpselector and sampleboot both claim 'autorun' (blocks install)
  SampQOL OS            new      0.5.1     not installed (1 path claim(s))
  Melodee               current  0.12.0    up to date
  MP Selector           current  1.3.0     up to date

  2 ready · 2 held · nothing removed without --force

  90 draft recipe(s) not shown — 'mpcpm recipes --drafts', 'mpcpm check --all'
```

## Why this exists

**Keeping a card current is the problem.** There are hundreds of mods for the MPC
Sample, and the tracking sites that catalogue them are good at discovery: finding
what exists. None of them know what is on *your* card, so none of them can tell
you that the plugin you installed in October has a new build, that the new build
wants a stock firmware you are not on, or that installing it would take the boot
slot the menu is using. The boot menus have the mirror problem: SampleBoot and MP
Selector are very good at *running* what is on the card, and have nothing to say
about managing it.

So the tracking is the point and the install is the consequence. The catalogue is
the tracking-site data in one list, and every row carries the state it has on
*your* card rather than in general: installed, current, update available, held
because the firmware refuses it, parked. "Nothing to update" is a real answer, not
a blank toolbar.

Every one of those states turns out to be a dependency question in disguise:

- **Firmware gate, with a floor.** Not just "does this support 1.4.0.8" but "does
  *this release* support 1.4.0.8". Melodee runs on 1.4.0.8 from 0.8.0, SampQOL
  from 0.5.0, SampleBoot needs its own 1.0.5. A recipe declares
  `1.4.0.8 (v0.8.0+)`, the card declares what it is, and anything short of that is
  *held* with the reason on one line.
- **Path claims.** `autorun/`, `autorun.sh` and `firmware/` can only have one
  owner. Two launchers, or a launcher plus a root-level OS, is an impossible card
  and is refused before a byte is written.
- **Hosted installs.** The same archive lands somewhere different depending on
  what is on the card: under MP Selector a system becomes `firmware/<id>/`, under
  SampleBoot it becomes `autorun/mods/<Name>/` *plus* a `sampleboot.txt` naming
  the menu entry. With no launcher, the same archive takes the card root.
- **User data.** MPCTRACKER keeps songs in `tracker/`. Created once, never
  overwritten.

## Install

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e .
```

## Use

```sh
mpcpm card init --card /Volumes/SAMPLER64 --firmware 1.4.0.8   # once per card
mpcpm import                                                   # the rest of the catalogue (see below)
mpcpm check                                                    # what is there, what could be
mpcpm check --firmware 1.3.0.12                                # "if I downgraded?" — nothing written
mpcpm plan                                                     # exact releases, sizes, checksums
mpcpm plan --firmware 1.3.0.12                                 # the same look, against another firmware
mpcpm sync --only melodee                                      # download, verify, install
mpcpm sync                                                     # everything safe
mpcpm remove mpctracker                                        # only files we installed
mpcpm trash                                                    # what is sitting in the trash
mpcpm restore mpctracker                                       # put it back
mpcpm empty-trash --older-than 30                              # or --all, to delete for good
mpcpm park --for 1.3.0.12                                      # hide systems that firmware cannot run
mpcpm unpark                                                   # put them back on the menu
mpcpm lock                                                     # mpcpm.lock.json
mpcpm recipes --paid                                           # paid / pay-what-you-want only
mpcpm recipes --host melodee                                   # plug-ins that run inside Melodee
mpcpm stock                                                    # newest Akai firmware, per model
```

**A fresh clone has six packages, not a catalogue.** Only hand-checked recipes
are committed; `mpcpm import` clones the [samplemods](https://samplemods.com)
catalogue and generates ~130 drafts on the spot (gitignored, so they never
drift). Drafts are listed for reference and cannot be installed until someone
inspects a release and writes the install steps. `mpcpm serve` says so on the
page when the import has not been run.

`--firmware` is the stock firmware the card is running (SHIFT + PAD 8 → Dev
Enhancements). It is a deliberate one-time declaration: guessing it from a
directory listing is the mistake this tool exists to prevent.

**Manual and paid items.** A project with no public repo (`source: type: manual`)
still gets tracked: the catalogue often publishes a page that changes when a new
build lands, recorded as `watch:`. `check` then reports the page's state, and once
you install a hand-downloaded archive with `mpcpm add <id> <file>` the same page
is compared against what you installed — a change shows up as an update, with the
archive's sha256 recorded either way. EMBER-8 is the worked example: its watch URL
is the shop's WordPress endpoint, so `check` prints the product's last-modified
date rather than a content hash.

Nothing is deleted. Replaced files are copied to `.mpcpm/backup/<package>/<version>/`
first, and the installed set is recorded in `.mpcpm/state.json` on the card.

**Removing is reversible.** `remove` moves the package's files into a dated
folder — `.mpcpm/trash/<YYYYMMDD-HHMMSS>-<id>/` — and keeps the record needed to
put them back, so `mpcpm restore <id>` is an undo. `mpcpm trash` lists what is
there with dates and sizes, `mpcpm empty-trash --older-than 30` or `--all`
deletes for good, and `--purge` on `remove` skips the trash when you mean it.
The GUI's Remove button says the same thing in its confirm.

Releases are cached on disk for 15 minutes (`MPCPM_CACHE_TTL`). When the GitHub
REST API is rate limited, the tool falls back to the releases Atom feed plus the
release page's asset list — both unauthenticated and unmetered — so `check` and
`sync` keep working without a token. Set `GITHUB_TOKEN` to raise the 60/hour
ceiling anyway.

## Registry

105 recipes: six verified by hand, 99 drafts generated from the
[samplemods.com](https://samplemods.com/) community catalogue
([`2wenty2wo/samplemods`](https://github.com/2wenty2wo/samplemods)). The catalogue
knows the repo, the firmware matrix, what each item runs inside, and whether it is
free, for 105 MPC Sample projects; it does not know what each archive looks like
inside, so imports land as drafts with no install steps until someone inspects a
release and writes them. Entries with no public repo are imported too, as
`source: manual` — visible, never resolvable.

```sh
mpcpm recipes --drafts      # the work queue
mpcpm check --all           # include drafts in the card view
```

**What "verified" means, and what it does not.** A verified recipe has install
steps a maintainer checked against the real release: the archive's internal
layout, the checksum, and the firmware gate. It does **not** mean the package has
been seen booting on hardware. That gap is worth naming, because it is the gap
other people can close:

```sh
mpcpm report melodee
```

prints a paste-ready block — id, release, asset, published checksum, firmware
gate, path claims — followed by the blanks only someone holding the machine can
fill in. Paste it into the [verification issue
form](.github/ISSUE_TEMPLATE/verification.yml) with what actually happened on the
device. A report is evidence, not a merge: a maintainer still writes or corrects
the recipe, and the report is credited in the commit that lands it.

The page does the same thing: every installed row has a **Report** button that
copies that block to the clipboard and opens the form. Same function, so the two
cannot produce different text.

**Layouts, not verification.** `mpcpm classify` reads each draft's archive
listing over range requests and names its shape — `autorun-fragment`,
`autorun-root`, `app-dir` or `mpcselector-firmware`. With `--json
registry/layouts.json` it writes a tracked inventory instead of touching the
recipe, which is what [the scheduled
workflow](.github/workflows/classify.yml) opens a PR with. A recognised layout
means "the files go here", never "this build runs": promotion to `verified` still
needs an install on hardware.

Recipe shape (`verified` installs; `draft` is shown and refused):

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
  firmware:
    - "1.3.0.12"
    - version: "1.4.0.8"
      min: "0.8.0"           # needs Melodee 0.8.0+ on this stock firmware
hosted:                      # where it goes when a launcher owns the card root
  mpselector:
    base: 'firmware/{id}'
  sampleboot:
    base: 'autorun/mods/{name}'
    write:
      sampleboot.txt: '{name} {version}'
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

Step modes: `tree` (a directory out of the archive), `file` (one file), `text`
(write a template, `{name}`/`{version}` substituted), `touch` (empty marker, e.g.
`sampleboot.inplace`). `from` is a glob against archive paths — `*/WaveGrid`
matches both `WaveGrid/…` and `PROJECT-1.0/WaveGrid/…`. `claims` are card-relative
paths the package owns; identical claims across two packages is a conflict.

Three more fields answer "will this even run here":

```yaml
hosts: ["melodee-sample"]   # it runs *inside* this software, so that must be on the card
runs_on: ["device"]         # device | desktop | browser — desktop tools are never card installs
price: pay-what-you-want    # free | paid | pay-what-you-want; paid items are tagged $
device: mpc-sample          # hardware family
```

`hosts` is a real gate, not a label: a CLAP plug-in that needs Melodee is *held*
with "runs inside melodee-sample — not on this card" until Melodee is present,
however it got there.

## Launchers: one per card, not both

MP Selector and SampleBoot do the same job — a menu at power-on — and both take
over the card root (`autorun/`, `autorun.sh`), so `mpcpm` refuses to install them
together. Pick one:

| | MP Selector 1.3.0 | SampleBoot 1.0.6 |
|---|---|---|
| Firmware | 1.4.0.8 only | 1.3.0.12 and 1.4.0.8 (1.0.5+) |
| Systems live in | `firmware/<id>/` | `autorun/mods/<Name>/` + `sampleboot.txt` |
| Failure mode | pick the Akai cover to boot stock | falls back to stock if a system doesn't start in 60s |
| Diagnostics | — | boot logs written to the card |
| Extras | cover flow, favourites, quit-to-menu | timeout, beeps, themes, hidden entries |

For a first install on real hardware, **SampleBoot** is the safer pick: the 60s
fallback and the on-card boot logs mean a system that fails to start doesn't cost
you a recovery session. MP Selector is the nicer menu once you know the card
works.

Switching later means removing one first (`mpcpm remove mpselector`), because
their claims collide.

## Moving a card between firmwares

A build made for another stock firmware does not start; SampleBoot falls back to
stock either way, so this is hygiene rather than safety. Two commands, neither of
which deletes anything:

```sh
mpcpm check --firmware 1.3.0.12     # what would 1.3 make of this card? nothing is written
mpcpm park --for 1.3.0.12           # hide what that firmware refuses, from the menu only
mpcpm unpark                        # put them back under the names they had
```

`park` renames `autorun/mods/<name>` to `_<name>`, which is SampleBoot's
convention for a hidden entry, and records the original name in `.mpcpm` so
`unpark` is exact. It refuses on any other launcher (that convention is
SampleBoot's alone), on a launcher or a root-installed system (there is no menu
folder to rename), and on a card with no menu — saying so rather than guessing.
Parking is direction-agnostic: `--for` is the target, so 1.4-only builds park on
a 1.3 card too.

The GUI does the same thing per row, plus **Update & unpark** when a parked
build publishes a version for the card's firmware.

## GUI

`mpcpm serve --card /Volumes/SAMPLER64` opens a dashboard on `127.0.0.1:8765`:
card identity, stock-firmware freshness, and the firmware the card is declared
to be running.

![The Card view on a real card](docs/card-view.png)

Two systems installed and current, one boot menu available to install, and the
toolbar saying "Nothing to update" because that is the true answer.

The **Card** tab is four subcategories, in order:

1. **On this card** — installed, each row with its version, state and the one
   line that explains it, plus Update or Remove.
2. **Not on this card — available to install** — verified packages that run on
   the recorded firmware, with Install.
3. **Parked** — installed but hidden from the boot menu (see below). Parked
   builds keep tracking their release: a version that runs on the card's
   firmware becomes *Update & unpark*, one that does not is reported as "0.2.0
   is out, but still built for another firmware", and Unpark only appears when
   the card's firmware can actually run the build. Parked systems that need
   another firmware are listed under `all firmware`, with a line saying how many
   are hidden and why.
4. **Trash** — what Remove took off, one row each with Restore. Emptying the
   trash stays on the command line: it is the only irreversible step.

The firmware selector filters both tabs; `all firmware` shows what needs a
different stock version instead of hiding it. A build the firmware refuses gets
a warning on its own row and its own **Park** button — only a boot *menu* that
cannot start is treated as critical, because that is the one thing that leaves
the card with nothing to boot.

The **Catalogue** tab is everything the registry knows, with per-row Install,
Carry, or Open depending on where the thing runs, and the community import as a
background job with live counts. **Check app updates** sweeps the tool repos in
parallel; **Submit** produces the paste-ready evidence block for
`mpcpm report`.

It is one static page plus a JSON API (`/api/state`, `/api/sync`,
`/api/firmware`, `/api/remove`, `/api/restore`, `/api/park`, `/api/unpark`,
`/api/import`, `/api/tools`, `/api/report`) served by a thread in the same
process — no Electron, no packaging, no code signing, identical on macOS and
Windows, and it binds to loopback only. The CLI remains the engine; the page
cannot express anything the resolver does not already allow.

## Stock firmware

`mpcpm stock` reads the newest official firmware per model and, given a card,
says how it compares:

```
$ mpcpm --card /Volumes/SAMPLER64 stock
  MPC Sample           newest 1.4.0      card 1.3.0.12   newer available
```

The source is mpcfirmware.com's firmware page, which embeds a machine-readable
map (`{"name":"MPC Sample","fw":"1.4.0"}`). Akai's own download page is
JS-rendered and only covers the MPC 3 line, not the Sample, so it is useless for
this. Versions compare by series: a card on `1.4.0.8` counts as the published
`1.4.0`.

**On detecting the installed stock version:** the card carries no stamp for it.
The only version tables in the ecosystem — `autorun/sampleboot/firmware.txt` and
MP Selector's `launch.sh` hash check — are read *on the device*, not written to
the card, so a PC cannot see what the MPC is running. `check` therefore warns when
no firmware is recorded and infers one when everything installed only runs on a
single version ("everything installed only runs on 1.4.0.8"), leaving the
confirmation to you.

## Known gaps

- **JJOS-era hardware is out of scope.** MPC1000/2500 use CF cards and an OS
  image, not SD-card autorun — a different problem, and this tool does not model
  it. What it does answer is which current software can *read* files made on
  those machines (`mpcpm compat`).
- **Extra root folders.** Some systems ship a top-level data folder alongside
  their autorun payload that must sit at the card root (MPC Simple's
  `MPC-Simple`). Not modelled yet, so those recipes stay drafts.
- **Firmware detection.** Manual declaration only. SampleBoot ships
  `autorun/sampleboot/firmware.txt`, a map of stock-app hashes to versions
  (`473fb726… 1.4.0.8`), which would allow a card-side check.
- **In-app updaters.** Melodee and some others update themselves; the manager
  replaces folders rather than coordinating with them.
- **Windows card paths.** `serve` runs, but the emulator preflight and the
  `open` verb assume a POSIX host; that is untested rather than supported.

## Tests

```sh
python -m pytest tests -q
```

80 tests, no network: archive layout parsing (including archives with no
directory entries), hosted remaps and generated name files, the firmware gate
including per-release floors, user-data preservation, symlink refusal, conflict
detection, version ordering, catalogue import.

## Security

What runs, and what it does not cover:

- **`pip-audit`** (`.github/workflows/security.yml`) on every push, PR and weekly —
  fails the build on a published advisory anywhere in the dependency tree.
  Dependabot alerts are the same OSV data, but they do not block a merge.
- **CodeQL** (`codeql.yml`) on push, PR and weekly — static analysis of this
  codebase. It reads our path handling, subprocess use and the local server. It
  cannot see a card, and it says nothing about the archives we download.
- **Every action is pinned by commit SHA** with its version in a comment, because
  a tag can be moved under us; Dependabot bumps the SHAs (`.github/dependabot.yml`).
- The parts that matter for what this tool actually does are covered by tests, not
  by a scanner: absolute paths and `..` entries in an archive are refused,
  symlinks are refused, and a download is checked against the checksum its release
  publishes.
- **Provenance, not just a hash.** Every install records where its checksum came
  from — `upstream` when the release publishes one, `none` when the bytes were
  accepted without one — and the row says so (`no sha256`), because an installed
  archive is not a verified one. Installs made before this was recorded show
  `checksum unrecorded` rather than being quietly assumed fine.

## License

MIT — see [LICENSE](LICENSE). Fork it, ship it, sell it.

That covers this code only. The launchers, OSes and plugins the recipes point at
are other people's work under their own terms: mpcpm references their releases
and checks published hashes, it does not bundle or relicense them. Installing
something through it is a download from the author's own page, on the author's
terms.

Not affiliated with, or endorsed by, Akai Professional or inMusic Brands.
MPC and Akai are trademarks of their respective owners; the name describes what
this tool manages, not where it comes from.

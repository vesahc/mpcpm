# mpcpm

**Track what is on your Akai MPC Sample card, and know when it moves.**

Systems for the MPC Sample (boot menus, alternative OSes, plugins, mods) are just
files on a microSD card, so they go stale silently. mpcpm keeps the whole
catalogue in one list where every row carries the state it has on *your* card:
installed, current, update available, held because your stock firmware refuses
it, parked. Installing is how it acts on what it finds.

Version **0.3.0**. What changed: [CHANGELOG.md](CHANGELOG.md).

> **Back up your card before the first install.** mpcpm writes files to the card,
> and some packages it installs add a boot script the MPC runs at power-on. Copy
> the whole card to your computer first and keep that copy until you know the card
> boots. mpcpm keeps a backup of every file it replaces under `.mpcpm/backup/`, but
> that only covers what this tool wrote: a card that was already broken, or built by
> hand from a forum post, has no such copy.
>
> Nothing here has been audited for you. `verified` is about install steps, not about
> whether a package is safe. See [Safety and disclaimer](#safety-and-disclaimer).

## Install

```sh
python -m venv .venv && . .venv/bin/activate
pip install mpcpm-0.3.0-py3-none-any.whl      # from the releases page
```

From a clone of this repo, `pip install -e .` does the same.

## Quick start

```sh
mpcpm card init --card /Volumes/SAMPLER64 --firmware 1.4.0.8   # once per card
mpcpm import                     # the community catalogue, about 130 more
mpcpm serve                      # http://127.0.0.1:8765
```

Open the page. That is the tool: install, update, remove, park, restore, and the
evidence for a report, without remembering a flag.

![The Card view on a real card](docs/card-view.png)

Two systems installed and current, one boot menu available to install, and the
toolbar saying "Nothing to update" because that is the true answer.

Prefer a terminal? The same answers, in three commands:

```sh
mpcpm check    # what is on the card, what each thing needs, what is blocked and why
mpcpm plan     # what an update would download, with sizes and checksums
mpcpm sync     # do it
```

```
$ mpcpm check
  /Volumes/SAMPLER64
  firmware 1.4.0.8   launcher sampleboot   registry 141 recipes

  Melodee               update   0.9.2 → 0.13.1     newer release available
  SampleBoot            current  1.0.6               up to date
  MPCTRACKER            held     0.1.1               built for 1.3.0.12; card is on 1.4.0.8
  MP Selector           new      1.3.1               both claim the boot slot (blocks install)
  ...

  3 ready · 2 held · nothing removed without --force
```

`mpcpm serve --card /Volumes/SAMPLER64` is worth using when more than one card is
mounted.

## What the page shows

The **Card** tab is this card and nothing else: three subcategories, in order.

1. **On this card**: installed, each row with its version, state and the one line
   that explains it, plus Update or Remove. A package that was already there
   before mpcpm ever saw the card shows as **found** with **Adopt**, which records
   it without touching a file; once adopted, the row tracks releases like any other
   and offers **Forget** instead of Remove. A build whose *newest release* wants
   another stock firmware keeps its row and names the firmware, because the copy on
   the card is not the thing being refused.
2. **Taken off this card**: the removal records, one row each with Reinstall, and
   no Reinstall at all where the claim it needs is taken (the boot slot, the card
   root), because a button that cannot work is worse than no button.
3. **Parked** and **Trash** are listed underneath: parked builds keep tracking
   their release, and trash rows carry Restore. Emptying the trash stays on the
   command line, because it is the only irreversible step.

Nothing installable is listed here. A banner at the top says how many packages run
on this card's firmware and are not on it, with one button into the Catalogue
carrying `installs to the card` and this firmware already selected, which is where
installing belongs: two tabs that both answer "what could go on here" is how a
1.4-only build ends up looking like something that is on a 1.3 card. An empty card
gets the same banner saying to start with a boot menu.

The firmware selector filters both tabs, and `all firmware` shows what needs a
different stock version instead of hiding it. A build the firmware refuses gets a
warning on its own row and its own **Park** button. Only a boot *menu* that cannot
start is treated as critical, because that is the one thing that leaves the card
with nothing to boot.

The **Catalogue** tab is everything the registry knows, with a per-row action that
fits the row: **Install** for something verified that is not on the card, **Update**
when there is a record and a newer release this card can take, **Adopt** for
something found on the card with no record, and a state badge otherwise. **Carry**
and **Open** cover the things that do not go on a card. `hide what is on the card`
narrows it to "what could I add", and the community import runs as a background job
with live counts. **Check app updates** sweeps the tool repos in parallel. Beside the
firmware dropdown, a small picker and **Submit** open the right GitHub form: hardware
evidence (with the paste-ready block from `mpcpm report`), a package request, or an
issue.

The page is one static file plus a JSON API (`/api/state`, `/api/sync`,
`/api/firmware`, `/api/remove`, `/api/restore`, `/api/park`, `/api/unpark`,
`/api/adopt`, `/api/forget`, `/api/import`, `/api/tools`, `/api/report`) served by
a thread in the same process. No Electron, no packaging, no code signing, loopback
only. The CLI stays the engine: the page cannot express anything the resolver does
not already allow.

**A page load never waits on the network.** Releases, watched shop pages and Akai's
firmware list all come from disk; the lookups go out together on the first request
and fill those caches behind the paint. A row with nothing cached says `not read
yet` for the second or two it takes to fill, and the page asks again on its own,
rather than holding the first paint behind a connect timeout.

## Command line

```sh
mpcpm card init --card /Volumes/SAMPLER64 --firmware 1.4.0.8   # once per card
mpcpm import                                                   # the rest of the catalogue
mpcpm check                                                    # what is there, what could be
mpcpm check --firmware 1.3.0.12                                # "if I downgraded?" nothing written
mpcpm plan                                                     # exact releases, sizes, checksums
mpcpm plan --firmware 1.3.0.12                                 # the same look, against another firmware
mpcpm sync --only melodee                                      # download, verify, install
mpcpm sync --only mpctracker --force-firmware                  # try a held build, recorded as such
mpcpm sync                                                     # everything safe
mpcpm remove mpctracker                                        # only files we installed
mpcpm purge gridzilla                                          # the same, with no record of it
mpcpm card status                                              # what is on it, adopted or not
mpcpm adopt sampqol,melodee                                    # record what a menu already put there
mpcpm forget sampqol                                           # drop that record, leave the files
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

`--firmware` is the stock firmware the card is running (SHIFT + PAD 8 → Dev
Enhancements). It is a deliberate one-time declaration, and it wins over anything
else. It is not guessed from a directory listing, which is the mistake this tool
exists to prevent. One thing is read rather than asked for: if SampleBoot is on the
card it writes what the device reported into `autorun/sampleboot/firmware.txt`, and
`check` uses that and says where it came from.

Nothing is deleted. Replaced files are copied to
`.mpcpm/backup/<package>/<version>/` first, and the installed set is recorded in
`.mpcpm/state.json` on the card.

**Removing is reversible.** `remove` moves the package's files into a dated folder
(`.mpcpm/trash/<YYYYMMDD-HHMMSS>-<id>/`) and keeps the record needed to put them
back, so `mpcpm restore <id>` is an undo. `mpcpm trash` lists what is there with
dates and sizes, `mpcpm empty-trash --older-than 30` or `--all` deletes for good,
and `--purge` on `remove` skips the trash when you mean it. The page's Remove
button says the same thing in its confirm.

**`remove` needs a record, and a record can go out of date.** A package whose own
installer keeps writing into its folder after mpcpm put it there is the case that
matters: GRIDZILLA's 1.4 build adds startup results and uploaded releases inside
`WaveGrid/`, and a launcher installed later takes the root `autorun.sh` that
GRIDZILLA's record still names. So `remove` takes the recorded files plus whatever a
recipe lists under `uninstall: paths:`, and it will not take a file another installed
package also lists, because the later install owns those bytes. What it kept is
printed by name. A recipe that leaves something on the MPC carries `uninstall:
device:`, and `remove` ends with the same `on the MPC:` line that install prints.

**`mpcpm purge <id>` is for the card that never had a record.** A system copied on
by hand, installed by its own installer, or left behind after its record was dropped
has no entry in `.mpcpm/state.json`, so `remove` cannot know its files. `purge` reads
the recipe's destinations instead, moves what it finds into the same trash so
`restore` still undoes it, and keeps any path an installed package claims, so a
launcher keeps its `autorun.sh` even though GRIDZILLA once wrote it. It comes back
without a record, because none of it was verified by this tool.

**A card made by hand is not empty.** Recognition reads three files the launcher
writes and nothing else: its own folder (which launcher and where its menu lives),
`autorun/sampleboot/firmware.txt` for the stock firmware the device reported, and
each entry's `sampleboot.txt`, whose first line is `<name> <version>`. Where that
line carries no version the folder name often does (`Melodee-0.5.1`,
`SampQOL-0.3.0`), and where neither does, the version is reported as unknown rather
than guessed.

Names are matched against `names:` in a recipe, falling back to its `name:`. A
folder that matches no recipe is reported as unrecognised, not attached to the
closest id, because half a match would make `remove` act on the wrong package.

`mpcpm card status` lists all of it as JSON. `check` puts what it recognised in the
list as `found`, keeps it out of every install path, and names the command that
records it:

```sh
mpcpm adopt sampqol,melodee      # ids as 'card status' reports them
mpcpm adopt sampqol --dry-run    # say what would be recorded, write nothing
```

An adopted record covers the package's folder, claims the paths its recipe claims
for this launcher, and stores what the menu said (`found: {path, label, evidence}`).
It is marked differently from an installed one on purpose: the archive was never
seen, so there is no hash to record and `check` prints `checksum unrecorded`. Data
folders at the card root are left out of the record and named, because
`tracker/` holds songs rather than the package.

`mpcpm forget <id>` is the undo: it drops an adopted record and touches nothing
else, so the files stay exactly where they are. It refuses a record mpcpm wrote
itself, because that record is the only thing `remove` has to go on.

Releases are cached on disk for 15 minutes (`MPCPM_CACHE_TTL`). When the GitHub
REST API is rate limited, the tool falls back to the releases Atom feed plus the
release page's asset list, both unauthenticated and unmetered, so `check` and
`sync` keep working without a token. Set `GITHUB_TOKEN` to raise the 60/hour
ceiling anyway.

## Why this exists

There are hundreds of mods for the MPC Sample. The tracking sites that catalogue
them are good at discovery: finding what exists. None of them know what is on your
card, so none of them can tell you that the plugin you installed in October has a
new build, that the new build wants a stock firmware you are not on, or that
installing it would take the boot slot the menu is using. The boot menus have the
mirror problem: SampleBoot and MP Selector are very good at *running* what is on
the card, and have nothing to say about managing it.

Keeping a card current is the problem this tool takes on. The install is the
consequence.

## How it decides what you can install

Every state on the page is a dependency question underneath:

- **Firmware gate, with a floor.** Not just "does this support 1.4.0.8" but "does
  *this release* support 1.4.0.8". Melodee runs on 1.4.0.8 from 0.8.0, SampQOL
  from 0.5.0, SampleBoot needs its own 1.0.5. A recipe declares
  `1.4.0.8 (v0.8.0+)`, the card declares what it is, and anything short of that is
  held with the reason on one line.
- **A held build needs an explicit override, and the override is recorded.** Naming
  an id with `--only` is not consent to install something the gate refused: it stays
  refused until you add `--force-firmware`, and then the gate's own words are stored
  on the install entry (`forced:`), ride in `/api/state`, and stay attached to the
  package afterwards. That is how a 1.3 build gets tried on a 1.4 card as an
  experiment: the claim is untouched, the card says which ones were installed
  outside theirs.
- **Path claims.** `autorun/`, `autorun.sh` and `firmware/` can only have one
  owner. Two launchers, or a launcher plus a root-level OS, is an impossible card
  and is refused before a byte is written.
- **Hosted installs.** The same archive lands somewhere different depending on what
  is on the card: under MP Selector a system becomes `firmware/<id>/`, under
  SampleBoot it becomes `autorun/mods/<Name>/` *plus* a `sampleboot.txt` naming the
  menu entry. With no launcher, the same archive takes the card root.
- **Host gate.** A plug-in runs *inside* something, and that something has to be on
  the card: a CLAP plug-in that needs Melodee is held with "runs inside
  melodee-sample, not on this card" until Melodee is there, however it got there.
- **User data.** MPCTRACKER keeps songs in `tracker/`. Created once, never
  overwritten.

## Tracking the catalogue

Six recipes are verified by hand and committed. The rest is generated:
`mpcpm import` clones the [samplemods.com](https://samplemods.com/) catalogue
([`2wenty2wo/samplemods`](https://github.com/2wenty2wo/samplemods)) and adds the
runmpc listing, writing about 130 draft recipes into gitignored directories. So a
fresh clone has six packages, not a catalogue, and the page says so until the
import has run.

Drafts are listed for reference and cannot be installed until someone inspects a
release and writes the install steps:

```sh
mpcpm recipes --drafts      # the work queue
mpcpm check --all           # include drafts in the card view
```

The catalogue knows the repo, the firmware matrix, what each item runs inside, and
whether it is free, for every MPC Sample project it lists. It does not know what
each archive looks like inside, which is why imports land as drafts.

**What `verified` means, and what it does not.** A verified recipe has install
steps a maintainer checked against the real release: the archive's internal layout,
the checksum, and the firmware gate. It does **not** mean the package has been seen
booting on hardware. That gap is worth naming, because it is the gap other people
can close:

```sh
mpcpm report melodee
```

prints a paste-ready block (id, release, asset, published checksum, firmware gate,
path claims) followed by the blanks only someone holding the machine can fill in.
Paste it into the [verification issue
form](.github/ISSUE_TEMPLATE/verification.yml) with what actually happened on the
device. A report is evidence, not a merge: a maintainer still writes or corrects
the recipe, and the report is credited in the commit that lands it. The page has
the same thing behind **Submit**, so the two cannot produce different text.

Evidence from someone else's hardware lives in the recipe's `tested:` list, with
who reported it and a link to where they said so, and it shows on the row only for
the firmware it is about. A report about 1.3 says nothing about a 1.4 card.

**Layouts, not verification.** `mpcpm classify` reads each draft's archive listing
over range requests and names its shape: `autorun-fragment`, `autorun-root`,
`app-dir`, `mpselector-firmware`, `stock-plugin`, `melodee-plugin`,
`plugin-installer` or `card-folder`. With `--json registry/layouts.json` it writes a
tracked inventory instead of touching the recipe, which is what [the scheduled
workflow](.github/workflows/classify.yml) opens a PR with. A recognised layout
means "the files go here", never "this build runs": promotion to `verified` still
needs an install on hardware.

The plug-in shapes exist to keep that class honest. `stock-plugin` claims each
`.clap` file on its own, so two plug-ins share `Plugins/` instead of clashing over
the folder. `melodee-plugin` copies the vendor folder for the app it belongs to.
`plugin-installer` is a package that ships its own `install.sh` and expects to run
as root: it gets a shape and **no steps**, because copying its files leaves a
plug-in the app never registered. `card-folder` is data with nothing that runs,
proposed at the card root with the destination still to be confirmed.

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
(write a template, `{name}`/`{version}` substituted), `touch` (empty marker, for
example `sampleboot.inplace`). `from` is a glob against archive paths, so
`*/WaveGrid` matches both `WaveGrid/…` and `PROJECT-1.0/WaveGrid/…`. `claims` are
card-relative paths the package owns; identical claims across two packages is a
conflict.

Three more fields answer "will this even run here":

```yaml
hosts: ["melodee-sample"]   # it runs *inside* this software, so that must be on the card
runs_on: ["device"]         # device | desktop | browser: desktop tools are never card installs
price: pay-what-you-want    # free | paid | pay-what-you-want; paid items are tagged $
device: mpc-sample          # hardware family
```

Two more say what to do once it is on the card, because a mod that patches the stock
app draws nothing until you are on the screen it patches, and that is indistinguishable
from a failed install:

```yaml
usage: '16 Levels, hold SHIFT: the B1/B2/B3 captions appear, B2 is the mod version.'
hazards:
  - 'When it restarts the Akai app from a menu, the MPC asks about the card script again; answer No.'
```

`usage` prints as `to see it:` at the end of an install, and both fields ride in
`/api/state` so the page can show them on an installed row.

**Manual and paid items.** A project with no public repo (`source: type: manual`)
still gets tracked: the catalogue often publishes a page that changes when a new
build lands, recorded as `watch:`. `check` then reports the page's state, and once
you install a hand-downloaded archive with `mpcpm add <id> <file>` the same page is
compared against what you installed, so a change shows up as an update, with the
archive's sha256 recorded either way. EMBER-8 is the worked example: its watch URL
is the shop's WordPress endpoint, so `check` prints the product's last-modified
date rather than a content hash.

## Stock firmware

`mpcpm stock` reads the newest official firmware per model and, given a card, says
how it compares:

```
$ mpcpm --card /Volumes/SAMPLER64 stock
  MPC Sample           newest 1.4.0      card 1.3.0.12   newer available
```

The source is mpcfirmware.com's firmware page, which embeds a machine-readable map
(`{"name":"MPC Sample","fw":"1.4.0"}`). Akai's own download page is JS-rendered and
only covers the MPC 3 line, not the Sample, so it is useless for this. Versions
compare by series: a card on `1.4.0.8` counts as the published `1.4.0`.

**On detecting the installed stock version:** the card carries no stamp for it. The
only version tables in the ecosystem (`autorun/sampleboot/firmware.txt` and MP
Selector's `launch.sh` hash check) are read *on the device*, not written to the
card, so a PC cannot see what the MPC is running. `check` therefore warns when no
firmware is recorded, and infers one when everything installed only runs on a
single version ("everything installed only runs on 1.4.0.8"), leaving the
confirmation to you.

## Moving a card between firmwares

A build made for another stock firmware does not start, and SampleBoot falls back to
stock either way, so this is hygiene rather than safety. Two commands, neither of
which deletes anything:

```sh
mpcpm check --firmware 1.3.0.12     # what would 1.3 make of this card? nothing is written
mpcpm park --for 1.3.0.12           # hide what that firmware refuses, from the menu only
mpcpm unpark                        # put them back under the names they had
```

`park` renames `autorun/mods/<name>` to `_<name>`, which is SampleBoot's convention
for a hidden entry, and records the original name in `.mpcpm` so `unpark` is exact.
It refuses on any other launcher (that convention is SampleBoot's alone), on a
launcher or a root-installed system (there is no menu folder to rename), and on a
card with no menu, saying so rather than guessing. Parking is direction-agnostic:
`--for` is the target, so 1.4-only builds park on a 1.3 card too.

The page does the same thing per row, plus **Update & unpark** when a parked build
publishes a version for the card's firmware. That update unparks the folder first,
installs, and re-parks it if the install fails.

## Launchers: one per card, not both

MP Selector and SampleBoot do the same job, a menu at power-on, and both take over
the card root (`autorun/`, `autorun.sh`), so `mpcpm` refuses to install them
together. Pick one:

| | MP Selector 1.3.1 | SampleBoot 1.0.6 |
|---|---|---|
| Firmware | 1.4.0.8 only | 1.3.0.12 and 1.4.0.8 (1.0.5+) |
| Systems live in | `firmware/<id>/` | `autorun/mods/<Name>/` + `sampleboot.txt` |
| Stock-app mods on 1.4 | recorded: the 1.3.1 notes name ArpeggiGator 0.1.2.1 and MINIMOD 0.12.0 opening from Cover Flow | no record for either mod |
| Failure mode | Cover Flow comes back after a minute and says it did not start | falls back to stock if a system doesn't start in 60s |
| Diagnostics | a log file per entry, passed to its start script | boot logs written to the card |
| Extras | cover flow, favourites, quit-to-menu | timeout, beeps, themes, hidden entries |

**On a 1.4.0.8 card, install MP Selector.** It is the only launcher with 1.4.0.8
support on record for the mods that patch the stock app rather than replacing it,
and it documents the one follow-up it needs: when the mod restarts the Akai app and
the MPC asks about the card script again, answer **No** to stay in the mod.
SampleBoot is the choice for a 1.3.0.12 card, and its on-card boot log is still the
best diagnostic when something does not start, because MP Selector only tells you
that it did not.

Either way, **a mod that patches the stock app is invisible until you are on the
screen it patches.** ArpeggiGator only draws anything inside 16 Levels: hold SHIFT
there and its B1/B2/B3 captions appear, with the version and firmware in B2 and B3,
and SHIFT + DATA opens its engine library. A boot that shows the plain Akai app is
not evidence that the mod failed; check that screen before changing anything else.

Switching later means removing one first (`mpcpm remove mpselector`), because their
claims collide.

## Known gaps

- **JJOS-era hardware is out of scope.** MPC1000/2500 use CF cards and an OS image,
  not SD-card autorun, so this tool does not model them. What it does answer is
  which current software can *read* files made on those machines (`mpcpm compat`).
- **Extra root folders.** Some systems ship a top-level data folder alongside their
  autorun payload that must sit at the card root (MPC Simple's `MPC-Simple`). Not
  modelled yet, so those recipes stay drafts.
- **Firmware detection.** Manual declaration only. SampleBoot ships
  `autorun/sampleboot/firmware.txt`, a map of stock-app hashes to versions
  (`473fb726… 1.4.0.8`), which would allow a card-side check.
- **In-app updaters.** Melodee and some others update themselves; the manager
  replaces folders rather than coordinating with them.
- **Windows card paths.** `serve` runs, but the emulator preflight and the `open`
  verb assume a POSIX host, so that is untested rather than supported.

## Tests

```sh
python -m pytest tests -q
```

119 tests, no network: archive layout parsing (including archives with no directory
entries), hosted remaps and generated name files, the firmware gate including
per-release floors, user-data preservation, symlink refusal, conflict detection,
version ordering, catalogue import, purge of files no record accounts for,
recognition of a card built by hand (firmware stamp, menu labels, adoption, the
undo, and what a remove after adoption may take), and the tombstone that stops
offering a reinstall its boot slot will not allow.

## Safety and disclaimer

Back up the card before the first install, and again before a firmware change. The
warning at the top is not boilerplate: this tool writes files to a card that the MPC
boots from, and one of the things it can write is a boot script.

**No warranty, and no responsibility for what a third-party package does.** mpcpm
downloads and extracts releases that other people publish. `verified` means the
install steps were checked against the archive: where the files go, the checksum the
release publishes, the firmware it claims to want. It does not mean the package is
safe, that anyone audited it, or that it will boot on your card. A package that runs
on the MPC can read and write the card, and a boot script runs at power-on with
whatever the device gives it.

You install at your own risk. The authors accept no liability for data loss, a card
that will not boot, samples or projects that disappear, or anything malicious inside
a package someone chose to install. What is actually done about it is listed under
[Security](#security): checksums where a release publishes one, a record of where
each checksum came from, refused archive paths and symlinks, and a card view that
marks anything installed without a published checksum.

## Security

What runs, and what it does not cover:

- **`pip-audit`** (`.github/workflows/security.yml`) on every push, PR and weekly:
  fails the build on a published advisory anywhere in the dependency tree.
  Dependabot alerts are the same OSV data, but they do not block a merge.
- **CodeQL** (`codeql.yml`) on push, PR and weekly: static analysis of this
  codebase. It reads our path handling, subprocess use and the local server. It
  cannot see a card, and it says nothing about the archives we download.
- **Every action is pinned by commit SHA** with its version in a comment, because a
  tag can be moved under us; Dependabot bumps the SHAs (`.github/dependabot.yml`).
- The parts that matter for what this tool actually does are covered by tests, not
  by a scanner: absolute paths and `..` entries in an archive are refused, symlinks
  are refused, and a download is checked against the checksum its release
  publishes.
- **Provenance, not just a hash.** Every install records where its checksum came
  from: `upstream` when the release publishes one, `none` when the bytes were
  accepted without one. The row says so (`no sha256`), because an installed archive
  is not a verified one. Installs made before this was recorded show `checksum
  unrecorded` rather than being quietly assumed fine.

## License

MIT, see [LICENSE](LICENSE). Fork it, ship it, sell it.

That covers this code only. The launchers, OSes and plugins the recipes point at
are other people's work under their own terms: mpcpm references their releases and
checks published hashes, it does not bundle or relicense them. Installing something
through it is a download from the author's own page, on the author's terms.

Not affiliated with, or endorsed by, Akai Professional or inMusic Brands. MPC and
Akai are trademarks of their respective owners; the name describes what this tool
manages, not where it comes from.

# mpcpm

**Track what is on your Akai MPC Sample card, and know when it moves.**

Systems for the MPC Sample (boot menus, alternative OSes, plugins, mods) are just
files on a microSD card, so they go stale silently. mpcpm keeps the whole
catalogue in one list where every row carries the state it has on *your* card:
installed, current, update available, held because your stock firmware refuses
it, parked. Installing is how it acts on what it finds.

Version **0.4.3**. What changed: [CHANGELOG.md](CHANGELOG.md).

> **Back up your card before any operation in this app.** mpcpm writes files to the
> card, and some packages it installs add a boot script the MPC runs at power-on, so
> every round of changes starts from a copy taken since the last one. mpcpm keeps a
> backup of every file it replaces under `.mpcpm/backup/`, but that only covers what
> this tool wrote: a card that was already broken, or built by hand from a forum post,
> has no such copy.
>
> Nothing here has been audited for you. `verified` is about install steps, not about
> whether a package is safe. See [Safety and disclaimer](#safety-and-disclaimer).

## Install

```sh
python -m venv .venv && . .venv/bin/activate
pip install mpcpm-0.4.3-py3-none-any.whl      # from the releases page
```

From a clone of this repo, `pip install -e .` does the same. The wheel carries the
thirteen verified recipes: the first run copies them to `~/.config/mpcpm/registry`,
which is then the directory `import` and your own recipes live in. A clone reads
`registry/` in the tree instead, and `MPCPM_REGISTRY` overrides either.

### GitHub token

Anonymous GitHub allows 60 requests an hour, and one page load can spend that. Make a
*fine-grained* personal access token with **Public Repositories (read-only)** and nothing
else, then:

```sh
mpcpm auth <token>          # writes ~/.config/mpcpm/token, mode 0600
```

Every command uses it (5000 requests an hour instead of 60). `GITHUB_TOKEN` and `GH_TOKEN`
are read first if you would rather export one; `mpcpm auth` alone says which source is in
use, never the token. The page can save the same token from the log line that reports the
rate limit.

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
  firmware 1.4.0.8   launcher sampleboot   registry 146 recipes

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
   their release, and trash rows carry Restore, plus a Delete that removes that one
   row for good. Clearing the whole trash stays on the command line, because that is
   the only bulk irreversible step.

Nothing installable is listed here, and asking what could be added is the
Catalogue's job, where the per-row button is the answer: Install, Update, Adopt, or
Carry for something that runs on the computer rather than the card. A card with nothing on
it yet gets one banner saying to start with a boot menu, with a button into that
filtered view.

Four words turn up on a row, and they are not four degrees of the same thing: two
move files, one renames a folder, one only edits a record, and one destroys.

| Verb | On which row | What it does to the card | Way back |
|---|---|---|---|
| **Remove** | an installed one, whose files mpcpm wrote | moves them into `.mpcpm/trash/<stamp>-<id>/` and keeps the record that puts them back, so the row becomes a trash row | `restore <id>` |
| **Park** | a system this firmware refuses, SampleBoot only | renames `autorun/mods/<Name>` to `_<Name>`, so the menu skips it. Nothing is deleted and no file is moved | `unpark` |
| **Forget** | an adopted one, whose files mpcpm never wrote | drops mpcpm's record of it. The files stay exactly where they are | `adopt` again |
| **Delete** | a trash row, either kind | deletes that one trash folder for good. A removal keeps its record, so the package still reads as removed rather than becoming installable again | none; `empty-trash --all` is the bulk form |

Park is about the boot menu rather than the files, and Forget is about the record;
Delete is the only one of the four that destroys anything. `remove --forget` drops a
removal record without restoring it, which is Forget's half for a tombstone.

The firmware selector filters both tabs, and `all firmware` shows what needs a
different stock version instead of hiding it. A build the firmware refuses gets a
warning on its own row and its own **Park** button. Only a boot *menu* that cannot
start is treated as critical, because that is the one thing that leaves the card
with nothing to boot.

The **Catalogue** tab is everything the registry knows, with a per-row action that
fits the row: **Install** for something verified that is not on the card, **Update**
when there is a record and a newer release this card can take, **Adopt** for
something found on the card with no record, and a state badge otherwise. **Carry**
and **Show folder** cover the things that do not go on a card. `hide installed`
drops what mpcpm has a record of, and the community import runs as a background job
with live counts. **Check app updates** sweeps the tool repos in parallel. Beside the
firmware dropdown, a small picker and **Submit** open the right GitHub form: hardware
evidence (with the paste-ready block from `mpcpm report`), a package request, or an
issue.

The page is one static file plus a JSON API (`/api/state`, `/api/sync`,
`/api/firmware`, `/api/cards`, `/api/card`, `/api/card/ask`, `/api/remove`,
`/api/restore`,
`/api/park`, `/api/unpark`,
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
mpcpm --version                                                # what you are running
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
mpcpm empty-trash .mpcpm/trash/20261208-101500-thing           # delete one row for good
mpcpm empty-trash --older-than 30                              # or --all, to clear it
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

**Removing is reversible, and it needs a record.** `remove` moves the package's
files into a dated trash folder and keeps the record that puts them back, so
`restore <id>` is the undo, `empty-trash <folder>` deletes one row for good, and
`empty-trash --all` is the only bulk permanent step. A record can go out of date: GRIDZILLA's 1.4 build keeps writing inside
`WaveGrid/` after the install, and a launcher installed later takes the `autorun.sh`
that record still names. So `remove` takes the recorded files plus a recipe's
`uninstall: paths:`, refuses any file another installed package lists, and prints
what it kept; `uninstall: device:` covers the half that lives on the MPC.

**`purge <id>` is for a card with no record**: copied by hand, installed by its own
installer, or left after the record was dropped. It reads the recipe's destinations,
moves what it finds into the same trash, keeps any path an installed package claims,
and comes back without a record.

**A card made by hand is not empty.** Recognition reads what the launcher wrote and
nothing else: its own folder, `autorun/sampleboot/firmware.txt` for the firmware the
device reported, and each entry's `sampleboot.txt`, whose first line is
`<name> <version>`. Where that line has no version the folder name usually does
(`Melodee-0.5.1`); where neither does, the version is unknown rather than guessed.
Names match a recipe's `names:` (or its `name:`); a folder matching none is reported
unrecognised instead of attached to the closest id, because half a match would make
`remove` act on the wrong package.

`card status` prints all of it as JSON. `check` lists what it found, keeps it out of
every install path, and carries `mpcpm adopt <ids>` as a hint for the terminal:

```sh
mpcpm adopt sampqol,melodee      # record what a menu already put there
mpcpm adopt sampqol --dry-run    # say what would be recorded, write nothing
mpcpm forget sampqol             # drop that record, leave the files
```

An adopted record covers the package's folder, the claims its recipe makes for this
launcher, and what the menu said (`found: {path, label, evidence}`). It is marked
apart from an installed one on purpose: no archive was seen, so there is no hash and
`check` prints `checksum unrecorded`. Card-root folders that hold your work are left
out and named, because `tracker/` is songs rather than the package. `forget` is the
undo and touches no file; it refuses a record mpcpm wrote itself, since that is what
`remove` works from.

Releases are cached on disk for 15 minutes (`MPCPM_CACHE_TTL`). When the GitHub
REST API is rate limited, the tool falls back to the releases Atom feed plus the
release page's asset list, both unauthenticated and unmetered, so `check` and
`sync` keep working without a token. Set `GITHUB_TOKEN` to raise the 60/hour
ceiling anyway.

## Why this exists

The tracking sites are good at discovery: finding what exists. None of them know
what is on your card, so none can tell you that the plugin you installed in October
has a new build, that the build wants a firmware you are not on, or that installing
it would take the boot slot the menu is using. The menus have the mirror problem:
SampleBoot and MP Selector are very good at *running* what is on the card and have
nothing to say about managing it.

Keeping a card current is the problem this tool takes on. Installing is the
consequence.

## How it decides what you can install

Every state on the page is a dependency question underneath.

- **Firmware gate, with a floor.** Not "does this support 1.4.0.8" but "does *this
  release*". Melodee runs on 1.4.0.8 from its own 0.8.0, SampQOL from 0.5.0,
  SampleBoot from 1.0.5. A recipe declares `1.4.0.8 (v0.8.0+)`, the card says what
  it is, and anything short of that is held with the reason on one line.
- **A held build needs an explicit override, and the override is recorded.** Naming
  an id with `--only` is not consent: it stays refused until `--force-firmware`, and
  then the gate's own words are stored on the install entry as `forced:`, ride in
  `/api/state`, and stay attached. That is how a 1.3 build gets tried on a 1.4 card
  as an experiment, with the claim untouched.
- **Path claims.** `autorun/`, `autorun.sh` and `firmware/` have one owner. Two
  launchers, or a launcher plus a root-level OS, is an impossible card and is
  refused before a byte is written.
- **Hosted installs.** The same archive lands somewhere different depending on what
  is on the card: `firmware/<id>/` under MP Selector, `autorun/mods/<Name>/` plus a
  `sampleboot.txt` under SampleBoot, the card root with no menu.
- **Host gate.** A plug-in runs *inside* something, so that something has to be on
  the card, however it got there.
- **User data.** MPCTRACKER keeps songs in `tracker/`. Created once, never
  overwritten, and never part of an adopted record.

## Tracking the catalogue

Thirteen recipes are verified by hand and committed. The rest is generated:
`mpcpm import` clones the [samplemods.com](https://samplemods.com/) catalogue and
adds the runmpc listing, writing about 130 drafts into gitignored directories, so a
fresh clone has thirteen packages rather than a catalogue, and the page says so.

That catalogue data belongs to [Sample Mods](https://samplemods.com/), is licensed
[CC BY 4.0](https://samplemods.com/license), and every draft carries its source in a
`catalog:` field. The tool itself is [listed there](https://samplemods.com/tool/mpcpm/),
which is a nice mirror: the catalogue it reads lists it.

Drafts are listed for reference and cannot be installed until someone inspects a
release and writes the steps:

```sh
mpcpm recipes --drafts      # the work queue
mpcpm check --all           # include drafts in the card view
```

`verified` means the install steps were checked against the real release: archive
layout, checksum, firmware gate. It does not mean anyone watched it boot, and that
is the gap a report closes. `mpcpm report <id>` prints the paste-ready block and the
blanks only someone holding the machine can fill; **Submit** on the page runs the
same function. Someone else's hardware evidence lives in the recipe's `tested:`
list, attributed and linked, and shows only on the firmware it is about.

The recipe format, the eight archive shapes `mpcpm classify` recognises, and how
manual and paid items are tracked are in **[docs/recipes.md](docs/recipes.md)**.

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

**On detecting the installed stock version.** The card carries no firmware image;
that lives in the machine. A declaration wins, and failing one, SampleBoot writes
what the device reported into `autorun/sampleboot/firmware.txt` as a shasum line
(`b6584cba… 1.3.0.12`), so `check` and the page read it and say where it came from.
MP Selector records nothing a PC can read, so those cards still have to be told.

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
screen it patches.** ArpeggiGator draws nothing until you are inside 16 Levels: hold
SHIFT there for its B1/B2/B3 captions (version and firmware in B2 and B3), and
SHIFT + DATA for its engine library. A boot showing the plain Akai app is not
evidence the mod failed.

Switching later means removing one first (`mpcpm remove mpselector`): their claims
collide.

## Known gaps

- **JJOS-era hardware is out of scope.** MPC1000/2500 use CF cards and an OS image,
  not SD-card autorun, so this tool does not model them. What it does answer is
  which current software can *read* files made on those machines (`mpcpm compat`).
- **Extra root folders.** Some systems ship a top-level data folder alongside their
  autorun payload that must sit at the card root (MPC Simple's `MPC-Simple`). Not
  modelled yet, so those recipes stay drafts.
- **Firmware detection is one card deep.** A `card init --firmware` declaration
  wins, and failing that SampleBoot's `autorun/sampleboot/firmware.txt` is read;
  MP Selector records nothing readable from a PC, so its cards still have to be
  told.
- **In-app updaters.** Melodee and some others update themselves; the manager
  replaces folders rather than coordinating with them.
- **Windows card paths.** `serve` runs, but the emulator preflight and the `open`
  verb assume a POSIX host, so that is untested rather than supported.

## Tests

```sh
python -m pytest tests -q
```

196 tests, no network: archive layout parsing (including archives with no directory
entries), hosted remaps and generated name files, the firmware gate including
per-release floors, user-data preservation, symlink refusal, conflict detection,
version ordering, catalogue import, purge of files no record accounts for,
recognition of a card built by hand (firmware stamp, menu labels, adoption, the
undo, and what a remove after adoption may take), and the tombstone that stops
offering a reinstall its boot slot will not allow.

A separate CI job reads the author email of every new commit, because that is what
GitHub credits a commit to: a noreply address whose account id is not this account's
puts a stranger's name on the work while every other check stays green. It only
fails addresses claiming this account (`…+vesahc@…`) with a foreign id, so a
contributor's own address passes.

## Safety and disclaimer

Back up your card before any operation in this app. The warning at the top is not
boilerplate: this tool writes files to a card that the MPC boots from, and one of the
things it can write is a boot script.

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

The imported catalogue is [Sample Mods](https://samplemods.com/) data, CC BY 4.0.
It is cloned at runtime into a gitignored directory and never bundled in a release,
but the drafts it produces are derived from it, and the credit stays where the data
came from.

Not affiliated with, or endorsed by, Akai Professional or inMusic Brands. MPC and
Akai are trademarks of their respective owners; the name describes what this tool
manages, not where it comes from.

# The details behind the short README

Everything here is behaviour, not aspiration. The README says what the tool is and how
to start; this says how each part actually behaves.

## The page and its API

The page is one static file plus a JSON API on loopback: `/api/state`, `/api/sync`,
`/api/firmware`, `/api/cards`, `/api/card`, `/api/card/ask`, `/api/card/forget`,
`/api/token`, `/api/tools`, `/api/remove`, `/api/restore`, `/api/trash-delete`,
`/api/park`, `/api/unpark`, `/api/adopt`, `/api/forget`, `/api/import`, `/api/stage`,
`/api/uncarry`, `/api/reveal`, `/api/open`, `/api/report`, `/api/refresh`. It is served by a thread in
the same process. No Electron, no packaging, no code signing, loopback only. The CLI
stays the engine: the page cannot express anything the resolver does not already allow.

**A page load never waits on the network.** Releases, watched shop pages and Akai's
firmware list come from disk; the lookups go out together on the first request and fill
those caches behind the paint. A row with nothing cached says `not read yet` for the
second or two it takes, and the page asks again on its own: while anything is cold, and
for as long as `build.prefetching` says a sweep is in flight, so rows a slow sweep fills
repaint without a reload (the poll stops once the sweep ends, capped at 90 seconds), and
the bottom log prints `checking releases in the background` and `release check finished`
around each sweep, automatic or forced.
**Check app updates** calls `/api/tools` for the computer-side tools and then
`/api/refresh`, which starts a sweep that ignores the per-repo TTL, so pressing it asks
GitHub again for the card packages too.

Releases are cached for 15 minutes (`MPCPM_CACHE_TTL`). When the REST API is rate
limited the tool falls back to the releases Atom feed plus the release page's asset
list, both unauthenticated, so `check` and `sync` keep working, slowly. A token raises
the ceiling from 60 requests an hour to 5000; see the README for how to make one.

**The release inventory comes first.** CI refreshes `registry/releases.json` every six
hours (`mpcpm inventory`, `.github/workflows/inventory.yml`) with its own token and
commits the snapshot straight to `main` (`[skip ci]`); the wheel ships the copy from
its tag. Clients read it as a base layer under their own cache: for each key the newer
of the snapshot and a local read wins, snapshot entries carry the generated time (so
`release read X ago` stays honest) and count as fresh for 8 hours
(`MPCPM_INVENTORY_TTL`), and the published checksum files' hashes ride along so an
unauthenticated user gets the author's sha256 without spending a request. When the
newest copy is older than half that TTL the prefetch fetches the current file from
`raw.githubusercontent.com` into `~/.cache/mpcpm/inventory.json`
(`MPCPM_INVENTORY_URL`); a snapshot older than the TTL is ignored and the lookup goes
to GitHub as before. `Check app updates` still forces a real GitHub sweep.

## The verbs, in full

| Verb | On which row | What it does to the card | Way back |
|---|---|---|---|
| **Remove** | an installed one, whose files mpcpm wrote | moves them into `.mpcpm/trash/<stamp>-<id>/` and keeps the record that puts them back | `restore <id>` |
| **Park** | a system this firmware refuses, SampleBoot only | renames `autorun/mods/<Name>` to `_<Name>`, so the menu skips it. Nothing is deleted | `unpark` |
| **Forget** | an adopted one, whose files mpcpm never wrote; or a removed one whose copy is gone | drops mpcpm's record of it (for a removed one, the tombstone only). The files stay where they are | `adopt` again |
| **Delete** | a trash row, either kind | deletes that one trash folder for good | none; `empty-trash --all` is the bulk form |

`remove --forget` drops a removal record without restoring it. Nothing is deleted by
`remove`: replaced files are copied to `.mpcpm/backup/<package>/<version>/` first, and
the installed set is recorded in `.mpcpm/state.json` on the card.

**Removing is reversible, and it needs a record.** `remove` moves the recorded files
plus anything in the recipe's `uninstall: paths:`, refuses any file another installed
package lists, and prints what it kept. `uninstall: device:` covers the half that lives
on the MPC. A record can go out of date, so the recipe's list exists: GRIDZILLA's 1.4
build keeps writing inside `WaveGrid/` after the install, and a launcher installed
later takes the `autorun.sh` the old record still names.

**`purge <id>` is for a card with no record:** copied by hand, installed by its own
installer, or left after the record was dropped. It reads the recipe's destinations,
moves what it finds into the same trash, keeps any path an installed package claims,
and comes back without a record.

## A card made by hand

Recognition reads what the launcher wrote and nothing else: its own folder,
`autorun/sampleboot/detected-firmware.txt` or the boot log for the firmware the device
reported, and each entry's `sampleboot.txt`, whose first line is `<name> <version>`.
Where that line has no version the folder name usually does (`Melodee-0.5.1`); where
neither does, the version is unknown rather than guessed. Names match a recipe's
`names:` (or its `name:`); a folder matching none is reported unrecognised instead of
attached to the closest id, because half a match would make `remove` act on the wrong
package.

`card status` prints all of it as JSON. `check` lists what it found, keeps it out of
every install path, and carries `mpcpm adopt <ids>` as a hint:

```sh
mpcpm adopt sampqol,melodee      # record what a menu already put there
mpcpm adopt sampqol --dry-run    # say what would be recorded, write nothing
mpcpm forget sampqol             # drop that record, leave the files
```

An adopted record covers the package's folder, the claims its recipe makes for this
launcher, and what the menu said (`found: {path, label, evidence}`). No archive was
seen, so there is no hash and `check` prints `checksum unrecorded`. Card-root folders
that hold your work are left out and named, because `tracker/` is songs rather than the
package. `forget` is the undo and touches no file; it refuses a record mpcpm wrote
itself, since that is what `remove` works from.

## Stock firmware

`mpcpm stock` reads the newest official firmware per model and, given a card, says how
it compares:

```
$ mpcpm --card /Volumes/SAMPLER64 stock
  MPC Sample           newest 1.4.0      card 1.3.0.12   newer available
```

The source is mpcfirmware.com's page, which embeds a machine-readable map. Akai's own
download page is JS-rendered and covers the MPC 3 line, not the Sample. Versions compare
by series: a card on `1.4.0.8` counts as the published `1.4.0`.

**Detection is one card deep.** The card carries no firmware image; that lives in the
machine. A `card init --firmware` declaration wins, and failing that SampleBoot records
what it detected: `autorun/sampleboot/detected-firmware.txt` on 1.0.7 and newer, or the
`stock binary sha256 ..., firmware 1.3.0.12` line in `last-boot.log` on older releases
(with `boot-history.log` as a fallback). SampleBoot's `firmware.txt` is not read: it is
the launcher's list of known firmwares, not this card's. `check` and the page say where
the reading came from. MP Selector records nothing a PC can read, so those cards still
have to be told.

## Moving a card between firmwares

A build made for another stock firmware does not start, and SampleBoot falls back to
stock either way, so this is hygiene rather than safety. Two commands, neither of which
deletes anything:

```sh
mpcpm check --firmware 1.3.0.12     # what would 1.3 make of this card? nothing written
mpcpm park --for 1.3.0.12           # hide what that firmware refuses, from the menu only
mpcpm unpark                        # put them back under the names they had
```

`park` renames `autorun/mods/<name>` to `_<name>`, which is SampleBoot's convention for
a hidden entry, and records the original name so `unpark` is exact. It refuses on any
other launcher, on a launcher or a root-installed system, and on a card with no menu.
Parking is direction-agnostic: `--for` is the target, so 1.4-only builds park on a 1.3
card too. The page does the same per row, plus **Update & unpark** when a parked build
publishes a version for the card's firmware: it unparks, installs, and re-parks if the
install fails.

## Launchers: one per card, not both

MP Selector and SampleBoot do the same job, a menu at power-on, and both take over the
card root (`autorun/`, `autorun.sh`), so mpcpm refuses to install them together.

| | MP Selector 1.3.1 | SampleBoot 1.0.7 |
|---|---|---|
| Firmware | 1.4.0.8 only | 1.3.0.12 and 1.4.0.8 (1.0.5+) |
| Systems live in | `firmware/<id>/` | `autorun/mods/<Name>/` + `sampleboot.txt` |
| Stock-app mods on 1.4 | recorded: the 1.3.1 notes name ArpeggiGator 0.1.2.1 and MINIMOD 0.12.0 opening from Cover Flow | no record for either mod |
| Failure mode | Cover Flow comes back after a minute and says it did not start | falls back to stock if a system does not start in 60s |
| Diagnostics | a log file per entry, passed to its start script | boot logs written to the card, plus `detected-firmware.txt` from 1.0.7 |
| Extras | cover flow, favourites, quit-to-menu | timeout, beeps, themes, hidden entries |

**On a 1.4.0.8 card, install MP Selector.** It is the only launcher with 1.4.0.8 support
on record for the mods that patch the stock app rather than replacing it, and it
documents its one follow-up: when a mod restarts the Akai app and the MPC asks about the
card script again, answer **No** to stay in the mod. SampleBoot is the choice for a
1.3.0.12 card, and its on-card boot log is the best diagnostic when something does not
start, because MP Selector only tells you that it did not.

**A mod that patches the stock app is invisible until you are on the screen it
patches.** ArpeggiGator draws nothing until you are inside 16 Levels: hold SHIFT there
for its B1/B2/B3 captions, and SHIFT + DATA for its engine library. A boot showing the
plain Akai app is not evidence the mod failed.

**HS Boot** is the third verified menu. It boots both lines from one card: on 1.4 it
writes the root `autorun.sh` plus `boot/` and `os/`, on 1.3 a single `autorun/` tree.
Its 1.3 builds are still developer previews per the project README, and mpcpm does not
host systems under it yet: add one the way its README says, by copying the OS's release
`autorun` folder into `autorun/os/<name>/` on 1.3 or `os/<name>/` on 1.4.

## The catalogue, and the 60-request wall

Fifty recipes are verified by hand and committed. The rest is generated: `mpcpm
import` clones the [samplemods.com](https://samplemods.com/) catalogue and adds the
runmpc listing, writing about 130 drafts into gitignored directories, so a fresh clone
has fifty packages rather than a catalogue, and the page says so. That data belongs
to Sample Mods, is licensed CC BY 4.0, and every draft carries its source in a
`catalog:` field.

Drafts are listed for reference and cannot be installed until someone inspects a release
and writes the steps:

```sh
mpcpm recipes --drafts      # the work queue
mpcpm check --all           # include drafts in the card view
```

`verified` means the install steps were checked against the real release: archive
layout, checksum, firmware gate. It does not mean anyone watched it boot, and that is
the gap a report closes. `mpcpm report <id>` prints the paste-ready block; **Submit** on
the page runs the same function. Someone else's evidence lives in the recipe's `tested:`
list, attributed and linked, and shows only on the firmware it is about.

**Why a token matters.** Each recipe points at a GitHub repo, and the version, asset
list and checksum only exist there. A page load prefetches those releases for every
verified recipe, which is a dozen requests before you have done anything, and anonymous
GitHub allows 60 an hour. A token makes that a non-issue; the longer fix is to read a
CI-published inventory instead of polling (issue #31).

The recipe format, the archive shapes `mpcpm classify` recognises, and how manual and
paid items are tracked are in **[docs/recipes.md](recipes.md)**.

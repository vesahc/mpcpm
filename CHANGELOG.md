# Changelog

All notable changes to `mpcpm`. Versions are `MAJOR.MINOR.PATCH`.

## [Unreleased]

### Added

- **`mpcpm doctor`, the read-only card check.** One command and a Card page
  `Card check` block list what contradicts the card: clashing path claims, a
  menu installed with no root `autorun.sh` on 1.4, install records whose files
  or folder are gone, folders no recipe accounts for, duplicate folders for one
  package, retired copies still in the menu, a removal pointing at a missing
  trash folder, a parked flag pointing at a missing folder, `._` sidecars under
  the menu, trash size, and installed builds the firmware refuses. Each finding
  names its fix; nothing is written and nothing is fetched.
- **Pinning one firmware line.** `mpcpm pin <id> --line 1.3 --release v1.6D` sets,
  moves or `unpin`s one line's release in the recipe without touching the other line's
  build; `--latest` picks the newest release that publishes a build for the line. The
  write rewrites only the `variants:` block, so comments elsewhere in the recipe stay,
  and a `variants:` block added for a pin is removed again when its last pin is.
- **The release list behind a pin.** `GitHub.releases` reads a repo's recent releases
  (cached), and `newest_matching_release` / `cached_newest_matching` answer with the
  newest release whose assets match a line's pattern. A pinned line's "upstream is at"
  warning and the page's `pin_behind` now use it, so a newer tag that ships only another
  platform's build is not reported as an update the pin is holding back. The prefetch
  warms the list for pinned recipes.
- **The release inventory CI publishes (`registry/releases.json`).** An hourly
  Action (`.github/workflows/inventory.yml`) asks GitHub with the CI token about every
  verified recipe's repo (`mpcpm inventory`) and commits the snapshot with `[skip ci]`;
  the wheel ships the copy from its tag. Clients read it as a base layer under their
  own cache (`source.load_inventory`, `GitHub._cache_read`): for each key the newer of
  snapshot or local read wins, snapshot entries carry the generated time so
  `release read X ago` stays honest, and they count as fresh for 2 hours
  (`MPCPM_INVENTORY_TTL`) before GitHub is polled as before. Published checksum files
  are parsed into each entry's `sha256` map, so an unauthenticated user gets the
  author's hash without a request. When the newest copy is older than half that TTL
  the prefetch makes `fetch_inventory` fetch the current file from
  `raw.githubusercontent.com` into `~/.cache/mpcpm/inventory.json` (`MPCPM_INVENTORY_URL`).

### Changed

- **The release-reading age is printed once, beside `Check app updates`, instead of on
  every row.** One warm sweep stamps every release within seconds of itself, so
  `release read 156 h ago` on each row said one fact N times. When every row shown is
  older than a day the toolbar says `releases read <age>`; a row keeps its own line only
  when its reading is older than the one the rest share.
- **Rows update without a reload while a warm sweep runs.** `/api/state` carries
  `build.prefetching`; the page keeps polling every 2 s (capped at 90 s) while a sweep
  is in flight, instead of giving up after four cold-row retries that a ~57-lookup
  sweep outlasts, and the bottom log says `checking releases in the background` and
  `release check finished` so the sweep is visible even when nothing changes.
  `Check app updates` also calls `/api/refresh`, which starts a sweep
  that ignores the per-repo TTL, and then re-reads state: before this it refreshed only
  the computer-side tools and card packages waited for the 15-minute TTL.

### Fixed

- **Ctrl-C stops `serve` at once, even mid-sweep.** The prefetch and `/api/tools` ran
  their lookups on `ThreadPoolExecutor` workers, which are non-daemon and whose exit
  hook joins them: a cold sweep (~57 lookups, each up to a 30 s timeout) kept the
  process alive after the first Ctrl-C and the second broke the join with a
  `KeyboardInterrupt` traceback. Both pools are now `_DaemonPool` (daemon workers, real
  Futures, `shutdown()` retires idle workers), so stopping `serve` returns immediately;
  every cache write is a temp file plus an atomic replace, so an unfinished lookup
  loses nothing.
- **Parallel lookups no longer erase each other's cache entries.** `releases.json`,
  `watch.json` and `stats.json` were written with a read-modify-write from the
  prefetch's thread pool: a lookup that read the file before a sibling wrote put its own
  snapshot back and dropped the sibling's entry, so a refreshed repo kept its old
  `release read` timestamp sweep after sweep (HS Boot's pinned tag sat at six days beside
  fresh neighbours). Every write now takes a lock, re-reads the file, sets only its own
  key and replaces the file atomically.

## [0.6.0] - 2026-12-16

Per-firmware build steps, HS Boot verified, the boot menus on the Card page, and the
fixes picked up while testing on hardware.

### Added

- **Per-variant install steps.** `variants[].install` replaces the recipe's `install:`
  for that firmware line, for packages whose archive shape changes between lines.
  HS Boot is the case: its 1.3 zip is one `autorun/` tree, its 1.4 zip puts
  `autorun.sh`, `boot/` and `os/` at the archive root. `steps_for(launcher, firmware)`
  and `claims_for(launcher, firmware)` take the firmware now, plan/apply/remove, the
  resolver, recognition and the page pass the card's build, and hosted bases remap
  the variant's steps. `install_destinations` covers every variant's destinations.
  Without a matching variant (or a firmware) the recipe's own steps apply, so recipes
  without `variants:` are unchanged.
- **HS Boot verified.** `hs-boot` installs the HS Boot boot menu (preview 6) for both
  firmware lines: the 1.3 zip is one `autorun/` tree, the 1.4 zip puts `autorun.sh`,
  `autorun.json`, `autorun.check`, `boot/` and `os/` at the card root, each through its
  variant's `install:`. The latest tag preview.7 carries only `SHA256SUMS.txt`, so both
  lines pin `v0.1.0-preview.6`, and the asset patterns pin the plain builds rather than
  the Records, SD Card, Carousel or official editions. `sha256_asset` pins
  `SHA256SUMS.txt`, whose hashes match both zips. Firmware claims follow the project's
  table (1.3.0.12, 1.4.0.7, 1.4.0.8); the README records a 1.4.0.8 hardware run and
  says the 1.3 builds are developer previews, carried as a hazard. `card.detect_launcher`
  recognises HS Boot from `boot/hsboot` plus `autorun.json` (1.4) or the same pair under
  `autorun/` (1.3).
- **A pinned firmware line says so, and warns when it trails upstream.** A variant with
  `release:` is compared against its own tag, so a newer upstream release passing it by was
  invisible: the row read "up to date". `resolve.pin_summary` states the recipe's pin shape
  (`1.4.x follows latest, 1.3.x pinned to v1.6D`), and `Row.pin_behind` names the newest
  release when it is newer than the pin (`(upstream is at 2.1A)`, shown in amber). `check`
  prints it as a row note, and `/api/state` carries `pin` and `pin_behind` on both Card rows
  and catalogue rows, read from the cache only. The pin itself is still moved by a recipe
  edit; nothing advances it automatically.
- **MP DOOM verified.** `mp-doom` is a DOOM port that boots from the card's `autorun/`
  folder and quits back to the stock app on a short power press. The asset pattern pins
  `mp-doom-*-starter.zip` (the release also ships a Windows/Mac full-setup zip and a
  source zip) and `sha256_asset` pins `SHA256SUMS.txt`, whose hash matches the starter
  zip. The README states it was tested on 1.3.0.12, so that is the only line claimed.
  A hazard says the starter carries the shareware episode only, and the hosted
  MP Selector block keeps the catalogue's copy-in shape without a 1.4 boot claim.
- **MPC Simple promoted from a watched draft to a verified manual recipe.** The archive
  layout came from Beta 17's SD Card folder: a tree `SD Card/autorun` to the card's
  `autorun/`, a file `SD Card/autorun.sh` to the root (the 1.4 boot entry), and a tree
  `SD Card/MPC-Simple` for the program, Models and licence files; the PDFs and the
  Windows USB fix script sit outside `SD Card/` and are not installed. It installs with
  `mpcpm add mpc-simple <zip>`, since the full card zip is published only on
  SourceForge while the GitHub releases repo carries update packages only. The watch
  now reads the first RSS item's title instead of hashing the whole feed, whose channel
  pubDate changes on every request and would have reported a change every time.
  `version` is Beta 17; firmware stays 1.3.0.12, the only claim the draft and the
  SampleBoot table support. No hosted block: the Quick Start keeps the MPC-Simple
  folder at the card root while only autorun/ moves into a menu's systems folder, and
  a hosted block prefixes every step, so MPC Simple stays a root install until extra
  root folders are modelled. The Quick Start documents the menu paths (SampleBoot
  `autorun/mods/MPC-Simple`, HS Boot `autorun/os/MPC-Simple` on 1.3 and `os/MPC-Simple`
  on 1.4, Boot Thingy `autorun/apps/mpc-simple/autorun`) and lists no MP Selector.
- **With no boot menu on the card, the menus are listed on the Card page.** A
  "Boot menu · pick one" group leads the list with HS Boot, MP Selector and
  SampleBoot (whichever the registry knows), each with its own Install action; a
  1.4-only menu on a 1.3 card shows its refusal. When a package owns the boot slot
  the menu rows are blocked and the top banner names the package to remove; once a
  menu is installed the group disappears and the list goes back to card contents.
### Changed

- **The first `/api/state` of a run no longer waits on the release sweep.** `_prefetch`
  fired the lookups together and then waited up to `PREFETCH_BUDGET` (2.5 s) before the
  first paint; now it hands the sweep to a background thread and returns at once, so the
  page paints from the cache and the rows with nothing yet read "not read yet" until the
  page's own retry picks up the filled cache. The single-flight flag stays up until every
  job finishes, so a second request mid-sweep starts nothing. Last open item of #30.
### Fixed

- **A card with packages but no boot menu names what blocks the menu.** The banner
  fell through to "No boot menu is available for this card" whenever a package on
  the card claimed the boot slot: the launcher rows drop out of the installable set
  on the clash, so the old check never saw a ready menu. It now names the package
  that owns the slot (whatever the launcher rows say) and points at the menu rows
  below. When nothing blocks the menu, it says to install one of the menus listed
  below.
- **A found row no longer repeats its version.** The right column already shows
  `1.0b5 · found`, so the "on the card (1.0b5)" lead is dropped; a tail such as
  "catalogue only, no install steps yet" stays.
- **The card path in the header truncates instead of wrapping.** The card name and
  path stay on one line, with the path ellipsised and its full value on hover, so
  the identity row no longer wraps onto a second line beside the spare room.
- **A recent watched-page reading no longer adds a line to the row.** `page read` is
  printed on its own line only once the reading is older than a day, matching the
  release-reading rule; under a day the age rides on the state line's tooltip. A
  manual package's Card row had grown three meta lines beside the others.
- **Check app updates no longer calls repos without releases "could not be read".** Most
  of the desktop tool repos publish no release at all; GitHub answers that fine, and
  `/api/tools` now reports them as `no_release`, with the log reading `33 tools checked,
  18 have no published release` and only real failures (`rate limit`, network) counted
  in red as `could not be read`.
- **An adopted manual package reports a newer build on its watched page.** Adopt
  records no baseline token, so `_manual_row` only ever returned current: an adopted
  MPC Simple 1.0b5 ignored the feed naming Beta 17. With no baseline recorded, the
  version in the page's display is now compared with the installed label
  (`1.0-Beta-17` beats `1.0b5`), and a newer one resolves as an update.

## [0.5.0] - 2026-12-15

Thirty-four verified plug-in recipes, batch installs from the Catalogue, and a pass of card
and list fixes.

### Added

- **Twelve hdslave CLAP plug-ins verified.** Anvil, Cortex Filter, Foundry, Machine, MoonBass,
  Mystik, Necronomicon, Nexus, Psychic, Reverie, Slink Synthesizer and the eleven-plug-in bundle
  install from `Melodee/Plugins/hdslave/`, each claiming only its own `.clap` so several share the
  folder. The asset patterns pin the MPC Sample builds, skipping the SP-16 and desktop zips the
  same releases publish, and Machine and Reverie pin the release tag that last shipped an MPC
  Sample build. The projects state no stock firmware, so the recipes claim both lines Melodee
  runs on, 1.3.0.12 and 1.4.0.8, with `hosts:` set to Melodee and hdslaveOS. The bundle clashes
  with the individual plug-ins on their shared `.clap` claims by design.
- **Eighteen stock MPC VST2 plug-ins verified.** `1604 Drive`, `Disco Pole`, `MPC Guitar`,
  `NAM Player`, `DJ Effects` and `Pitch Snap` plus the twelve Fleet Warzone effects from
  `top-10-boards-mpc`, which publishes one zip per plug-in and so becomes twelve recipes. Each
  installs its folder under `VST2 Plugins/`. The READMEs that state firmware say 1.4.0 or later
  with Custom Plug-In Support, so the claims are `1.4.0.8`; `mpc-guitar` pins `v1.8.1` because its
  newest release has no assets. `mpc-plugins` pins the aarch64 zip, skipping the armv7, SDK and
  macOS builds in the same release, and installs only the zip's portable plug-in folder.
  These recipes carry no `hosts: [stock]`: they install to the card's `VST2 Plugins/` and
  run under whichever host reads it, so the Catalogue files them under `installs to the
  card` (a stock-app host tag kept them out of that filter).
- **Three more plug-ins verified.** `triphase-chorus` is a stock VST2 insert under `VST2 Plugins/`
  for firmware 1.4.0.8, picking the `-mpc-sdk` zip rather than the macOS or Windows builds.
  `verbal-sample` installs its Verbal Instrument and Verbal Sample folders into `Melodee/Plugins/`,
  and `melodee-modules` its `Melodee Modules` folder, each claiming only its payload; their
  projects state no stock firmware, so as Melodee hosts they claim both lines, 1.3.0.12 and 1.4.0.8.
  Both VST2 recipes carry no `hosts: [stock]` so the Catalogue files them under `installs to
  the card`; `melodee-modules` carries a hazard that it is an instrument plug-in whose
  `Modules/` folder ships empty.
- **Henry Skillz Free Effects verified as a VST2 Plugins bundle, not an installer.** The
  `hs-effects-sampqol-v1.0.0` release carries one zip with sixteen effect folders under its
  `VST2 Plugins` directory, copied straight to the card; the repo's newer releases are
  single-effect zips, so the recipe pins the bundle tag. Claimed for `1.4.0.8` with
  `hosts: sampqol-os` (SampQOL OS 0.5.2 or newer; 1.3 cannot load plugins). Also corrects
  the draft's `plugin-installer` shape in `registry/layouts.json` to `card-folder`.
- **Catalogue multi-select.** Installable rows carry a tick box and the toolbar's
  `Install N selected` button runs them as one batch; the ticks stay ticked (and locked)
  while the job runs and clear only as each package finishes, with a progress line under
  the safety strip and the same count on the button. Selection survives filtering and
  drops rows that stop being installable. An empty card's provisioning ticks now show
  the same button instead of being hidden by the Card view's footer rule.
- **A success line stays on the row.** Catalogue rows now show the `✓ ...` receipt too,
  not only Card rows, and it lingers for a minute before clearing instead of vanishing
  with the `installing N/M…` progress line.
- **A blocked Catalogue row says why instead of offering Install.** GRIDZILLA showed
  `Install` on a card whose boot slot MP Selector holds. The catalogue payload carries
  `clash` and `clash_reason`, and a blocked row is dimmed with a `⚠ ... remove MP
  Selector first` line and a `blocked` badge in place of the button. The clash line for
  a refused Reinstall also names the package to remove now.
- **README badges.** The README carries a row of badges under the version line: the
  `tests.yml` workflow status on `main`, the latest release, the MIT license, and
  Python `>=3.10`. The hand-maintained `N tests` count in the Tests section is gone;
  the workflow badge carries pass/fail without a number to bump on every test change.

### Changed

- **Catalogue sorts now order the whole list, and where a thing runs is its own sort.**
  `most starred`, `newest release`, `needs attention` and `name` apply globally again;
  the host groups were forcing card rows above a starred row in another group.
  `by where it runs` in the sort list keeps the old grouping (card, computer,
  browser, docs) with stars inside each, and the host headings stay clickable there.
- **The `runs in the stock app` filter is gone.** After the VST2 recipes stopped
  carrying `hosts: [stock]` (so Catalogue files them under `installs to the card`),
  the filter matched no verified recipe; its only hits were stock-host drafts, and
  stock-app mods like ArpeggiGator never carried the host tag. Compatibility with
  stock is now stated in each recipe's usage, notes and tested entries.
- **Sorting the Card view by type keeps removed items in their own block.** `by type`
  skipped the `On this card` / `Taken off this card` buckets, so GRIDZILLA and SampleBoot
  sat among the installed OS and menu rows. The buckets are always drawn now, with the
  type headings nested inside them.
- **The header keeps each zone's alignment when it wraps, and stops wrapping card
  names.** Below 1180px each zone gets its own row: brand left, Card/Catalogue and the
  search box centred, firmware and boot menu against the right edge (#68). Above it the
  left zone takes whatever room the switch, search box and firmware facts leave
  (`minmax(0,1fr) auto auto`), instead of splitting the width in half with the right
  zone, so a long card or volume name stays on one line.
- **Firmware pills and row warnings name the line (`1.4.x`), not the point build.** The selector,
  the "targets" note and the `needs` pill already spoke in lines, but "not for 1.4.0.8" and
  "this card is 1.4.0.8" still printed the recorded build. Those labels now use the line, matching
  the selector; the card's own recorded build stays on the Akai stock line and in hardware reports,
  where the point build is the fact being reported.
- **A card row says when a watched page was last read.** A watched shop page is a
  cached reading: the row printed `page last changed 0.15.2` (the same value the
  version column already shows) and said nothing about how stale the reading was.
  `watch_read_at` now rides in the Card row, the Catalogue payload and `/api/state`,
  and the page prints `page read …` inline on the row (no hover to find); `check`
  adds `· page read …` the same way it does for a release. Manual recipes carry a
  `manual` tag beside `verified` instead of an `installed;` sentence in the reason
  line; a changed page reads `watched page changed - grab the new build` (#30).
- **The Card view stops explaining itself above the list.** The paragraph under the
  tabs (what the Card view is, where installable packages live, where stars come from)
  was the same one the Catalogue dropped in 0.4.4; every label it glossed says what it
  means where it is. The legend element, its CSS and `setLegend` are gone.

### Fixed

- **The Card tab's kind strip counts what the card shows.** The strip was built from every
  card-capable recipe rather than the card's own rows, so a card with 13 items read `All 47`
  and offered a `Plug-in 34` tab that led to an empty list. The Card view now counts `on_card`
  rows, matching the list below it.
- **Recipe hazards show on the page.** `hazards:` rode in `/api/state` but no row printed it,
  so games that stop for want of game data or ROMs looked broken with no note. Card and
  Catalogue rows now print each hazard as a warn-coloured `⚠` line, and the Catalogue payload
  carries `hazards` and `usage` too.
- **The per-firmware build label sits on its own line.** The variant note under the version
  wrapped beside the version on a short one and below a long one (`0.12.0` beside `1.4 build`,
  `2.1A → 2.2J` with the label beneath); `.ver .meta` is now full-width and right-aligned, so
  the label is always below the version.
- **A refused Reinstall names the package to remove.** A tombstone whose boot slot is
  held said `mpselector and gridzilla both claim the boot slot` and stopped there; the
  way out is now on the line (`- remove MP Selector first`).
- **A removal record with nothing left in the trash can be forgotten.** The page offered
  Reinstall or nothing, so a refused tombstone (SampleBoot behind MP Selector) sat in
  "Taken off this card" forever. Removed rows now carry a Forget button that drops the
  tombstone, and `mpcpm forget <id>` does the same; a tombstone whose copy is still in the
  trash is refused there ("Restore or Delete it first").
- **A removed row with nothing left in the trash stops offering a restore.** Emptying the
  trash drops the copy and clears the tombstone's trash pointer, but the row still read
  "install again to restore" (#70). It now says the copy in the trash is gone; Reinstall
  stays where the recipe allows it.
- **The guide's route list names every endpoint.** Five routes the page calls were missing
  from the list in `docs/guide.md`: `/api/trash-delete`, `/api/stage`, `/api/uncarry`,
  `/api/reveal` and `/api/open`.
- **The verified/draft badge has a gap after the name.** On a Catalogue row the status
  chip followed the title with no margin, so it read as `EMBERverified`. `.name .badge`
  now has the same 5px gap the other chips (`.tag`) carry.

## [0.4.4] - 2026-12-15

Per-firmware variants, a token mpcpm remembers, and a card that reports the firmware
it is really running.

### Changed

- **The README is a front page again.** 487 lines became 176: what the tool is, install,
  a token, the three commands to start, what the page does, a command table, and how it
  decides. The behaviour that was buried in it (verbs in full, recognition of hand-built
  cards, firmware detection, moving a card between firmwares, the launcher comparison, the
  rate-limit story) moved to `docs/guide.md`, linked where it is needed.

### Added

- **MPC 600 S hosts under SampleBoot as a flat menu folder.** Its archive is a bare
  `autorun/`, and SampleBoot reads `<folder>/autorun.json` at the menu folder's root.
  A `hosted:` block can now set `flatten: true`, which places a tree step's contents
  directly in `base`; MPC 600 S uses it with `sampleboot.txt` and `sampleboot.inplace`,
  so under SampleBoot it claims `autorun/mods/MPC 600 S` instead of the boot slot.
- **`mpcpm auth` keeps a GitHub token.** Anonymous GitHub allows 60 requests an hour, and
  one page load of prefetched releases can spend that: installing a pinned build failed with
  "rate limit hit" unless `GITHUB_TOKEN` happened to be exported in that shell. The token is
  written to `~/.config/mpcpm/token` (mode 0600, `MPCPM_TOKEN_FILE` overrides) and read by
  every command, after the environment variables so an explicit export still wins. `mpcpm
  auth` with no argument reports which source is in use, never the token.
### Fixed

- **SampleBoot's firmware lookup table is no longer read as the card's firmware.**
  `autorun/sampleboot/firmware.txt` lists every stock build SampleBoot knows, both
  `1.3.0.12` and `1.4.0.8` since 1.0.4, so reading its last field reported every
  SampleBoot card as `1.4.0.8` (and earlier releases as `1.3.0.12`) whatever the
  MPC was running. Detection now reads what SampleBoot actually found:
  `detected-firmware.txt` on 1.0.7 and newer, or the `stock binary sha256 ...,
  firmware ...` line in `last-boot.log` on older builds, with `boot-history.log`
  as a fallback.
- **A card mounted read-only is a sentence, not a traceback.** macOS mounts a card
  read-only after an unclean eject, and the first write raised `OSError: [Errno 30]
  Read-only file system` from inside the backup step. The install probes the card first
  (`cannot be written to - please check the write protection on the card`, with the unclean-eject
  hint after it), and a volume that goes away or fills mid-copy is caught the same way instead
  of surfacing a stack trace.
- **An installed version of `unknown` no longer reads `unknown -> 1.0.7`.** An adopted
  package whose version was never read has nothing to compare, so the catalogue names the
  release on offer and marks it an update, without inventing a left-hand side.

### Changed

- **The Catalogue stops explaining itself above the list.** The paragraph under the tabs
  glossed every label the page now carries in place (where a thing runs, what `stock app`
  means, how `newest release` is decided), and it was read once and skipped after. The
  legend is hidden when it has nothing to say, and the search line stays because it changes
  what the list means.

### Added

- **The page can point at another card.** A `change` button next to the card's path opens a
  panel: the card being shown, the cards that look mounted, and the cards used before, each
  with the firmware recorded on it. **Browse** asks the Finder for a folder, the path field
  behind `or type a path` covers anything the scan does not find, and picking one switches
  the page to it without restarting the server, which used to be the only way to manage a
  second card. Remembered cards live in `~/.config/mpcpm/cards.json` and are named by an id
  in the card's own state file, so a volume that remounts as `/Volumes/MPC4GB-1` is the same
  card at a new path rather than a second entry. Only cards that are on disk are listed: an
  unplugged card stays in the list of memories but is not offered as a choice, a folder that
  has been formatted drops out on sight, and any remembered row can be removed with its `×`
  without touching the card. No record changes when switching; the next request scans the
  new card, and it refuses while an install is running.

### Changed

- **The catalogue is grouped by where a thing runs**, because that is the first question a
  row answers: it runs in the stock app, it installs to the card, or it runs on the
  computer. The chosen sort applies inside each group, and a type heading now appears only
  under `by type` instead of repeating itself every few rows. The three host filters were
  already there; an empty list now names the filter that emptied it (`nothing here matches
  runs in stock app`) rather than reading as a fault.
- **The header's controls stop moving and say what they mean.** The firmware select, the
  sort select and the report picker each have one width, so the row no longer shifts when
  a value changes, and their values sit against the right edge. The launcher is called
  `boot menu` there, matching the rest of the page, and it shows the recipe's name
  (`SampleBoot`) instead of the id.
- **A cached release says when it was read.** The release cache outlives the request
  that filled it, so a row used to show a version it had not confirmed for hours and
  read as current. Every release lookup now records the time it was read, the rows
  carry it, and the page says `release read 3 h ago` on hover and prints the age in
  the row once the reading is a day old. `check` says the same in the row's note.
- **A package can ship a build per firmware line.** `variants:` names the build that
  belongs to each stock line, with an optional `release:` pin for packages that
  publish a whole release per line. MINIMOD uses it to pick `-1.3-standard` or
  `-1.4-standard` out of one release by the card's line; MPC 600 S uses it to pin
  `v1.6D` for 1.3 cards and the newest release for 1.4 ones. A 1.3 card is now
  compared against its own build instead of being told the newest release is a 1.4
  build it cannot run, and a line with no build is refused with the lines that do
  exist named in the reason. Recipes without the block behave exactly as before.
  The `tested:` entry for MPC 600 S 1.6D on 1.3.0.12 comes from the card, not from
  the release order.

### Fixed

- **The wheel ships its recipes.** Every release up to 0.4.3 installed with no
  recipes at all: `pyproject.toml` pointed package data at `../registry/*.yaml`,
  which setuptools drops for pointing outside the package, so a fresh machine got
  zero packages and `mpcpm import` only ever added drafts. The verified recipes and
  the compat tables now ship as data files under `share/mpcpm/`, and the first run
  of an installed copy seeds them into `~/.config/mpcpm/registry`, which stays the
  writable registry `import` uses. A checkout is unchanged: it reads `registry/` in
  the tree. CI now builds the wheel, checks the recipes are inside it, installs it
  into a venv with an empty `HOME` and asserts `mpcpm recipes` answers with the
  verified set.

## [0.4.3] - 2026-12-08

Load time was the theme, and the answer turned out not to be a faster walk but not
doing one: the card's own reading is now kept on the card and painted from there, with
a fresh scan behind the page and an action updating only the entries it touched. The
same queue cleared two smaller truths: a carried app is something mpcpm knows about, so
`hide installed` drops it, and the firmware line now links to the page that actually
offers the download. The page also prints what a state request cost, which is how the
next round of tuning stops being guesswork.

### Added

- **mpcpm says when a newer mpcpm exists.** `check` ends with a line naming the newer
  release, and the page's header says `0.5.0 is out` next to the version it is
  running, linking to the releases page. The page reads that from the release cache,
  so it never waits on the network for it.
- **The stock firmware line links to Akai.** `newer available` is now a link with an
  arrow, opening Akai's firmware downloads for the MPC Sample. The version beside it is
  read from mpcfirmware.com, which is machine-readable; Akai's page is rendered in
  JavaScript, so it cannot be read here but it is the page that offers the download. The
  URL is sent with the version, so the link and the claim cannot drift.
- **The page paints the card it last read and rescans behind itself.** A scan walks
  the card: 609 filesystem calls on a 121-package card here, and each of those is a
  wake-up behind USB or a volume that has gone to sleep. The reading is kept at
  `.mpcpm/scan.json` on the card, beside its state file, so a start draws the last
  known card from one file read and takes a new one in the background. It travels
  with the card, an install or a remove drops what it invalidated and reconciles the
  rest in a thread, and **Rescan card** still walks the card on demand. When the
  reading is over two minutes old the footer says so, with its age.

### Changed

- **The page logs what a state request cost.** `state loaded in 210 ms (server 96 ms,
  card read just now)`, on the first paint, on **Rescan** and on anything slower than
  half a second. `PREFETCH_BUDGET` and the scan timings can be tuned from those
  numbers instead of by feel.
- **The catalogue credits Sample Mods.** `mpcpm import` clones their catalogue, which
  is CC BY 4.0: every imported draft carries `catalog: ... CC BY 4.0` in its file, and
  the README, the licence section, `docs/recipes.md` and the page's import hint say
  where the data comes from.
- **Importing skips this tool itself.** samplemods.com lists mpcpm now, and an import
  would otherwise write a draft recipe for it whose asset pattern matches nothing the
  repo publishes.
## [0.4.2] - 2026-12-08

A card records the point build it is on (`1.4.0.8`), but the thing that decides what
runs is the stock line (`1.4.x`): MP Selector's API moves between lines, and Akai
ships patches inside one. The selector, the rows and the gate all speak in lines now,
and a card inside the line a recipe names is allowed whichever side of the author's
build it sits on. Carrier apps came along for the ride: a carried computer installer
is card content, so it is listed on the Card tab, opened, updated and removed like
one.

### Added

- **`mpcpm --version`**, and the page's header says which build is serving it
  (`mpcpm v0.4.2`, linked to the repo). A checkout and a wheel look identical
  otherwise, and a bug report needs the version.
- **A carried computer app is a row on the Card tab.** Its installer lives in
  `_mpcpm/tools` on the card, so it travels with it: the block shows the app's own
  description, its version, **Show folder** to open where it is, and **Remove** to
  take the whole folder into the trash, with Restore putting it back.
- **A carried app says when the project has published since**: the row reads
  `carried 0.12.0 → 0.13.1` and offers to carry the newer build in place.

### Changed

- **The firmware selector lists stock lines, not point builds.** `1.4.x` and `1.3.x`
  are the choices; the build a card is on is stated beside them and recorded when a
  line is picked. Two point builds were two entries for one decision, and a third
  build of a line would have been a third entry that changed nothing.
- **The gate judges a card's line, not its point build.** A card inside the family a
  recipe was written for is allowed whichever side of the named build it sits on;
  only another line is refused. Akai ships patches inside a line without moving MP
  Selector's API, and `1.3.0.12` is the only 1.3 build anyone is on, so a refusal
  there would be a claim nobody has evidence for. The cost is stated where the rule
  lives (`docs/recipes.md`, "Why the gate reads a line, not a build"): a genuine
  incompatibility inside a line is not caught by the gate, and narrowing a recipe is
  the only thing that refuses a family member today. A recipe still states the exact
  build its author tested, and a firmware entry's `min:` still applies.
- **Rows name firmware by line** (`targets 1.3.x`, `needs 1.4.x`), so a row and the
  selector no longer describe the same requirement two ways.
- **The Card view says what a thing is**, not only what state it is in: each row
  carries the recipe's one-line summary above its state line.
- **The stock-firmware and sort selects right-align their values**, the sort list's
  longest label is `by type` rather than a sentence, and "all firmware" is `all fw`.
  A select is as wide as its widest option, which is most of why those controls looked
  oversized.
- **`installable` is gone.** With a per-row action on everything and carried apps on
  the Card tab, the tick asked a question the list already answered, and combined with
  "runs on a computer" it emptied the list.

### Fixed

- **Opening a carried installer from the Catalogue unpacks it in place**, and the
  Card tab's action now opens the folder instead, which is what "where is the thing I
  carried" means. The Catalogue's button says Run installer.
- **A carry reports on its own row**: `carrying…` while it downloads, and the failure
  stays there rather than only in the transcript. A tool listed with a link and no
  release shows `no download` instead of a button that could only fail.
- **A computer app is no longer judged by the card's firmware.** A desktop tool was
  filtered out, or dimmed, by a stock version that says nothing about whether it runs
  on this computer.
- **The installed wheel declares its UI.** `mpcpm/ui` was reaching the archive through
  a `package-data` glob rather than being named, which setuptools warns about on every
  install.

## [0.4.1] - 2026-12-08

The trash could be filled from the page but not emptied. An old copy left by an update
had no action at all, and a removal had only Restore, so clearing anything meant the
terminal. Each row now deletes itself and says what it is about to lose. Behind that,
two things that made a failed delete look like a page bug: a handler's exception became
a 500 with the reason discarded, and a folder that refused to go was cleared from the
record anyway, leaving files on the card that no view listed.

### Added

- **Delete on a trash row**, on both kinds. It names the size first and acts on that row
  alone. The route takes one folder, never a list, so `empty-trash --all` stays the only
  bulk irreversible step and `/api/empty-trash` still does not exist.
- **`mpcpm empty-trash <folder>`** deletes one row from the terminal, by the path
  `mpcpm trash` prints. A package can sit in the trash twice, as a removal and as the
  copy an update retired, so an id that names both is answered with both rather than
  guessed at.

### Fixed

- **A folder the card will not give up keeps its row.** `rmtree(ignore_errors=True)`
  reports nothing, and an exFAT card on a Mac can refuse one file while every other one
  goes. The delete now counts what survived, keeps the record and the row, and says how
  many files are still there; `empty-trash` reports the same instead of calling it
  purged.
- **A handler that throws prints its traceback.** It used to become a 500 body with the
  reason discarded; the terminal is the only place a traceback can land.
- **A deleted old copy stops being listed on the install record**, which carried its own
  copy of the retired entry and kept pointing at a folder nobody could see.
- **A click that never reaches the server says so.** `TypeError: Failed to fetch` was
  logged bare; it now reads as a dead server, says nothing was deleted, and the row's
  button reads `Deleting…` while the request is in flight.

### Changed

- `install.trashed()` gives a removal row `kind: removed`, the same field the retired
  folders already carried, instead of leaving it to every reader to invent.
- Trash sizes on the page read in kB and B: a launcher's entry file is 2 kB, and
  `0.0 MB` on a delete confirmation reads as nothing at all.
- The README says what the four row verbs do, Remove, Park, Forget and Delete, and which
  one of them is the destructive one.

## [0.4.0] - 2026-12-07

A card built by hand was invisible: `mpcpm` read its own records and nothing else, so
a SampleBoot card with eight systems on it reported as empty and every one of them
was offered for install on top of itself. This release reads the card, gives the page
and the terminal one place each to work in, and takes the network off the paint path.

### Added

- **Recognition.** `card status` and `check` read what the launcher wrote: the marker,
  `autorun/sampleboot/firmware.txt` (the firmware the device reported, as a shasum
  line) and each entry's `sampleboot.txt`, whose first line is `<name> <version>`.
  Where that line has no version the folder name usually does; where neither does, the
  version is unknown rather than guessed. Names match a recipe's new `names:` field,
  so `SampQOL OS` is recognised from a menu that calls it `SampQOL 0.3.0`, and a
  folder matching no recipe is reported unrecognised instead of guessed.
- **`mpcpm adopt <ids>`** records what a launcher already put there, and **`forget`**
  drops that record without touching a file. Both are on the page. A launcher can be
  adopted too: its own folder and the entry beside it, never the menu directory, which
  is other packages' folders.
- **Per-row actions in the Catalogue**: Install, Update, Adopt, or a state badge,
  depending on what the row can actually do. Two filters come with them: `installable`
  and `hide installed`.
- **A `found` state**, which is not actionable: install cannot write over a package
  that is already on the card.
- **`docs/recipes.md`**, where the recipe format, the archive shapes and the evidence
  rules now live, so the README can be short.

### Changed

- **The Card tab is the card; the Catalogue is where installing happens.** It listed
  what is on the card and what could be put on it, which on a 1.3.0.12 card put seven
  1.4-only builds next to systems that were running. The card tab now carries no
  Install control and no catalogue controls at all.
- **A page load never waits on the network.** Releases, watched pages and Akai's
  firmware list come from disk; the lookups go out together on the first request with
  a 2.5 s budget, and a row with nothing cached says `not read yet` while the page
  retries by itself. `check` still waits, because a terminal can afford the truth.
- **The firmware selector works on a card that was never initialised**, which was the
  one control that made a card managed and refused on exactly those cards.
- `Row.hint` carries a command for the terminal; `/api/state` does not send it, so a
  row no longer tells you to run what its button does.
- A row's status pill stays on one line (`needs 1.4.0.8`, not `update needs 1.4.0.8`)
  and the column is sized for the longest of them.
- **Park** and **Forget** are different objects, and a row that offers both says so
  beneath it: Park hides it from SampleBoot's menu, Forget stops tracking it.
- Sorting: `recently pushed` is gone. Of 42 card rows with both dates, 26 have release
  and push on the same day and `newest release` already falls back to the push.
- The page uses the window: a 900 px column became 1560 px with side padding.
- Safety wording is one sentence in all four places: back up your card before any
  operation in this app.

### Fixed

- A package on the card was labelled `not compatible` with its own presence, because
  the gate judges the newest release. A found row now states the claim instead, and an
  installed one reads `update needs 1.4.0.8`.
- A tombstone offered Reinstall for a reinstall that would be refused: the obstacle is
  a path claim (boot slot, card root), so the row names it and the button is not drawn.
- Remove was offered for packages mpcpm has no record of, and Adopt for drafts and
  launchers that cannot be adopted.
- Updating an adopted package wrote the new folder beside the hand-named old one
  (`SampQOL OS` next to `SampQOL-0.3.0`), so the menu showed the package twice. The old
  folder is retired into the card's trash, where `trash` lists it and `restore` puts it
  back, and the record carries what was retired.
- `newer` was computed only for recorded packages, and computing it asked GitHub once
  per catalogue row. It compares against a recognised version and reads the cache.
- `Card.state()` was parsed on every access, about a thousand times per page load, and
  two writers inside one mtime tick could serve a stale read.
- A removal record plus a folder still on disk flipped back to `found`; the record
  keeps the row and names the leftover.
- A package on the card whose newest release is refused by the firmware said "built
  for 1.4.0.8; 1.6D is on the card anyway", which reads as "your 1.6D does not work
  here". It says `1.6D → 2.1A` and "2.1A needs 1.4.0.8; your 1.6D stays", so an
  update that exists is not hidden by one this card cannot take.
- The trash says which kind of thing is in it: what Remove took off, with Restore, and
  the folder an update retired, labelled `old copy` with no Restore, since putting it
  back beside the new one is the duplicate the update just removed. A retired folder
  no longer hides the package from the card list, which it did: Melodee vanished from
  the list and appeared only in the trash after an update.
- An install job's result appears on the row it changed (`✓ 0.13.1 - 58 files`),
  at the bottom of the row with the progress line it replaces, not only in the
  transcript under the list, where a row that goes back to looking idle reads as
  "nothing happened".
- Two actions on a row sit side by side always. Which rows wrapped came down to how
  wide their two labels happened to be, so half of them stacked and half did not.
- An adopted record claimed what its recipe *would* install rather than where the
  package is, so MPC 600 S claimed the card root and the boot slot while sitting in
  `autorun/mods/`, and the page reported it fighting SampleBoot over a slot neither
  was in. Claims are read from where the package actually is.
- A clash was printed on every actionable row, because the check audits the whole
  card and the row took the first line it saw. A row now says only about a clash it
  is part of, and keeps its own state in the sentence.

## [0.3.0] - 2026-12-07

MP Selector became the launcher to install on a 1.4.0.8 card, and nine packages that
had never been tried on that stock firmware were tried on a real unit: seven run, two
stop short for want of game data. The batch also turned up three ways a card's own
records could contradict what is on it, all fixed here.

### Added

- **MP Selector hosting, with the files it reads.** A hosted folder needs `name` and
  `akai` before Cover Flow will open it, and a release copied in by hand carries
  neither. ArpeggiGator 0.1.2.1 and MINIMOD 0.12.0 were then opened from Cover Flow
  under MP Selector 1.3.1 on a 1.4.0.8 unit and both work, which is recorded as a
  `tested:` entry on each recipe, credited to `vesahc`.
- **Five recipes for the MP Selector copy-in class**: MPC 600 S 2.1A, MPC Furnace
  1.0.0, MPC Cave Story 1.0.0, MPC TIC-80 1.0.0 and MPC Gen1Recomp 1.0.1. None of them
  states a firmware in its own README, so what admits 1.4.0.8 is the card rather than
  the docs, and the recipe says so.
- **MPCTRACKER claims 1.4.0.8 as well as 1.3.0.12.** Upstream builds for 1.3 and
  SampleBoot never checked 1.4, but 0.1.1 opened from Cover Flow on a 1.4 card, loaded
  its demo song and played.
- **`docs/known-issues.md`** for what was seen and is not fixed: Cave Story needs its
  game data, Gen1Recomp needs the three ROMs, MINIMOD carries an unexplained freeze at
  Off, and MP Selector opened a folder that had no `name` or `akai` at all.
- **A backup warning and a disclaimer.** The README opens with a warning to back up
  the card before the first install, `card init` prints the same reminder, and a
  "Safety and disclaimer" section states plainly that `verified` is about install
  steps and not about whether a package is safe, that a boot script runs at power-on,
  and that installing a third-party package is at your own risk. The Card view carries
  a short warning strip as well, and **Submit** moved from the action bar to the
  firmware line it is evidence about.
- **Hardware evidence on the card view.** A `tested:` report for the firmware the
  card is on now shows under the row, with who reported it and a link to where
  they said so - kept quieter than the row and separate from `verified`, which is
  about our install steps.
- **README:** a screenshot of the Card view on a real card, and a "Why this
  exists" that says what the tool is actually for - tracking what is on your card
  and when it moves, with installing as the consequence.
- **Removal is recipe data too, and a record can go stale.** A recipe carries an
  `uninstall:` block: `paths:` for what belongs to it on the card beyond the
  recorded files, `device:` for the half that lives on the MPC. `remove` now takes
  both, keeps a file another installed package also lists (the launcher that
  replaced GRIDZILLA's root `autorun.sh` keeps it) and prints what it kept and what
  to do on the MPC. `mpcpm purge <id>` does the same walk from the recipe alone, for
  a card that never had a record, and `restore` returns those files without
  claiming the package is installed.

### Changed

- **Submit is a picker now.** Beside it, a select decides what opens on GitHub:
  hardware evidence (the panel with the installed package and the copyable report),
  a package request, or an issue. It also moved from the action bar to the firmware
  line, since the evidence is about that firmware.
- **README reorganised.** Install and a quick start come first, then what the page
  shows and the full command reference; the reasoning moved down to "Why this
  exists" and "How it decides what you can install", so the top answers "how do I
  use this" instead of explaining the design.
- **No em dashes anywhere in the repo.** README, CHANGELOG, recipes, CLI output and
  page strings use commas, colons or plain hyphens instead.
- **Melodee 0.13.1 and SampQOL OS 0.5.1 recorded as seen booting from SampleBoot
  on a 1.4.0.8 card** (`vesahc`), alongside the existing third-party reports.
- **A recipe says how to see the package working, and what to watch for.** `usage:`
  is one or two imperative lines (`16 Levels, hold SHIFT`), printed as `to see it:`
  at the end of an install. `hazards:` is a list of things with consequences,
  printed as `careful:` lines. Both ride in `/api/state`. Twice in one session an
  installed mod was reported as broken when the screen being looked at was simply
  not the one it draws on, which is a gap in the tool rather than in the report.
- **A firmware override that records itself.** `sync --only <id>` used to install a
  build the gate had refused, because naming an id skipped the check. It now refuses
  with the gate's own reason until you add `--force-firmware`; with it, that reason is
  stored on the install entry (`forced:`), rides in `/api/state`, and stays attached
  to the package. The page refuses the same call and points at the CLI, so an
  experiment is never silent and the recipe's claim never changes.
- **MP Selector is the launcher the README recommends on a 1.4.0.8 card.** It is the
  only one with 1.4 support on record for the mods that patch the stock app rather than
  replace it. SampleBoot keeps the 1.3 card and the on-card boot log, and the section
  says plainly that a stock-app mod draws nothing until you are on the screen it
  patches, because that cost two rounds of "it did not work" here.
- **The star count moved next to the name**, right of the project link and before the
  `verified` chip. It is a fact about the project, not about this card's install, and
  it was sitting at the far end of a line of tags.

### Fixed

- **A card could hold two records that contradict it.** Installing a package wrote its
  entry and left the removal tombstone from when it was taken off, so the page listed
  one package as installed and "in trash" at once; the CLI's `sync` also did not clear
  a parked flag, so a live package showed as parked. Installing now clears both.
- **The state request stopped measuring the trash.** Every `/api/state` walked each
  trash folder to size it, which on one card meant 31,828 ms before the page could
  draw. Sizes are recorded when files move, and older tombstones are measured once and
  written back: the same card now reports 113 ms.
- **`sync --only <id>` can no longer install a build the firmware gate refused.** That
  bypass is what the `--force-firmware` flag above replaces, deliberately and on the
  record.

## [0.2.0] - 2026-12-06

The card view became a set of subcategories, and moving a card between stock
firmwares became a two-step you can look at before doing.

### Added

- **`mpcpm park` / `mpcpm unpark`** - hide a system the card's firmware cannot
  run without deleting it. Renames `autorun/mods/<name>` to `_<name>` (which
  SampleBoot skips), records the original name in `.mpcpm`, and restores it
  exactly. Refuses on a launcher, a root-installed system, a card with no boot
  menu, or a menu that has no hidden-folder convention instead of inventing one.
  `--for <firmware>` is a target, so both directions work.
- **Read-only firmware preview** - `mpcpm check --firmware X` and
  `mpcpm plan --firmware X` answer the gate for a firmware the card is not on,
  and write nothing. A downgrade is a look before a flash.
- **Checksum provenance** - the install record now says where the hash came
  from: `upstream` (the release publishes one), `none` (it does not, and the
  bytes were accepted without one), or `unrecorded` for anything older. `check`
  prints `· no published checksum`, the row carries a `no sha256` tag, and
  `plan` says `sha256 unpinned` before installing.
- **`mpcpm report <id>`** - a paste-ready evidence block (release, asset,
  published checksum, firmware gate, claims) plus the blanks only someone
  holding the machine can fill. The page has the same thing behind **Submit**,
  which opens the issue form rather than writing to the repo.
- **`tested:` in a recipe** - third-party evidence with who said it, on what
  firmware, and a source link, kept deliberately apart from `status: verified`.
- **`mpcpm classify`** - names a release archive's shape (`autorun-fragment`,
  `autorun-root`, `app-dir`, `mpselector-firmware`) from its central directory
  over range requests, so nothing is downloaded. `--apply` writes `layout:` and
  a `proposed:` block, never a status.
- **`registry/layouts.json`** - a tracked inventory of that classification,
  backfilled by an hourly workflow that opens a PR. It never touches
  `status: verified` and never writes to a card.
- **Catalogue import from the page** - a background job with live counts, which
  by construction never overwrites install steps, a layout, a proposal or a
  verified status.
- **Security gates** - `pip-audit` on push, PR and weekly, CodeQL static
  analysis, and every Action pinned by commit SHA.

### Changed

- The **Card tab is four subcategories**: *On this card*, *Not on this card -
  available to install*, *Parked*, and *Trash*. Installed and merely-installable
  packages used to sit in one flat list, which read as "everything here is on my
  card".
- **A wrong-firmware build is a warning, not a failure.** Only a boot menu that
  cannot start is critical (dimmed row plus banner). Everything else gets a
  warning line on its own row, a `not compatible` pill, and its own **Park**
  button. A page-level `Park N` is for a batch of two or more.
- **Parked builds keep tracking their release.** One that publishes a version
  for the card's firmware becomes **Update & unpark**; one that does not says so
  and waits. Unpark is offered only when the card's firmware can run the build.
- **Updating a parked build unparks the folder first**, then installs, and
  re-parks it if the install fails - otherwise the card would keep the hidden
  copy and gain a live one beside it.
- **Trash rows carry Restore** in the page. Emptying the trash stays on the
  command line; it is the only irreversible step.
- The stock line names the published series once - `Akai's newest build 1.4.0 ·
  your card 1.4.0.8 · current` - with the caveat in a title, instead of
  explaining itself twice per load.

### Fixed

- **The card view could draw nothing at all.** Two identifiers were used but
  never declared: one blanked the first paint inside the state fetch, the other
  threw in the row loop, so the page had to be nudged to *Catalogue* before any
  row appeared. The script is now linted for undeclared names and rendered under
  a headless DOM as part of checking a change.
- **Reinstall did nothing.** `State` is a `str`-mixin enum, and `row.state is
  not resolve.REMOVED` is always true for a member versus a module-level string.
- **Banners never hid.** `.banner { display:flex }` beat the user-agent `[hidden]`
  rule, so `el.hidden = true` was a no-op; `[hidden] { display:none !important }`
  fixed every one of them at once.
- **Clearing a banner froze the page.** `banner.textContent = ""` deleted the
  title, the paragraph and the buttons, and the next render threw on a null.
- **Catalogue rows followed the firmware selector**, and the tab counts now come
  from the same filtered list, so the selector no longer looks inert.
- **A `github.com` substring is not a host.** A catalogue entry's `repo` is
  derived by parsing the URL and requiring `github.com` as the *host*, so
  `https://evil.example/github.com/o/r` cannot be attributed to `o/r` and drag
  its release, star and checksum lookups along with it.
- **MPCTRACKER's 1.4.0.8 claim is withdrawn** - upstream is a 1.3.0.12 build by
  its own README, and a menu's compatibility table is evidence, not verification.
- The lockfile's and the card state's `generator` now carry the real version
  instead of a hardcoded `0.1.0`.

### Notes

- Card state, backups and trash live in `<card>/.mpcpm/`. Nothing is ever
  deleted by an ordinary action.
- Firmware is declared, not detected: the card carries no version stamp.

## [0.1.0] - 2026-12-06

First release. `check`, `plan`, `sync`, `lock`, `recipes`, `compat`, `stock`,
`card`, and `serve`; six hand-verified recipes with the rest generated from the
community catalogue; one boot slot per card; trashed removal with `restore`.

[0.2.0]: https://github.com/vesahc/mpcpm/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/vesahc/mpcpm/releases/tag/v0.1.0
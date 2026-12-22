# Recipes, shapes and evidence

How a recipe is written, what `mpcpm classify` can name, and what a report is worth.
The README covers using the tool; this is the reference for its data.

The catalogue knows the repo, the firmware matrix, what each item runs inside, and
whether it is free, for every MPC Sample project it lists. That data comes from
[Sample Mods](https://samplemods.com/) and is licensed
[CC BY 4.0](https://samplemods.com/license); every imported draft records it in its
`catalog:` field. It does not know what an
archive looks like inside, which is why imported entries land as drafts and why
`mpcpm recipes --drafts` is the work queue.

**What `verified` means, and what it does not.** A verified recipe has install steps
a maintainer checked against the real release: archive layout, checksum, firmware
gate. It does **not** mean anyone watched it boot. That gap is the one other people
can close:

```sh
mpcpm report melodee
```

prints a paste-ready block (release, asset, published checksum, firmware gate, path
claims) and the blanks only someone holding the machine can fill. Paste it into the
[verification form](.github/ISSUE_TEMPLATE/verification.yml) with what the device
did. A report is evidence, not a merge: a maintainer still writes the recipe and
credits the report. The page's **Submit** runs the same function, so the two cannot
produce different text, and it offers every package on the card, drafts included,
because a draft is what most needs a report.

Evidence from someone else's hardware lives in the recipe's `tested:` list with who
reported it and a link, and shows only on the firmware it is about.

**Layouts, not verification.** `mpcpm classify` reads a draft's archive listing over
range requests and names its shape: `autorun-fragment`, `autorun-root`, `app-dir`,
`mpselector-firmware`, `stock-plugin`, `melodee-plugin`, `plugin-installer` or
`card-folder`. `--json registry/layouts.json` writes a tracked inventory instead of
touching the recipe, which is what [the scheduled
workflow](.github/workflows/classify.yml) opens a PR with. A layout means "the files
go here", never "this build runs": `verified` still needs an install on hardware.

The shapes keep the awkward class honest. `stock-plugin` claims each `.clap` on its
own, so two plug-ins share `Plugins/` instead of fighting over the folder.
`melodee-plugin` copies the vendor folder for the app it belongs to.
`plugin-installer` ships its own `install.sh` and expects root: it gets a shape and
**no steps**, because copying its files leaves a plug-in the app never registered.
`card-folder` is data with nothing that runs.

**The release inventory (`registry/releases.json`) is generated, not written by hand.**
`mpcpm inventory` asks GitHub (with the CI token, in the scheduled workflow) about
every verified recipe's repo and records release-cache entries keyed `repo`,
`repo@tag` (pinned builds) and `repo~releases` (release lists for pinned repos), with
`generated`/`generated_epoch` at the top and the published checksum files parsed into
each entry's `sha256` map. Clients merge it under their own cache by timestamp. It is
data like `layouts.json`, refreshed by `.github/workflows/inventory.yml` and committed
with `[skip ci]`; never edit it by hand.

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

A `hosted:` block can also carry `flatten: true`: a tree step then lands its
contents at `base` instead of under `base/<to>`. MPC 600 S needs it because its
archive is a bare `autorun/` and SampleBoot reads `<folder>/autorun.json` at the
menu folder's root.

A recipe states **point builds** (`1.3.0.12`, `1.4.0.8`), because that is what an
author tested against. The page and the selector talk about **lines** (`1.3.x`,
`1.4.x`), because that is the unit MP Selector's API changes on.

**Why the gate reads a line, not a build.** The gate's question is whether the card
is on a stock line the recipe was written for, not whether its point build equals
the one named in the file. A card inside that line is allowed whichever side of the
named build it sits on; only another line is refused.

- The line is the compatibility boundary. MP Selector's API moves between major
  lines, and Akai ships patches inside a line without moving it, so a card on
  `1.4.0.9` runs what was built for `1.4.0.8` until someone says otherwise.
- Being pedantic about point builds only produces refusals nobody has evidence for.
  `1.3.0.12` is the build every 1.3 system was written against and, in practice,
  the only 1.3 build anyone is on; a tool that answers "your `1.3.0.9` is not
  covered" is guessing about a card that does not exist.
- What it costs is real: a genuine incompatibility inside a line will not be caught
  here. The remedy is a report, then a recipe that says what was seen. Today
  `tested:` records working reports only, so the gate cannot yet downgrade on
  evidence; a narrowing has to be written into the recipe.

The `min:` on a firmware entry still applies, because that is a claim about our
release rather than about the card's build: Melodee publishes 1.4.0.8 support from
its own 0.8.0, and an older Melodee is refused on a 1.4 card. An exact match is
used first, so a per-build minimum keeps working; everything else resolves to the
newest entry of its line. The page's fit check mirrors this rule exactly, so a row
and `mpcpm check` never disagree.

**A build per firmware line.** Some packages ship a different build for each line,
and `variants:` states which build belongs to which line. Two shapes exist, and one
block covers both:

```yaml
# one release, one asset per line (MINIMOD v0.12.0)
variants:
  - firmware: ["1.4.0.8"]
    asset: ^minimod-1\.4-standard\.zip$
    label: 1.4 build
  - firmware: ["1.3.0.12"]
    asset: ^minimod-1\.3-standard\.zip$

# one release per line (MPC 600 S: 2.1A is the 1.4 build, 1.6D the 1.3 one)
variants:
  - firmware: ["1.4.0.8"]
    asset: ^MPC-600-S-OS-.*\.zip$
  - firmware: ["1.3.0.12"]
    release: v1.6D
    asset: ^MPC-600-S-OS-.*\.zip$
```

- The variant whose firmware matches the card supplies the asset pattern, and its
  `release` when it names one. `latest` becomes that release's version, so a 1.3
  card is compared against 1.6D rather than being told the newest release is a 1.4
  build it cannot run.
- `firmware_claims` is the union of the variants, and it is what the gate and every
  reason line read. A line with no variant is refused, and the reason names the lines
  the package does cover.
- `asset` falls back to `source.asset` when a variant only pins a release, and
  `label` is what a row shows ("1.3 build") when it is set.
- A host file template may use `{firmware}`, which renders the card's own build. MP
  Selector's `akai` entry is exactly that: the file has to name the firmware the
  entry is for, so a 1.3 card must not get a 1.4 claim in its menu.
- A variant can replace the install steps for its line with its own `install:`.
  Some projects change the archive shape between lines as well as the asset: HS
  Boot's 1.3 zip is one `autorun/` tree, its 1.4 zip puts `autorun.sh`, `boot/` and
  `os/` at the archive root. `steps_for(launcher, firmware)` takes the matching
  variant's steps when it declares them, and `claims_for(launcher, firmware)` reads
  the claims from those same steps, so a 1.4 card claims `autorun.sh`, `boot/` and
  `os/` rather than `autorun/`. Hosted bases remap the variant's steps the same way.
- Recipes without `variants:` behave exactly as before.

**Pinning one line to a release.** `variants[].release` is what a pin is, and two
commands edit it without touching the other line:

```sh
mpcpm pin <id> --line 1.3 --release v1.6D     # pin 1.3 to that tag; 1.4 stays where it was
mpcpm pin <id> --line 1.3 --latest            # pin it to the newest release with a build for it
mpcpm unpin <id> --line 1.3                   # let 1.3 follow the newest release again
```

`--line` takes a series (`1.3`, `1.3.x`) or a point build on it (`1.3.0.12`), and a line
the recipe does not claim is refused. `--release` is checked against the repo first: the
tag has to exist and publish an asset matching the line's build pattern. `--latest` walks
the release list rather than taking the newest tag, so a repo whose newest release is an
SP-16 or desktop build is not mistaken for an update; it is refused when the line's
asset pattern is shared with another line's variant (MPC 600 S), because there the tag
is the only thing that tells the builds apart and the newest match may be the other
line's build. The edit rewrites only the `variants:` block, so comments elsewhere in the
recipe are left as they were (a comment inside the block itself is not kept); a recipe
with no block gets a minimal one after `requires:`, and that block is removed again with
the last pin. A shared variant is split so moving one line's pin cannot change another
line's. `check` and both page views read the result through `pin_summary` and
`Row.pin_behind`; "behind" is measured against the newest release that actually
publishes a build for the line, not merely the newest tag.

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
is still tracked through a page that changes when a build lands (`watch:`). Install
a hand-downloaded archive with `mpcpm add <id> <file>` and the same page is compared
against what you installed, so a change shows up as an update, with the archive's
sha256 recorded either way. EMBER-8 is the worked example: its watch URL is the
shop's WordPress endpoint, so `check` prints the product's last-modified date.

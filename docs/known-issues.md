# Known issues

Things seen on a real MPC Sample that are open. Every entry says what was run, what
happened, and what it needs. Nothing here is a claim about a package that has not
been tried.

## MPC Cave Story 1.0.0 - loads, then stops for want of game data

- **Card:** 1.4.0.8, MP Selector 1.3.1, installed as `firmware/mpc-cavestory/`.
- **Seen:** the cover opens it and it starts, then draws
  `doukutsu-rs internal error: Failed to load game data. No stage table found.`
- **Cause so far:** the release ships the runtime, not the game data. The stage table
  and assets have to be beside it.
- **Needs:** the project's data pack located, its expected path confirmed, and then
  either an install step for it or a `usage:` line saying where the files go.

## MPC Gen1Recomp 1.0.1 - loads, no ROMs on the card

- **Card:** same unit, installed as `firmware/mpc-gen1recomp/`.
- **Seen:** opens straight into its ROM picker and reports that Pokemon Red, Blue and
  Yellow are missing, with a note to copy them over USB SD-card mode.
- **Cause:** expected. ROMs are the user's to supply; they are not distributable.
- **Needs:** a `usage:` line that says so before the user opens it, which the recipe
  now carries as a hazard. Nothing else unless the runtime turns out to need a
  particular directory.

## Two from the launcher, seen but not yet explained

- `firmware/mpctracker/` was written without a `name` or `akai` file, because the
  recipe's `hosted.mpselector` block has no `write:` for them. It still opened, which
  means MP Selector falls back to something for a folder it cannot read. The block
  now writes both, but the fallback is worth knowing about before we trust the `akai`
  gate as the only guard.
- Every folder came back with `._` sidecar files beside it. **Not ours:** the install
  path writes archive members with `shutil.copyfileobj` and text files with
  `write_text`, neither of which carries extended attributes, so nothing here can
  produce an AppleDouble file. It points at a Finder or `ditto` copy of the tree onto
  exFAT at some stage. Inert for MP Selector, which skips dot names, but the card is
  noisier than it should be and `ls` stops being a reliable record.

## Not open, just recorded

- ArpeggiGator 0.1.2.1, MINIMOD 0.12.0, SampQOL OS 0.5.1, MPCTRACKER 0.1.1,
  MPC 600 S 2.1A, MPC Furnace 1.0.0 and MPC TIC-80 1.0.0 were all opened from Cover
  Flow on this unit and ran, so each now carries a `tested:` entry for 1.4.0.8.
  MINIMOD still carries the unexplained freeze it took earlier; that one needs a
  second attempt before it becomes anything more than a hazard line.

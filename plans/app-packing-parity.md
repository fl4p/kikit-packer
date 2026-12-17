# Plan: one packer for the plugin and the app

Status: steps 1 and 2 done (2026-12-03), steps 3 to 5 done (2026-12-15), step 6 done
(2026-12-16), step 7 done (2026-12-17). Decisions taken: 90° multiples only,
annotations and framing in a later phase, new keys as optional keys of `version: 1`.

## Goal

The app (`kikit-packer pack`, the GUI) and the KiKit plugin (`kikit-packer.py`) pack with
separate code. The plugin has the features; the app has the verified pipeline. Move the
plugin's packing into `kikit_packer/` so both use the same code, and expose the features in the
app's project format and GUI.

## What each side has today

| Feature | Plugin (`kikit-packer.py`) | App (`kikit_packer/`) |
|---|---|---|
| Free packing (rpack), min. bounding area | yes | yes (`plan_v1`) |
| Rotation candidates | per group of copies: `prod(qty+1)` | every copy: `2^n`, refused above 2^20 |
| `pack: row / column / vcut` | yes | no |
| `center` | yes | no |
| V-cut check | yes, framing-aware | no; cuts are `none` or `mousebites` only |
| Per-board `rotate` / `allow_rotation` | any angle | no (legacy `rotate` ignored with a warning) |
| Panel title from the boards | yes | no |
| Boards from `kikit:Board` annotations | yes | no; whole board files only |
| Framing (rails, frame) | from the KiKit command | always `none` |
| Snapshots, verification, atomic output | no | yes |

Both minimise the panel's bounding area: the plugin maximises density (board area ÷ bounding
area), and board area does not change with rotation, so the objective is the same. They differ
only in how ties are broken.

## Constraints found in the app

- **0°/90° is built into the plan format.** `protocol.py` rejects any other
  `packing_rotation_deg`; `geometry.planned_substrate_bounds`, `verify.py` (expected outline per
  angle, `expected_inventory["substrates"]["0"|"90"]`), `plugin.py` (`origin` top-left/top-right)
  and `gui/preview.py` all assume one of the two. 180°/270° needs each of these extended;
  arbitrary angles would also need verification that compares rotated polygons with rounding.
- **The project format is strict.** `config.py` rejects unknown keys, so every new key is an
  explicit format change.
- The app's board size is `copper_bounds_iu`, the bounding box of everything on the board, so
  parts sticking out are already included, like the plugin's `rotated_bbox`.
- Nothing in the app pins exact layouts in tests or reads the title block, so neither blocks
  this work.

## Steps

### 1. Move the pure packing code into `kikit_packer/packcore.py` (no behaviour change)

Move the functions that need only `rpack` and `numpy`: `rotation_subsets`, `strip_pack`,
`optimal_pack`, `iter_vcut_conflicts` / `vcut_conflicts` / `vcuts_clear`, `PACK_MODES`,
`FRAMED_SIDES` and the V-cut tolerances. `kikit-packer.py` imports them (it already imports
from `kikit_packer.plugin`) and keeps everything that touches `pcbnew` or KiKit: config
parsing, annotation extraction, `rotated_bbox`, `rotated_outline`, `framing_overlaps`,
appending, titles.

Tests first: unit tests for `strip_pack` (with and without `center`), `rotation_subsets`,
`optimal_pack` (modes, groups, `accept` ranks) and `iter_vcut_conflicts` (framed sides, frame
cuts, offset, protruding extents), written against the current code, then moved with it. The
existing example-panel test in `tests/integration/test_raw_plugin.py` must stay identical.

### 2. Plan the app's layouts with `optimal_pack`

Replace `plan_v1`'s loop with `optimal_pack`, with one group per board row (its copies are
interchangeable). That cuts the candidates from `2^n` to `prod(qty+1)`: 1 + 4 copies drop from
32 to 10, and 20 copies of one board from 2^20 to 21. `candidate_limit` then counts rotation
subsets. Keep `PackingResult` and the plan format unchanged in this step.

Expected change: existing projects can get a different layout where two layouts tie on area.
Record that in the changelog.

### 3. Rotation in the app: `rotate` and `allow_rotation`, multiples of 90° only

- Config: `boards[].rotate` (0, 90, 180, 270) and `boards[].allow_rotation`, as in the plugin.
- Plan: `packing_rotation_deg` and `append.rotation_deg` in {0, 90, 180, 270}; origin chosen
  per angle.
- `source_copy_profile`: an expected outline for each angle used.
- `planned_substrate_bounds`, `verify.py`, `gui/preview.py`: all four angles.
- Integration test: one board at each angle, verified end to end.

Arbitrary angles stay plugin-only (see decisions).

Done. Found on the way, and fixed with it: main's 90deg placement formula turned the wrong way
(wrong only for boards whose copper sits off-centre in the outline), and verification refused
real boards at any angle: KiKit crops zones to the board outline and adjusts keep-upright text
angles, and KiCad leaves unused fields (polygon start/end, Bezier points and arc angles on other
shapes) unmoved and rounds turned text boxes differently.

Still open, not about rotation, each its own change:

- ~~**Outline tolerance.**~~ Fixed: checks that compare KiKit's float outline (material,
  panel and placement bounds, mousebite holes) allow a per-board tolerance derived from KiKit's
  simplification (5 x 1 um) and the arcs whose point count a move can change
  (`fingerprint.substrate_tolerance_iu`). seed-test-3v3d now packs at all four angles.
  Possible leftovers, not seen yet: a sliver joined to a tab, and hole counts on cuts that are an
  exact multiple of the spacing; both refuse a panel rather than pass a bad one.
- ~~**Setup digest.**~~ Fixed: the panel now inherits the authority's plot settings (KiKit left
  them at KiCad's defaults), and the authority's setup is digested as the running KiCad saves it,
  so files from older KiCad versions compare fairly. smart-shunt and mu_lna now pass the setup
  check.
- KiKit can leave tab stubs that touch one board; verification refuses them.
- ~~**Items on real boards.**~~ Fixed: the expected copy selects items with KiKit's own rules
  (footprints by origin, tracks and drawings by box, zones by centroid, in the source area grown
  by the widest edge line). Positions are no longer snapped to 10 nm. Derived values (boxes, arc
  centres, radii, angles) are not fingerprinted: arcs carry their midpoint, rectangles are
  compared with sorted corners, and pads and vias carry their per-layer copper (padstack).
  Footprint-owned zones are fingerprinted. Zone outlines, which KiKit crops to the board in
  floating point, are matched one to one as areas within the outline tolerance. smart-shunt,
  mu_lna, seed-test-3v3d, the example board, mu-ltz, mppt-2420-hc and adrmu6layer pack and
  verify at all four angles.
- ~~**Source files from older KiCad versions.**~~ Fixed: KiCad 10 rewrites a KiCad 9 pad's
  `"F&B.Cu"` as `"*.Cu"` on saving, so bms-c1's NPTH pads compared as changed. The expected copy
  now comes from the source as the running KiCad saves and reloads it
  (`inspect.load_as_saved`, about 0.1 s on a 3 MB board). bms-c1 packs at all four angles.
- **Not fingerprinted yet** (verification passes such a change; none of these were checked on
  HEAD either): per-layer pad clearance, zone connection and thermal settings (the PADSTACK
  getters return `std::optional` pointers SWIG cannot read), backdrill and post-machining,
  item nets, and the polygon of a text box turned by a non-right angle (whose start and end
  KiCad leaves in place, so such boards are refused today).

### 4. Pack modes, `center` and V-cuts in the app

- Config: `panel.pack` (`free`, `row`, `column`, `vcut`), `panel.center`, `cuts.mode: vcuts`.
- KiKit preset in `plugin_child.py`: `vcuts` cuts when selected.
- With V-cuts, pass `optimal_pack` the strict check built from `outline_bounds_iu` (cut
  positions) and `copper_bounds_iu` (protruding parts). The app has no framing, so the framed
  sides are `(False, False)` and the plugin's fallback for framed panels is not needed.
- KiKit writes the panel and exits with code 1 when a V-cut crosses a board. The app must treat
  that as a failed run and not promote the output. Check how `plugin_child.py` handles KiKit's
  exit code today; nothing there reads it yet.
- Integration tests: a row with `center`, a V-cut panel that passes, and one that must fail
  without promoting.

Done. The exit-code concern did not apply to the app: KiKit saves the panel and then raises
`NonFatalErrors`, which the child does not catch, so the run fails and nothing is promoted
(tested with the planner's check switched off). KiKit's own check ignores cuts up to 1 mm deep,
so verification checks the saved V-cuts itself: each line and label must be one KiKit draws,
each tab seam needs a V-cut along it, every V-cut must separate a tab, and no V-cut may run
through another board or its protruding parts. Each cut is tied to the board whose seam it
cuts: KiKit moves it `offset_mm` into that board, so a cut the same distance on the tab side is
refused. `offset_mm` must be below 1 mm with V-cuts, because KiKit refuses any V-cut 1 mm or
more inside a board, the board's own included. With V-cuts, `drill_mm`, `spacing_mm` and
`prolong_mm` are accepted and unused, as with `none`. Until step 6, the GUI drops `pack`,
`center`, `rotate`, `allow_rotation` (and, since step 5, `merge_board_titles`) when it saves a
project. mu_lna, seed-test-3v3d, the
example board, mu-ltz, mppt-2420-hc and adrmu6layer pack two copies with V-cuts in a row and in
`vcut` mode.

Found on the way, older than this step and not about V-cuts:

- **smart-shunt, two copies:** the flat-edge tab generator finds no straight outermost edge that
  faces the neighbour, so the boards get no tab (with any cut mode). Fixed tabs may work.
- **bms-c1, two copies:** a protocol document exceeds `MAX_DOCUMENT_BYTES` (16 MiB); the plan
  and result carry every fingerprinted item (8281 per copy).
- **Fixed tabs in a column** (reported by review, not reproduced here): boards with protruding
  copper at mixed angles, `tabs: fixed`, `pack: column`, fail with "saved tab material has
  invalid substrate incidence", with any cut mode. Not yet known whether the panel is bad or the
  material check too strict.

### 5. Panel title in the app

Compute the label for each row in `prepare_run` from the snapshot's title block (text
variables expanded against its project), put the final title in the plan, set it in
`SuppliedPlanPlugin`, and have `verify.py` check the saved title against the plan. Config:
`panel.merge_board_titles`, default `true` as in the plugin.

Done. Before this step the app's panel kept the authority's title block, which KiKit copies to
every panel, and nothing checked it. The app does not snapshot a non-authority board's
`.kicad_pro`, so for the title only, `prepare_run` copies it into the staging root beside a
stand-in board with the source's file name and expands the title and revision there with
`pcbnew.ExpandTextVars`, as the plugin does (one level: a variable whose value holds another
variable stays partly unexpanded, in both). The plan records each row's label, its copies and
the hash of the project used, and the expected title block: the authority's, with the merged
title and an empty revision. `SuppliedPlanPlugin` sets it; verification checks that the plan's
block follows from the authority's block and the labels, and that the saved block is that one.
Verification also re-derives each label that uses no text variable from its board's inspected
title block, and checks that the authority's label used the snapshot's project. A variable its
project does not define stays in the title as in the plugin, with a warning
(`TITLE_VARIABLE_UNRESOLVED`); a project file that is not valid JSON stops the run (see below). A board
without a title is listed by its file name (the plugin uses its name in the `.yaml`). The
manifest records the title block. `project_digest` now also covers `pack`, `center` (left out
in step 4) and `merge_board_titles`, but not the labels (`${CURRENT_DATE}` would change it daily).
Legacy list-format projects accept `merge_board_titles` at the top level, as the plugin does.
Existing projects get a new panel title by default: record that in the changelog. The GUI runs
and saves through a project it builds itself, which leaves out `merge_board_titles` (like `pack`
and `center`), so a project set to `false` gets a merged title when run from the GUI until step 6.

Found after this step, older than it and fixed on its own: **every real project was refused.**
The authority check hashed almost the whole `.kicad_pro`, but KiKit's panel project is a new one
KiCad writes, into which KiKit copies only the authority's design settings and text variables and
each board's net classes, renamed per copy (`transferProjectSettings`, `_inheritNetClasses`). On
the five real boards with a project, schematic and ERC settings, sheets, last paths and format
versions all differed, and the per-net patterns KiKit adds failed the check. Also, only the
authority's project was snapshotted, so KiKit dropped every other board's net classes. Now every
board's `.kicad_pro` is snapshotted beside it; the plan predicts the five carried-over sections
with KiKit's own code, starting from a project the running KiCad creates; and both sides are
compared as KiCad loads and saves them (KiCad adds its current defaults to older projects when it
refills the panel, and drops duplicate patterns). Pattern order is ignored (KiKit lists them from
a set). DRC exclusions are not compared (KiKit moves them with the boards). The expected copy of
each board now has its texts baked with KiKit's `bakeTextVars` against its title block and
project when `bake_text` is on; before, a text with a variable such as `${REVISION}` was refused.
smart-shunt and bms-c1 (one copy) and seed-test-3v3d, mu-ltz and adrmu6layer (two copies) now
pack with their projects, also with V-cuts and a reference-only authority. A board project without
usable net classes, or an authority project without rule severities (KiKit then silently
transfers nothing), stops the run before packing; an authority without a project warns for each
board whose own net classes are dropped. `project_digest` now covers every board's project.
Still open: a board's own `.kicad_dru` is not read (custom rules come from the authority only);
with `verify_refill_areas`, mu-ltz is refused because its saved zone fills are stale; a text
whose baked form reaches more than 1 mm past its board's copper is left out by KiKit's item
selection, and the expected copy (selected the same way) expects that, so it passes unnoticed
(before, any text with a variable was refused).

### 6. GUI

Pack mode (choice), Center (checkbox), V-cuts in the cut-mode choice, Rotate and Allow
rotation columns in the board table, Merge board titles (checkbox). The preview draws the V-cut
lines when V-cuts are on.

Done. The board table has Rotate (0/90/180/270) and Allow rotation columns, written as the
project format reads them (`rotate` only when not 0, `allow_rotation` only when it differs from
what `rotate` implies). The settings add V-cuts to the cut mode, Pack (`auto`, `free`, `row`,
`column`, `vcut`; `auto` leaves the key out, and a loaded project whose mode is its cut mode's
default shows `auto`), Center (enabled only when the packing is not free) and Merge board titles;
mousebite drill, spacing and prolong are enabled only for mousebites, the offset for mousebites
and V-cuts. The GUI also kept `post` at its own defaults before (refill verification on), so a
loaded project's `verify_refill_areas: false` was lost; `post` is now kept as loaded, like
`layout`. The preview draws the V-cuts `packcore.predicted_vcuts` expects (split out of
`iter_vcut_conflicts`, unchanged), 3 mm past the panel as KiKit draws them; it can differ from
KiKit's where KiKit puts no tab on a facing edge. An integration test loads a project with every
new key into the real window and checks that the project it runs and saves is the same.

### 7. Docs and CI

README sections for the new keys; the changelog notes the layout change from step 2. CI already
runs unit and KiCad integration tests on every push (integration on Linux with KiCad 10 from the
KiCad PPA). The macOS install as users get it is not run in CI: hosted macOS runners were often
unavailable.

Done: `CHANGELOG.md` (Unreleased) records the layout change, the default panel title, the
project-file checks and the new keys; the README intro says what both forms share.

## Decisions needed

1. **Rotation in the app:** multiples of 90° only (recommended: covers V-cut panels, keeps
   verification exact), or any angle like the plugin (needs rounding-tolerant verification).
2. **Annotations and framing in the app:** later phase (recommended), or in this work. Both need
   changes to how the app snapshots and verifies sources.
3. **Project format:** add the new keys as optional keys of `version: 1` (recommended: existing
   files stay valid; older app versions reject new files with a clear unknown-key error), or
   start `version: 2`.

## Order and size

Steps 1 and 2 are small and can land on their own: one shared packer, fewer candidates, no new
options. Steps 3 and 4 are the bulk, mostly in the plan format and verification. Steps 5 and 6
are small once 3 and 4 are done.

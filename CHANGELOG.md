# Changelog

## Unreleased

The app now packs with the same code as the KiKit plugin and has the plugin's packing features
(see `plans/app-packing-parity.md`). Project files stay `version: 1`; the new keys are optional,
so existing files remain valid. Older app versions reject files that use them, with an
unknown-key error.

### Changed

- **Layouts can differ from earlier versions.** The packer now treats the copies of one board
  as interchangeable and tries each number of turned copies once (`prod(qty+1)` candidates
  instead of `2^n`). Where two layouts tie on area, a project can get a different one than
  before. The candidate limit (2^20) counts these, so many copies of one board no longer hit it.
- **The panel's title lists the packed boards by default** (`main-3 + 4x long`), as the plugin
  does. Set `merge_board_titles: false` to keep the authority's title and revision.
- **Every board's net classes reach the panel**, renamed per copy like its nets
  (`Board_1-Power`), as KiKit makes them. Verification checks the saved `.kicad_pro`: design
  settings, text variables, net classes, patterns and assignments.
- **Real projects pack.** Earlier versions refused the `.kicad_pro` of nearly every real board.
  A board's `.kicad_pro` must now be valid JSON with a `Default` net class (KiCad writes one);
  a broken one stops the run before packing (exit 3). If the authority has no `.kicad_pro`, the
  run warns (`BOARD_NET_CLASSES_DROPPED`) for each board whose own net classes are lost.
- The expected copy of each board has its text variables baked when `layout.bake_text` is set,
  as KiKit bakes them in the panel.

### Added

- Per-board `rotate` (`0`, `90`, `180`, `270`) and `allow_rotation`.
- `cuts.mode: vcuts`, with checks that every V-cut misses the other boards and separates a tab.
- Panel `pack` (`free`, `row`, `column`, `vcut`) and `center`.
- Panel `merge_board_titles`.
- Desktop UI: Rotate and Allow rotation columns; V-cuts, Pack, Center and Merge board titles
  controls; V-cut lines in the preview.

### Fixed

- The desktop UI replaced a loaded project's `post` settings with its own, so a project with
  `verify_refill_areas: false` ran with refill verification on. It now keeps `post` as loaded,
  like `layout`.

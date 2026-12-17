# KiKit Packer

Merge multiple boards into a single file (panel) with minimum area to reduce costs when ordering with your PCB manufacturer.

* Works with rectangular shaped boards
* based on [rectangle-packer](https://github.com/Penlect/rectangle-packer)
* finds maximum density packing by offset and 90° rotation
* applies penalty for rotation (prefer layouts with least rotated area)

It comes in two forms:

- **The app** (`kikit-packer pack`, `kikit-packer gui`): a versioned project format, a CLI and a wxPython desktop UI,
  with immutable source snapshots, output verification and rollback-safe output. See [Install on macOS](#install-on-macos).
- **The KiKit plugin** (`kikit panelize --layout 'plugin; code: kikit-packer.py.Plugin; ...'`): runs inside your own
  KiKit command. See [KiKit plugin](#kikit-plugin).

Both pack with the same code: V-cut checks, row/column layouts, 90° rotation and panel titles. The plugin
also takes any rotation angle, boards from `kikit:Board` annotations and KiKit's framing; the app does not
yet. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Example Output

<img src="example.webp" width="300"/>

Input: 2x MCU head + 5x PSU for [Fugu2](https://github.com/fl4p/Fugu2) solar charger. Please ignore
the [vcuts](https://github.com/fl4p/kikit-packer/issues/1) here.

## Requirements

- KiCad 10.x with its Python `pcbnew` and wxPython modules
- KiKit 1.8.x
- Python 3.9 or newer from the KiCad-compatible runtime

The currently tested development environment is macOS arm64 with KiCad 10.0.5 and KiKit 1.8.1.
Other platform/version combinations remain provisional until their release smoke tests pass.

## Install on macOS

Install the reviewed application with one command:

```sh
curl -fsSL https://raw.githubusercontent.com/fl4p/kikit-packer/3f649633ceca67d9b991463ba4abd207abfcdd3e/installer/bootstrap-macos.sh | /bin/sh
```

The command fetches the bootstrap from an immutable commit. The bootstrap then downloads the
reviewed application commit and verifies its SHA-256 before running it. To install from an existing source checkout instead:

```sh
./installer/install-macos.sh
```

The tested macOS arm64/Python 3.9 installer discovers KiCad's Python, creates a user-local
environment with `--system-site-packages`, inherits only KiCad's protected `pcbnew` and `wx`
modules, and forces the complete hash-locked build/runtime dependency sets into that environment.
It then runs `doctor` and creates `~/.local/bin/kikit-packer`.

A local source directory is treated as trusted development input. Release wheel installation also
requires its published SHA-256:

```sh
./installer/install-macos.sh --source dist/kikit_packer-0.1.0-py3-none-any.whl \
  --source-sha256 SHA256_FROM_RELEASE
```

`install-linux.sh` and `install-windows.ps1` deliberately fail closed until platform-specific,
hash-locked dependency sets pass their release gates. They are bootstrap entry points, not claims
of current platform support. No administrator privileges are required. The installer reports when
`~/.local/bin` is not on `PATH`. You can also use the existing development environment directly:

```sh
./venv-ki/bin/python -m kikit_packer doctor
```

## Project format

```yaml
version: 1
panel:
  authority:
    board: main.kicad_pcb
    reference_only: false
  output: combined.kicad_pcb
  max_width_mm: 100
  max_height_mm: 1000
  tabs:
    mode: flat-edge
    width_mm: 2
  cuts:
    mode: none
    drill_mm: 0.5
    spacing_mm: 0.8
    offset_mm: 0
    prolong_mm: 0
  post:
    mill_radius_mm: 1
    verify_refill_areas: true
  allow_mixed_layers: false
  allow_mixed_thickness: false
boards:
  - board: main.kicad_pcb
    qty: 1
    margin_mm: 2
  - board: long.kicad_pcb
    qty: 4
    margin_mm: 1
```

Project-relative paths resolve from the YAML directory. The authority supplies the final panel
layer set, thickness, and board setup. Set `reference_only: true` for an unplaced authority board.
A lower-layer authority is rejected. Mixed layer sets or thicknesses require their explicit
acknowledgements; incompatible explicit stackups are rejected.

The panel's project (`.kicad_pro`) gets the authority's design rules and text variables, and every
board's net classes, renamed per copy like its nets (`Board_1-Power`), as KiKit makes them. Each
board's own `.kicad_pro` is read for this, so every one must be valid JSON with
`net_settings.classes` holding a `Default` class (KiCad writes one). Verification checks these
parts of the saved project as KiCad loads them; the rest is KiCad's for a new project. If the
authority has no `.kicad_pro`, the panel gets KiCad's defaults and no board's net classes; the run
warns (`BOARD_NET_CLASSES_DROPPED`) for each board that had its own.
Custom rules (`.kicad_dru`) come from the authority only.

`margin_mm` is packing padding retained for compatibility, not a guaranteed pairwise clearance.
The default cut mode is `none`; mousebite drilling is an explicit choice.

The panel can also set:

- `cuts.mode: vcuts`: V-cuts instead of mouse bites. Only `offset_mm` applies; it moves each cut
  that far into its own board. A V-cut runs across the whole panel, so the packer keeps only
  layouts whose cuts miss every other board, including parts that stick out of a board's outline
  (see [V-cuts](#v-cuts) under the KiKit plugin; the app has no frame, so only edges that face
  another board are cut). Verification then checks the saved panel: each tab has a V-cut along
  it, every V-cut separates a tab, and no V-cut runs through a board, however shallow (KiKit's own
  check ignores cuts up to 1 mm deep).
- `pack`: the packer, `free` (default), `row`, `column` or `vcut` (tries all three; the default
  with V-cuts).
- `center`: center the boards across a row or column instead of aligning them at the top or left
  edge (default `false`; not with `pack: free`).
- `merge_board_titles`: title the panel after the packed boards, as the KiKit plugin does
  (default `true`). The title lists each board by its own title and revision, joined by `-`, or
  by its file name if it has no title (`main-3 + 4x long`). Text variables in them are expanded
  against that board's own project (`.kicad_pro`). The panel's revision is left empty; the rest
  of the title block (company, date, comments) is the authority's. Set it to `false` to keep the
  authority's title and revision. Verification checks the saved title block against the plan.

Each board can also set:

- `rotate`: turn the board before packing, counter-clockwise like KiCad: `0`, `90`, `180` or `270`
  (default `0`; `-90` means `270`). Giving `rotate` fixes the board at that angle.
- `allow_rotation`: let the packer turn the board by another 90° when that packs denser. Default
  `true`, but `false` for boards that set `rotate`; set it to `true` explicitly to make `rotate`
  only the preferred angle.

Unlike the KiKit plugin below, the app takes multiples of 90° only, so every board can be verified
exactly in the saved panel.

## CLI

Generate and optionally open a panel:

```sh
kikit-packer pack project.yaml
kikit-packer pack project.yaml --output other.kicad_pcb --open
```

Legacy YAML requires an explicit authority:

```sh
kikit-packer pack example/merge.yaml \
  --main example/main.kicad_pcb \
  --output combined.kicad_pcb
```

A successful run promotes this managed artifact set together:

```text
combined.kicad_pcb
combined.kicad_pro        # when produced
combined.kicad_dru        # when produced
combined.kicad_pcb.panel.json
```

Generation uses read-only snapshots and a nonce-bound plan. Source geometry and internal
`Edge.Cuts` are verified independently of derived zone fills. The experimental
`verify_refill_areas` guard defaults to `false`. When explicitly enabled, it requires every source
to be refill-stable, saves a canonically refilled staged panel, and independently refills a
temporary copy in the parent process. Exact integer area per zone-layer must remain identical;
equivalent filled-polygon representations are ignored. Failure, cancellation, verification errors,
and KiCad locks preserve the prior managed artifact set.

Diagnose runtime problems:

```sh
kikit-packer doctor
kikit-packer doctor project.yaml --json
```

## Desktop UI

```sh
kikit-packer gui [project.yaml]
```

The UI edits board rows and panel settings, validates and previews the immutable packing plan,
generates in a worker, supports cancellation, and opens the promoted board in KiCad.

Each board row has Rotate and Allow rotation; the panel settings include the cut mode (with
V-cuts), Pack (`auto` leaves `pack` out, so it follows the cut mode), Center and the merged panel
title. With V-cuts, the preview draws the cut lines the packer expects. Settings the UI does not
show (`layout`, and `post` apart from the mill radius) are kept as loaded.

## KiKit plugin

The plugin is loaded by path from a source checkout; installing the package is not required. It takes
tabs, cuts and post-processing from your `kikit panelize` command, but does not run the app's refill-area
audit or atomic output checks. A versioned project (`version: 1`) is refused: generate it with
`kikit-packer pack`. With `renameref` in `--layout` (e.g. `renameref: B{n}-{orig}`), each visible reference keeps its original
text on silk. `kikit-packer.py.FlatEdgeTabs` is also available as a tab plugin (`--tabs 'plugin; code: ...'`).

### Setup

You need to have KiCad with [KiKit](https://yaqwsx.github.io/KiKit/latest/installation/intro/) plugin installed.

Clone this repository into a folder (e.g. `~/dev/`)

```
git clone https://github.com/fl4p/kikit-packer
cd kikit-packer
```

Then install the requirements, according to one of the following sections for macOS, Linux and Windows:


#### Install dependencies (macOS)

Create a new virtual environment based on the KiCad one and install requirements:

```
PYTHON=/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3
${PYTHON} -m venv --system-site-packages venv-ki
./venv-ki/bin/pip3 install -r requirements.txt
```

#### Install dependencies (Linux)

Test if you can import `pcbwnew`:

```
python3 -c "import pcbnew; print(pcbnew._pcbnew)"
```

Create a new virtual environment:

```
PYTHON=python3
${PYTHON} -m venv --system-site-packages venv
./venv/bin/pip3 install -r requirements.txt
```

#### Install dependencies (Windows)

```
"C:\Program Files\KiCad\8.0\bin\python.exe" -m pip install -r requirements.txt
```

This is for KiCad 8.0, update version number if in the path if needed.

### How to use
Create a yaml file listing all your boards you want to combine and how many copies you need:

```yaml
max_width: 300mm     # optional panel size limits
max_height: 200mm
boards:
  B1:                # no filename: extracted from the main board file via its kikit:Board annotation B1
    qty: 1
    margin: 2mm      # default = 1mm
  DebugProbe:        # with filename: the name is only a label, the whole board in the file is used
    qty: 2
    filename: debug-probe/debug-probe.kicad_pcb
  Sensor:
    filename: sensor/sensor.kicad_pcb
    qty: 4
```

Per-board keys:

- `qty`: number of copies (default 1).
- `filename`: board file to use. Without it, the board name is the reference of a
  [`kikit:Board` annotation](https://yaqwsx.github.io/KiKit/latest/multiboard/) in the main board file.
- `margin`: space reserved around each copy in the packing (default `1mm`). It does not enlarge the area
  extracted from the source board. Parts that stick out of the outline (edge connectors, pads, tracks,
  graphics, but not zones or footprint text) are packed as part of the board, and the margin is added
  around them. This keeps boards apart, but KiKit places a frame or rails (`--framing`) from the board
  outlines plus the framing `vspace`/`hspace` (and `slotwidth` for `tightframe`), so parts sticking out
  on the outside of the panel can reach into the framing. The packer then prints a warning with the
  board, the side and the framing setting that clears it. It does not change your framing settings itself.
- `tolerance`: how far items may stick out of the board outline and still be included, like KiKit's
  `source.tolerance` (default `1mm`).
  In a multi-board file, keep the gap between annotated boards larger than `tolerance`: otherwise a
  neighbour's footprints and tracks near the gap are copied too (the packer prints a warning).
- Lengths must not be negative, and `max_width`/`max_height` must be greater than zero.
- `rotate`: turn the board before packing, counter-clockwise like KiCad (default `0deg`). Any angle works: the
  packer reserves the bounding box of the rotated board. Giving `rotate` fixes the board at that angle.
- `allow_rotation`: let the packer turn the board by another 90° when that packs denser. Default `true`, but
  `false` for boards that set `rotate`; set it to `true` explicitly to make `rotate` only the preferred angle.
  Among equally dense layouts the packer keeps boards at their `rotate` angle.

A top-level `pack: row` or `pack: column` places the boards in a single row or column, in the
order listed (see [V-cuts](#v-cuts)). They are aligned at the top or left edge; add `center: true`
to center them across the row or column instead.

Lengths take KiKit units (`2mm`, `0.5in`, ...). A bare number is read as millimetres.
Angles take KiKit units (`90deg`, `0.5rad`). A bare number is read as degrees.

The older list format (`- board: path.kicad_pcb`, `margin_mm: 2`) and the `input:` layout parameter
still work. In the list format `rotate` only sets the preferred angle (the packer may still turn the board
by 90°), because that format used to ignore it; use `allow_rotation: false` there to fix the angle.

Here we name this file `probe-and-4sensors.yaml`.
File names in the `.yaml` file are relative to the folder where the `.yaml` is stored.

Then run kikit from shell:

```shell
kikit panelize \
  --layout 'plugin; code: kikit-packer/kikit-packer.py.Plugin; arg:probe-and-4sensors.yaml' \
    --tabs 'fixed; hwidth: 2mm; vwidth: 2mm' \
    --cuts 'mousebites' \
    --post 'millradius: 1mm' \
  main_board.kicad_pcb combined.kicad_pcb
```

The main board command line argument (`main_board.kicad_pcb` here) and output file (`combined.kicad_pcb`) are relative to
the current working directory. The output board will have the same board setup (DRC etc.) as the main board file.
With `merge_board_titles: true` (the default) in the `.yaml` file, the panel's title lists the packed boards by
their own title and revision (`MCU-1.0 + 5x PSU-2.1`), and its revision is left empty. Text variables in them
(`${PROJECT_TITLE}`) are expanded from the board's own project. A board file without a
title is listed by its name in the `.yaml` file and its revision, if set (`PSU-2.1`); a board taken from the main
board file by its name alone. Copies of a board listed under
several names are counted together. A panel made only from annotations in the main board keeps the main board's
title and revision. Set it to `false` to always keep them. KiKit's `--text` variables `{boardTitle}` and
`{boardRevision}` read the panel's title block, so they show the merged title and an empty revision.
### V-cuts

A V-cut is a straight score line across the whole panel, so a free packing usually cuts boards in
half ([#1](https://github.com/fl4p/kikit-packer/issues/1)). Mouse bites have no such restriction
and are the recommended cut type.

With `--cuts vcuts` the packer only accepts layouts in which no V-cut line runs inside a board
(beyond 1 µm) or under another board's parts that stick out of its outline (a board's own cut under
its own edge connector is fine). It tries the free packing and a single row or column of boards, each with the
rotations the boards allow (`rotate` and `allow_rotation` apply here too), and keeps the densest
layout that passes. If none passes, it stops with an error. A top-level `pack:` key in the `.yaml`
file forces one packer: `free`, `row`, `column` or `vcut` (all three).

The check predicts KiKit's cuts: one on every board edge that faces another board or the frame
(`railstb`: top and bottom edges, `railslr`: left and right edges, `frame`/`tightframe`: all edges),
moved by the `offset` of `--cuts`. A positive offset moves every cut that far into its own board, so
the packer prints a warning for it. V-cuts need board edges at multiples of 90°, so other `rotate`
angles are refused in V-cut mode.

With a frame or rails KiKit does not tab every edge that faces the frame. If no layout passes the
check, the packer falls back to one that only assumes the outermost edges are tabbed, says so, and
relies on KiKit's own V-cut check. It also names the framings (no framing, `railstb`, `railslr`)
under which one of the same layouts would pass the check. The fallback only takes layouts where any cut KiKit might still
make inside a board is more than 1 mm deep, because KiKit ignores shallower ones and cuts under
protruding parts. KiKit does not
stop on a bad cut: it still writes the panel, with the offending cuts drawn on the Margin layer and
listed as errors, and exits with code 1. Check the exit code.

## Uninstall

A one-line or checkout installation creates a receipt-owned uninstaller. Preview receipt-bounded
removal first:

```sh
~/.local/bin/kikit-packer-uninstall
```

Add `--yes` to perform removal:

```sh
~/.local/bin/kikit-packer-uninstall --yes
```

It removes only the receipt-recorded launchers and current or retained version environments. A modified launcher or receipt aborts before any removal. User YAML files, generated
panels, and KiCad itself are never removed.

## Development

```sh
ruff check kikit_packer installer tests
pyright --project pyrightconfig.json
./venv-ki/bin/python -m pytest
./venv-ki/bin/python -m kikit_packer pack /path/to/project.yaml
```

`IMPLEMENTATION-PLAN.md` documents the run protocol, verification boundary, artifact transaction,
platform gates, and remaining release-hardening work.

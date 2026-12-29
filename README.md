# kicad-jlc-toolchain

Scripts that take a KiCad 10 board from a Python design file to JLCPCB fab and assembly
files with no GUI steps: schematic generation, PCB sync, placement helpers, a grid router,
ERC/DRC (including per-variant DRC), DFM facts, Gerbers/BOM/CPL/STEP export, LCSC part
import and JLC stock checks. Every step is a script, so a board can be rebuilt from source
and checked, and the same input gives a byte-identical board.

Built on Windows with KiCad 10.0.7 and Git Bash, and also runs on Linux (tested on Ubuntu
24.04 with KiCad 10.0.9), for JLCPCB 2- and 4-layer boards. `kicad_env.py` and `_common.sh`
hold every platform path.

## Use it in a project

The repo is meant to be a git submodule mounted at `scripts/`. Every script treats the
folder above `scripts/` as the project root.

```sh
git init my-board && cd my-board
git submodule add https://github.com/ivano5342/kicad-jlc-toolchain.git scripts
python scripts/init_project.py parts            # library name; --layers 2 for 2-layer boards
python scripts/link_lib.py hardware/<board>      # once per board folder you create
```

`init_project.py` writes, without overwriting anything that exists: `hwproject.json`,
`lib/`, `hardware/`, `.gitignore`, `.gitattributes` and a `CLAUDE.md` that imports this
file. To update the toolchain in a project: `git -C scripts pull` and commit the new
submodule commit; each project stays on the commit it pinned until you do. Clone a
project with `git clone --recursive`, or run `git submodule update --init` after a clone.

Project layout:

```
hwproject.json       library name, default layer count (see project.py)
lib/                 the project's parts library: <name>.kicad_sym, .pretty, .3dshapes,
                     parts.csv, pin_types.json, model_offsets.json, cpl_rotations.csv
hardware/<board>/    one KiCad project per board, exactly two levels down, so that
                     ${KIPRJMOD}/../../lib resolves. design.py is its source.
reports/, output/    generated (gitignored)
scripts/             this repo
```

To start from another project's parts, copy its `lib/` and run
`python scripts/rename_lib.py <old> <new>`.

## Setup

- **KiCad 10**, with a Python that provides `pcbnew`, numpy and PIL for the board scripts
  ("KiCad's Python" below). Close the board in KiCad before running them.
  - Windows: the installer. `kicad-cli` on PATH, or at `C:\Program Files\KiCad\10.0\bin`;
    KiCad's Python is the bundled `python.exe` in the same folder.
  - Ubuntu: the distribution's own package is too old, so use the KiCad PPA. KiCad's Python is
    the system one, `/usr/bin/python3`, which is why numpy and PIL come from apt:

    ```sh
    sudo add-apt-repository ppa:kicad/kicad-10.0-releases
    sudo apt install kicad kicad-symbols kicad-footprints python3-numpy python3-pil python3-venv
    ```
  - Start KiCad once and finish the first-run wizard with the default libraries. Until then
    ERC warns `lib_symbol_issues` on every power symbol, and the IPC API does not answer.
- **Python venv** at the project root, `.venv`: `pip install -r scripts/requirements.txt`
  (easyeda2kicad, build123d, kicad-python, numpy, requests); on Ubuntu, create it with
  `python3 -m venv .venv`. Needed only by `add_part`,
  `fix_models`, `check_stock` and `get_datasheet`; the schematic → board → fab pipeline runs
  on KiCad's Python plus any Python 3.
- **Git Bash** for the `.sh` scripts on Windows.

## Workflow

1. **Parts:** `bash scripts/add_part.sh <C#> ...` imports symbol, footprint and STEP model by
   LCSC number. Check each footprint against the datasheet's land pattern before using it.
2. **Schematic:** write `hardware/<board>/design.py` (format in `gen_schematic.py`), then
   `python scripts/gen_schematic.py hardware/<board>/design.py` and `bash scripts/erc.sh`.
3. **Board:** `sync_pcb.py <board> --size WxH [--layers 2|4]` creates the board with JLC rules
   and stackup. A per-board `place.py` (a table of positions; see
   `tests/router/smoketest/` for a placed example) places the parts.
4. **Routing:** route critical nets by hand or script first (RF feed, USB, regulator loops),
   then `route.py` with `<board>.route.json` routes the rest; `drc.sh` is the judge.
5. **Checks:** `drc.sh` (with schematic parity), `drc_variants.py` (each SKU with its DNP set),
   `dfm_check.py`.
6. **Outputs:** `bash scripts/export.sh <board> all` writes Gerbers, drill, BOM, CPL and STEP
   per variant to `output/`.

A per-board `build.sh` that runs steps 2 to 5 from nothing is worth having: since the
output is byte-identical run to run, any diff in the board file after a rebuild is a real
change. That holds on one platform: a board routed on Windows came out of `route.py` on Linux
with one via 0.2 mm away, so do not commit a rebuild from the other platform by accident.

## Rules

- **Schematics are generated.** Never hand-edit a `.kicad_sch`: change `design.py` and
  regenerate. Symbol UUIDs come from references; to rename a placed part, add it to
  `RENAMED` or `sync_pcb.py` replaces its footprint.
- **SWIG pcbnew rules:** use `board.Delete(item)`, never `board.Remove(item)`. Once an item
  taken out with `Remove()` is garbage-collected, later calls (`board.Tracks()`,
  `board.Zones()`, footprint loads) return untyped `SwigPyObject`. Some getters are unusable
  for the same reason (`board.GetVariantNames()`, the stackup): read those from the file.
  `NETINFO_ITEM.GetNetClass()` is another: use
  `board.GetDesignSettings().m_NetSettings.GetEffectiveNetClass(net_name)`.
- **Edit an open board through the IPC API** (kipy, from the venv) while KiCad has it open;
  use SWIG `pcbnew` only for offline batch jobs on a closed board.
- **Run DRC/ERC after every change** and triage every result as *must fix* or *intentional*
  (with a one-line reason). Use KiCad exclusions only for intentional items.
- **Read the datasheet before choosing support components** (decoupling, pull-ups, ESD,
  regulator L/C, strap pins) and cite it in the schematic notes. `get_datasheet.py <C#>`
  downloads the PDF JLCPCB hosts: ask the user before the first download of a session.
- **Parts by LCSC number with `add_part.sh`; never draw symbols or footprints from
  scratch.** Imported footprints come from EasyEDA data: check pads and pitch against the
  datasheet's land pattern and fix wrong ones in `lib/<name>.pretty`. An import is not
  finished while `add_part` exits 1 (an IC without pin types in `lib/pin_types.json`, or a
  3D model that does not sit on its footprint: `fix_models.py --nudge`).
- Prefer JLC **basic** parts, then extended. Every assembled part needs an `LCSC` field.
- **SKUs are KiCad 10 variants** (DNP sets). Every variant must pass `drc_variants.py`,
  since `kicad-cli pcb drc` has no `--variant`.
- **Net names:** rails drawn as power symbols keep their name (`GND`, `+3V3`); other nets
  are local labels, named `/NAME` on the root sheet. Scripts that take net names fail on a
  name that is not on the board.

## Fab constraints (JLCPCB)

Set on every board by `apply_jlc_rules.py`, picked by copper layer count. The constraints
are JLC's minimums; the default netclass is deliberately looser.

| Item | 4 layers | 2 layers | Default netclass |
|---|---|---|---|
| Stackup | JLC04161H-7628, 1.6 mm: 35 µm · 0.2104 7628 PP (Dk 4.4) · 15 µm · 1.065 core (Dk 4.6) · 15 µm · 0.2104 PP · 35 µm | 1.6 mm FR-4: 35 µm · 1.51 core (Dk 4.5, nominal) · 35 µm | |
| Trace / space | 0.09 / 0.09 mm | 0.10 / 0.10 mm | 0.20 / 0.15 mm |
| Via (drill / pad) | 0.15 / 0.25 mm | 0.15 / 0.25 mm | 0.30 / 0.45 mm |
| PTH annular ring | 0.15 min, 0.20 rec. | 0.18 min, 0.25 rec. | |
| Hole to hole | via 0.20, pad 0.45 mm | same | |
| Copper to edge | 0.20 mm (set 0.30) | same | |
| Solder-mask dam | 0.10 mm (green) | same | |
| Silkscreen | 0.15 mm line, 1.0 mm text | same | |

Sources: jlcpcb.com capabilities and impedance pages, checked 2026-11-10 (multilayer) and
2026-11-29 (1-2 layer). Check them again before a real order.

## Scripts

Shell scripts run under bash (Git Bash on Windows). The usage lines in the docstrings show the
Windows paths. In every description, with the board closed:

| Name | Windows | Linux |
|---|---|---|
| "KiCad's Python" | `C:\Program Files\KiCad\10.0\bin\python.exe` | `/usr/bin/python3` |
| "venv" | `.venv/Scripts/python.exe` | `.venv/bin/python` |
| plain `python` (any Python 3) | `python` | `python3` |

**Project and library**
- `kicad_env.py` (any Python): where `kicad-cli`, KiCad's Python and the stock libraries are on
  this platform; run it to print them. `_common.sh` is its counterpart for the shell scripts and
  gives a project's own scripts `$KICAD_CLI`, `$PY` (venv) and `$KPY` (KiCad's Python).
- `project.py` (any Python): reads `hwproject.json`: `lib_name`, `lib_descr`, `layers`.
  Without `lib_name` it uses the single `lib/*.kicad_sym`. `python scripts/project.py` prints
  the resolved settings.
- `init_project.py <lib_name> [--layers 2|4]`: creates the project skeleton (see above).
- `link_lib.py <project_dir>`: adds the library to a board's sym-lib-table and fp-lib-table.
- `rename_lib.py <old> <new>`: renames the library files and every reference to them (symbol
  Footprint fields, 3D model paths, `parts.csv`, project lib tables, footprint ids in boards)
  and sets `lib_name`. Regenerate the schematics afterwards.
- `add_part.sh <C#> ... [--overwrite]` (venv): imports parts via easyeda2kicad, upgrades them to
  KiCad 10, sets pin types, switches footprints to their STEP model and checks it, draws the
  body on F.Fab, rebuilds courtyards, removes on-pad silk dots and refreshes `parts.csv`.
- `fix_pin_types.py`: ERC pin types. Passives and connectors become `passive`; every IC needs
  an entry in `lib/pin_types.json`.
- `fix_models.py [footprint ...] | --nudge <fp> DX DY DZ | --set <fp> X Y Z` (venv): the 3D
  model step on its own. Hand-set offsets live in `lib/model_offsets.json`.
- `fix_footprints.py <lib.pretty> <name> ...` (KiCad's Python): courtyard and silk cleanup.
- `check_stock.py <C#> ... | --bom <bom.csv> | --search "text"` (venv): JLC stock and tier
  from the jlcpcb.com/parts endpoint (undocumented, may change). Exit 1 on zero stock.
- `get_datasheet.py [--dry-run] <C#> ...` (venv): saves the datasheet PDF to `docs/datasheets/`.

**Schematic and board**
- `gen_schematic.py <project_dir>/design.py`: generates the schematic (flat or hierarchical,
  variants, notes) and checks the exported netlist against the design file. The format is in
  its docstring. Limits: no symbol rotation, no derived (`extends`) symbols (most stock
  op-amps and logic), De Morgan style 1 only.
- `sync_pcb.py <board.kicad_pcb> [--size WxH] [--layers 2|4]` (KiCad's Python): scripted
  "Update PCB from Schematic". Adds, updates and deletes footprints and pad nets, copies the
  variants, and creates the board with JLC rules and stackup if it does not exist. It never
  moves parts or touches tracks.
- `apply_jlc_rules.py <board>` (KiCad's Python): applies the fab limits and stackup above.
- `route.py <board> [--config cfg.json] [--clear] [--report out.json]` (KiCad's Python): grid
  router (A*, rip-up and retry, plane fan-out, pours and stitching, fine-pitch escapes,
  netclass widths, rule areas, any outline). Every config key is in its docstring. Limits: no
  differential pairs, length or impedance control, one via type, and no plane on a layer it
  also routes signals on (on 2 layers use `pours` and `stitch` instead). Exits 1 if anything is
  left unrouted.
- `plot_board.py <board> <out.png> [--box X0 Y0 X1 Y1] [--layers ...] [--labels] [--nets]`
  (KiCad's Python): copper to PNG, for looking at a routed region. DRC is the judge.

**Checks and outputs**
- `drc.sh [--fast] <board> [out.json]`: DRC to `reports/`, with schematic parity unless
  `--fast`; prints a summary and exits 1 on errors.
- `drc_variants.py <board> [variant ...]` (KiCad's Python): DRC per variant on a copy where
  the DNP footprints have no courtyard.
- `erc.sh <root.kicad_sch> [out.json]`: ERC to `reports/`.
- `dfm_check.py <board> [out.json]` (KiCad's Python): DFM facts DRC does not report (vias in
  or near pads, annular rings, slots, mask dams, edge distances, copper balance).
- `export.sh [-o <dir>] <board> [variant|all]`: Gerbers, drill, zip, JLC BOM and CPL, STEP.
  Fails on a BOM line without an LCSC number and on a BOM/CPL mismatch. CPL rotations are
  corrected per footprint from `lib/cpl_rotations.csv`.
- `summarize_report.py <report.json>`: short summary of a DRC or ERC report.

## Tests

Run after changing any script; both must pass before a commit.

- `python scripts/test_gen_schematic.py [--board] [--update]`: golden-file test of the
  generator over `tests/gen_schematic/` (flat, variants, hierarchical): every sheet, the
  variant list, a BOM per variant, clean ERC; `--board` also syncs a board and needs 0 DRC
  violations and 0 parity issues.
- `python scripts/test_router.py [--update] [fixture ...]`: routes the boards in
  `tests/router/` (a placed smoke-test board, crossing nets, an L-shaped outline, a one-layer
  channel that needs a rip-up, a module keep-out, netclass rules, fine pitch, and a 2-layer
  pour/stitch board). Each needs a clean DRC and metrics no more than 10 % worse than its
  `golden.json`.

Use `--update` only after reading the diff. Fixtures use `tests/lib/testlib` and KiCad's
stock footprints; build output goes to gitignored `build/` folders inside `tests/`.

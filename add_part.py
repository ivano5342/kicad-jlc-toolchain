"""Import JLC/LCSC parts (symbol + footprint + 3D model) into the shared project library.

    .venv/Scripts/python.exe scripts/add_part.py C25804 C2040 [...] [--overwrite]
    (or: bash scripts/add_part.sh C25804 C2040)

Library (repo root, shared by every board; <lib> is the name from scripts/project.py,
i.e. "lib_name" in hwproject.json):
    lib/<lib>.kicad_sym        symbols, each with an `LCSC` field (read by export.sh's BOM)
    lib/<lib>.pretty/          footprints, referenced as <lib>:<name>
    lib/<lib>.3dshapes/        STEP models (+ bbox.json, a cache of their bounding boxes)
    lib/parts.csv              one row per imported LCSC number
    lib/pin_types.json         ERC pin types for ICs (see scripts/fix_pin_types.py)
    lib/model_offsets.json     hand-set 3D model offsets (see scripts/fix_models.py)

Steps: easyeda2kicad import -> 3D paths made project-relative -> KiCad 10 upgrade ->
pin types (fix_pin_types.py) -> models switched to STEP, checked against the
footprint, body outline drawn on F.Fab (fix_models.py) -> courtyards rebuilt and
on-pad silk dots removed (fix_footprints.py) -> parts.csv.

The import always completes, but the script exits 1 and says why if a part still
needs attention: an IC without pin types, or a 3D model that does not sit on its
footprint. Fix those before using the part.

KiCad projects live two levels down (hardware/<board>/), so 3D paths
are written as ${KIPRJMOD}/../../lib/... Run scripts/link_lib.py on a project folder
to add the library to its sym-lib-table and fp-lib-table. --lib-dir and
--model-prefix exist for a project that keeps its own copy of the library.

Converted footprints come from EasyEDA data and are not guaranteed correct. Check
pad size and pitch against the datasheet's land pattern before using a part.
"""
import argparse
import csv
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import fix_models      # noqa: E402
import fix_pin_types   # noqa: E402
import project         # noqa: E402

MODEL_PREFIX_DEFAULT = "${KIPRJMOD}/../../lib/"
CSV_FIELDS = ["LCSC", "Symbol", "Footprint", "MPN", "Manufacturer", "Description", "Datasheet"]


def kicad_cli():
    found = shutil.which("kicad-cli")
    if found:
        return found
    default = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
    if os.path.exists(default):
        return default
    sys.exit("error: kicad-cli not found")


def import_part(lcsc, lib_base, overwrite):
    """Returns (ok, is new symbol, messages)."""
    cmd = [sys.executable, "-m", "easyeda2kicad", "--full", "--lcsc_id", lcsc,
           "--output", lib_base, "--project-relative", "--custom-field", f"LCSC:{lcsc}"]
    if overwrite:
        cmd.append("--overwrite")
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                         cwd=os.path.dirname(os.path.dirname(lib_base)))
    out = res.stdout + res.stderr
    msgs = [ln.strip() for ln in out.splitlines() if "[ERROR]" in ln or "[WARNING]" in ln]
    if overwrite:
        return res.returncode == 0 and not any("[ERROR]" in m for m in msgs), True, msgs
    # easyeda2kicad reports "already exists" as an error for the symbol and for the
    # footprint separately. A new part on a footprint another part already brought
    # in (every 0402 resistor after the first) is a normal, complete import.
    if any("Symbol for" in m and "already exists" in m or "is already in" in m for m in msgs):
        return True, False, ["already in library, skipped (use --overwrite to re-import)"]
    shared = [m for m in msgs if "Footprint for" in m and "already exists" in m]
    rest = [m for m in msgs if m not in shared]
    notes = ["symbol imported; footprint already in library, reused"] if shared else []
    return not any("[ERROR]" in m for m in rest), True, notes + rest


def fix_model_paths(pretty, lib_dir, prefix_out):
    """easyeda2kicad writes ${KIPRJMOD}/<path from its cwd>; point it at the shared library."""
    prefix_in = "${KIPRJMOD}/" + os.path.basename(lib_dir) + "/"
    n = 0
    for name in os.listdir(pretty):
        if not name.endswith(".kicad_mod"):
            continue
        p = os.path.join(pretty, name)
        with open(p, encoding="utf-8") as f:
            text = f.read()
        new = text.replace(prefix_in, prefix_out)
        if new != text:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(new)
            n += 1
    return n


def upgrade_libs(sym, pretty):
    cli = kicad_cli()
    for args in (["sym", "upgrade", "--force", sym], ["fp", "upgrade", "--force", pretty]):
        res = subprocess.run([cli, *args], capture_output=True, text=True)
        if res.returncode != 0:
            print(f"warning: kicad-cli {' '.join(args[:2])} failed:\n{res.stdout}{res.stderr}")


def symbols_by_lcsc(sym):
    """Map LCSC number -> {Symbol, Footprint, MPN, ...} from the (upgraded) symbol lib."""
    with open(sym, encoding="utf-8") as f:
        text = f.read()
    result = {}
    # Top-level symbols start at one tab/two-space indent; sub-units are nested deeper.
    for m in re.finditer(r'^\s{1,2}\(symbol "([^"]+)"', text, re.M):
        start = m.start()
        nxt = re.search(r'^\s{1,2}\(symbol "', text[m.end():], re.M)
        block = text[start: m.end() + nxt.start()] if nxt else text[start:]
        props = dict(re.findall(r'\(property\s+"([^"]+)"\s+"([^"]*)"', block))
        if props.get("LCSC"):
            result[props["LCSC"]] = {
                "LCSC": props["LCSC"], "Symbol": m.group(1),
                "Footprint": props.get("Footprint", ""), "MPN": props.get("MPN", ""),
                "Manufacturer": props.get("Manufacturer", ""),
                "Description": props.get("Description", props.get("ki_description", "")),
                "Datasheet": props.get("Datasheet", ""),
            }
    return result


def write_parts_csv(path, index):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for lcsc in sorted(index, key=lambda s: int(s[1:]) if s[1:].isdigit() else 0):
            w.writerow(index[lcsc])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lcsc", nargs="+", help="LCSC part numbers, e.g. C25804")
    ap.add_argument("--overwrite", action="store_true", help="re-import parts already in the library")
    ap.add_argument("--lib-dir", default=os.path.join(ROOT, "lib"),
                    help="library folder (default: the shared lib/)")
    ap.add_argument("--model-prefix", default=MODEL_PREFIX_DEFAULT,
                    help="how footprints reach the library folder (default: %(default)s)")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # part descriptions use Ω, µ, ±

    lib_dir = os.path.abspath(args.lib_dir)
    lib_base = os.path.join(lib_dir, project.lib_name(lib_dir))
    sym, pretty = lib_base + ".kicad_sym", lib_base + ".pretty"
    os.makedirs(lib_dir, exist_ok=True)
    ids = [s.strip().upper() for s in args.lcsc]
    bad = [s for s in ids if not re.fullmatch(r"C\d+", s)]
    if bad:
        sys.exit(f"error: not LCSC numbers: {', '.join(bad)}")

    failed, attention, fresh = [], [], []
    for lcsc in ids:
        ok, is_new, msgs = import_part(lcsc, lib_base, args.overwrite)
        for m in msgs:
            print(f"  {lcsc}: {m}")
        if not ok:
            failed.append(lcsc)
        elif is_new:
            fresh.append(lcsc)

    if os.path.exists(sym):
        fixed = fix_model_paths(pretty, lib_dir, args.model_prefix)
        upgrade_libs(sym, pretty)

        untyped = fix_pin_types.fix(lib_dir, quiet=True)
        for line in untyped:
            print(f"  NO PIN TYPES: {line}")
        if untyped:
            attention.append("add pin types to pin_types.json, then run scripts/fix_pin_types.py")

        # Every footprint each run: it is idempotent, and it converts any that predate it.
        bad_models, changed = fix_models.run(lib_dir, courtyards=True)
        if bad_models:
            attention.append("3D model placement (MISMATCH above): scripts/fix_models.py --set <footprint> X Y Z")

        index = symbols_by_lcsc(sym)
        # New footprints that fix_models left untouched (no STEP model) still need
        # their courtyard rebuilt and on-pad silk dots removed.
        new_fps = {index[c]["Footprint"].split(":", 1)[-1] for c in fresh if c in index}
        fix_models.rebuild_courtyards(fix_models.Lib(lib_dir), sorted(new_fps - set(changed)))
        write_parts_csv(os.path.join(lib_dir, "parts.csv"), index)
        for lcsc in ids:
            row = index.get(lcsc)
            if row:
                print(f"{lcsc}: {row['Symbol']}  fp={row['Footprint']}  {row['Description']}")
            elif lcsc not in failed:
                failed.append(lcsc)
        if fixed:
            print(f"(rewrote 3D model paths in {fixed} footprint(s))")

    if failed:
        print(f"FAILED: {', '.join(failed)}")
    for line in attention:
        print(f"NEEDS ATTENTION: {line}")
    if failed or attention:
        sys.exit(1)


if __name__ == "__main__":
    main()

"""Run DRC once per board variant (SKU), with that variant's DNP set applied.

    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/drc_variants.py <board.kicad_pcb> [variant ...]

`kicad-cli pcb drc` has no --variant option. The copper is the same in every SKU;
what changes is which parts are fitted. So for each variant this script saves a
temporary copy of the board in which every footprint that is DNP in that variant
has its courtyard removed, and runs DRC on the copy. Two parts that share board
area (alternates, of which each SKU fits one) then pass in every variant, while a
real collision between two fitted parts still fails.

  * The plain `scripts/drc.sh` run sees all parts at once and will report those
    alternates as courtyards_overlap. That finding is intentional there; exclude it
    in KiCad with the reason "alternates, see drc_variants".
  * `lib_footprint_mismatch` is dropped from variant reports (the copies differ from
    the library on purpose), and schematic parity is left to drc.sh.

Variants are read from the board file's (variants ...) section. Reports go to
reports/<board>-drc-<variant>.json. Exit 1 if any variant has an error.
Run with the board closed in KiCad.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply_jlc_rules  # noqa: E402
from sexpr import block_end  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COURTYARDS = (pcbnew.F_CrtYd, pcbnew.B_CrtYd)


def variant_names(pcb):
    """Variant names from the board file. (board.GetVariantNames() comes back from
    SWIG as an untyped object in KiCad 10.0.7, so the file is read instead.)"""
    with open(pcb, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"^\t\(variants\b", text, re.M)
    if not m:
        return []
    block = text[m.start() + 1: block_end(text, m.start() + 1)]
    return re.findall(r'\(variant\s+\(name "([^"]+)"\)', block)


def run_variant(pcb, variant, out_json):
    """Returns (errors, warnings, number of DNP footprints)."""
    project_dir, name = os.path.dirname(pcb), os.path.basename(pcb)[:-len(".kicad_pcb")]
    tmp = os.path.join(project_dir, f"_variant_{name}_{variant}")
    board = pcbnew.LoadBoard(pcb)
    dnp = []
    for fp in board.GetFootprints():
        if fp.GetDNPForVariant(variant):
            dnp.append(fp.GetReference())
            for g in [g for g in fp.GraphicalItems() if g.GetLayer() in COURTYARDS]:
                fp.Delete(g)
    try:
        # The design rules live in the .kicad_pro (and custom rules in a .kicad_dru),
        # so the copy needs both under its own name, in the project folder so that
        # ${KIPRJMOD} library paths still resolve.
        for ext in (".kicad_pro", ".kicad_dru"):
            if os.path.exists(os.path.join(project_dir, name + ext)):
                shutil.copyfile(os.path.join(project_dir, name + ext), tmp + ext)
        pcbnew.SaveBoard(tmp + ".kicad_pcb", board)
        res = subprocess.run([apply_jlc_rules.kicad_cli(), "pcb", "drc", "--format", "json", "--severity-all",
                              "--units", "mm", "-o", out_json, tmp + ".kicad_pcb"], capture_output=True, text=True)
        if not os.path.exists(out_json):
            sys.exit(f"error: DRC did not run for variant {variant}:\n{res.stdout}{res.stderr}")
    finally:
        for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru", ".kicad_prl"):
            if os.path.exists(tmp + ext):
                os.remove(tmp + ext)
    with open(out_json, encoding="utf-8") as f:
        report = json.load(f)
    report["violations"] = [v for v in report.get("violations", []) if v.get("type") != "lib_footprint_mismatch"]
    report["variant"], report["dnp"] = variant, sorted(dnp)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    items = report["violations"] + report.get("unconnected_items", [])
    by = Counter((v.get("severity", "?"), v.get("type", "?")) for v in items)
    errors = sum(n for (sev, _), n in by.items() if sev == "error")
    print(f"variant {variant}: {len(dnp)} DNP, {errors} error(s), {len(items) - errors} warning(s)  -> {out_json}")
    for (sev, typ), n in sorted(by.items()):
        print(f"    [{sev}] {typ}: {n}")
    return errors, len(items) - errors, len(dnp)


def main(pcb, only):
    pcb = os.path.abspath(pcb)
    name = os.path.basename(pcb)[:-len(".kicad_pcb")]
    variants = variant_names(pcb)
    if only:
        missing = [v for v in only if v not in variants]
        if missing:
            sys.exit(f"error: no such variant(s) on the board: {', '.join(missing)} (have: {', '.join(variants) or 'none'})")
        variants = only
    if not variants:
        print(f"{pcb}: no variants defined; nothing to check beyond scripts/drc.sh")
        return 0
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    failed = []
    for v in variants:
        # One process per variant would be safer against SWIG quirks, but a fresh
        # LoadBoard per variant has been reliable so far.
        errors, _, _ = run_variant(pcb, v, os.path.join(ROOT, "reports", f"{name}-drc-{v}.json"))
        if errors:
            failed.append(v)
    if failed:
        print("FAILED variants:", ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2:]))

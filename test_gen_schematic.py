"""Golden-file test for scripts/gen_schematic.py.

    python scripts/test_gen_schematic.py            # check every fixture
    python scripts/test_gen_schematic.py --update   # accept the current output as golden
    python scripts/test_gen_schematic.py --board    # also sync a board per fixture (step 5)

Each fixture is a folder tests/gen_schematic/<name>/ (in the toolchain) holding a
design.py and the lib tables for tests/lib/testlib. For each one this:
  1. runs gen_schematic.py on it, which must exit 0. That includes its own check
     that the exported netlist matches the design file;
  2. runs ERC, which must report nothing at all (errors or warnings);
  3. compares every generated .kicad_sch byte for byte with golden/, and the
     project file's schematic.variants list with golden/variants.json;
  4. exports a BOM for the default variant and for each variant in the design,
     compares each with golden/bom-<variant>.csv, and checks that no two variants
     give the same BOM. A variant that changes nothing is a design error;
  5. with --board: builds a board with sync_pcb.py and requires KiCad's DRC to find
     no violation and no schematic-parity issue (unrouted connections are ignored),
     and requires the same build against a library holding extra, unused footprints
     to give a byte-identical board.

Generated files in the fixture folder are gitignored; golden/ is committed.
Re-run with --update only after reading the diff and agreeing with it.
"""
import difflib
import glob
import json
import os
import shutil
import subprocess
import sys

TOOL = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(TOOL, "tests", "gen_schematic")
GEN = os.path.join(TOOL, "gen_schematic.py")
BOM_FIELDS = "Reference,Value,Footprint,LCSC,DNP,QUANTITY"
KPY = r"C:\Program Files\KiCad\10.0\bin\python.exe"     # KiCad's Python, for sync_pcb.py

sys.path.insert(0, TOOL)
from gen_schematic import kicad_cli  # noqa: E402


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def generated_sheets(fx, name):
    """Root sheet plus every sub-sheet the generator wrote (named <NAME>*.kicad_sch)."""
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(fx, name + "*.kicad_sch")))


def read(path):
    """Text with LF line ends: kicad-cli writes CRLF on Windows, git checks golden/ out as LF."""
    with open(path, encoding="utf-8", newline="") as f:
        return f.read().replace("\r\n", "\n")


def compare(label, got, want_path, update, failures):
    if update:
        os.makedirs(os.path.dirname(want_path), exist_ok=True)
        with open(want_path, "w", encoding="utf-8", newline="") as f:
            f.write(got)
        return
    if not os.path.exists(want_path):
        failures.append(f"{label}: no golden file {os.path.relpath(want_path, TOOL)} (run with --update)")
        return
    want = read(want_path)
    if got != want:
        diff = list(difflib.unified_diff(want.splitlines(), got.splitlines(), "golden", "generated", lineterm="", n=2))
        failures.append(f"{label}: differs from golden ({len(diff)} diff lines):\n    " + "\n    ".join(diff[:40]))


def check(fx, update, board=False):
    failures = []
    name_line = next(l for l in read(os.path.join(fx, "design.py")).splitlines() if l.startswith("NAME"))
    name = name_line.split("=", 1)[1].strip().strip("\"'")
    golden = os.path.join(fx, "golden")
    for p in glob.glob(os.path.join(fx, name + "*.kicad_sch")):
        os.remove(p)            # a sheet the design no longer has must not linger

    res = run([sys.executable, GEN, os.path.join(fx, "design.py")])
    if res.returncode != 0:
        return [f"gen_schematic failed:\n{res.stdout}{res.stderr}"]

    root = os.path.join(fx, name + ".kicad_sch")
    erc_json = os.path.join(fx, "build", "erc.json")
    res = run([kicad_cli(), "sch", "erc", "--format", "json", "--severity-all", "-o", erc_json, root])
    if not os.path.exists(erc_json):
        failures.append(f"ERC did not run:\n{res.stdout}{res.stderr}")
    else:
        with open(erc_json, encoding="utf-8") as f:
            erc = json.load(f)
        items = [(v.get("severity"), v.get("type"), v.get("description")) for s in erc.get("sheets", [])
                 for v in s.get("violations", [])]
        if items:
            failures.append("ERC not clean:\n    " + "\n    ".join(f"[{a}] {b}: {c}" for a, b, c in items[:20]))

    sheets = generated_sheets(fx, name)
    if update and os.path.isdir(golden):
        for p in glob.glob(os.path.join(golden, "*.kicad_sch")):
            os.remove(p)
    for sheet in sheets:
        compare(sheet, read(os.path.join(fx, sheet)), os.path.join(golden, sheet), update, failures)
    if not update:
        extra = sorted(set(os.path.basename(p) for p in glob.glob(os.path.join(golden, "*.kicad_sch"))) - set(sheets))
        if extra:
            failures.append(f"golden sheets not generated any more: {', '.join(extra)}")

    with open(os.path.join(fx, name + ".kicad_pro"), encoding="utf-8") as f:
        variants = json.load(f).get("schematic", {}).get("variants", [])
    # Keys sorted: pcbnew rewrites the project file with sorted keys.
    compare("variants", json.dumps(variants, indent=1, sort_keys=True) + "\n",
            os.path.join(golden, "variants.json"), update, failures)

    boms = {}
    for v in [""] + [x["name"] for x in variants]:
        out = os.path.join(fx, "build", f"bom-{v or 'default'}.csv")
        res = run([kicad_cli(), "sch", "export", "bom", "--fields", BOM_FIELDS, "--group-by", "Value,Footprint,LCSC,DNP",
                   "--sort-field", "Reference", "-o", out, root] + (["--variant", v] if v else []))
        if res.returncode != 0 or not os.path.exists(out):
            failures.append(f"BOM export failed for variant '{v or 'default'}':\n{res.stdout}{res.stderr}")
            continue
        boms[v or "default"] = read(out)
        compare(f"bom-{v or 'default'}", boms[v or "default"],
                os.path.join(golden, f"bom-{v or 'default'}.csv"), update, failures)
    seen = {}
    for v, text in boms.items():
        if text in seen:
            failures.append(f"variant '{v}' gives the same BOM as '{seen[text]}'")
        seen.setdefault(text, v)
    if board:
        failures += check_board(fx, name)
    return failures


def sync_fresh(pcb):
    if os.path.exists(pcb):
        os.remove(pcb)
    res = run([KPY, os.path.join(TOOL, "sync_pcb.py"), pcb, "--size", "100x80", "--layers", "4"])
    return None if res.returncode == 0 else f"sync_pcb failed:\n{res.stdout}{res.stderr}"


def lib_copy_with_extras(fx, name):
    """Copy the fixture's schematic and project into build/libcheck/, with its own copy
    of testlib.pretty that also holds two footprints the design does not use (one
    sorting before every real one, one after). Returns the board path there."""
    alt = os.path.join(fx, "build", "libcheck")
    shutil.rmtree(alt, ignore_errors=True)
    os.makedirs(alt)
    for p in glob.glob(os.path.join(fx, name + "*.kicad_sch")) + [os.path.join(fx, name + ".kicad_pro")]:
        shutil.copy(p, alt)
    testlib = os.path.join(TOOL, "tests", "lib")
    lib = os.path.join(alt, "testlib.pretty")
    shutil.copytree(os.path.join(testlib, "testlib.pretty"), lib)
    src = read(os.path.join(lib, "R0402.kicad_mod"))
    for extra in ("000_UNUSED", "ZZZ_UNUSED"):
        with open(os.path.join(lib, extra + ".kicad_mod"), "w", encoding="utf-8", newline="") as f:
            f.write(src.replace('(footprint "R0402"', f'(footprint "{extra}"', 1))
    # The fixture's own lib tables (stock libraries included), with its
    # ${KIPRJMOD}/../../lib/ paths pointed at the same files from here, except
    # testlib.pretty, which becomes the extended copy.
    shared = "${KIPRJMOD}/../../lib/"
    for table in ("sym-lib-table", "fp-lib-table"):
        text = read(os.path.join(fx, table)).replace(shared + "testlib.pretty", "${KIPRJMOD}/testlib.pretty")
        with open(os.path.join(alt, table), "w", encoding="utf-8", newline="") as f:
            f.write(text.replace(shared, testlib.replace("\\", "/") + "/"))
    return os.path.join(alt, name + ".kicad_pcb")


def check_board(fx, name):
    """sync_pcb.py builds a fresh board from the fixture; KiCad's DRC schematic-parity
    check must then find every footprint, path, value and pad net in place. Nothing is
    placed or routed, so unconnected items are expected and ignored.

    The same board built against a footprint library that also holds unused parts
    must be byte-identical: UUIDs (and so footprint order, and so routing) may depend
    only on the design, never on what else is in lib/."""
    pcb = os.path.join(fx, name + ".kicad_pcb")
    alt_pcb = lib_copy_with_extras(fx, name)     # before the sync, which rewrites the .kicad_pro
    err = sync_fresh(pcb) or sync_fresh(alt_pcb)
    if err:
        return [err]
    failures = []
    got, want = read(alt_pcb), read(pcb)
    if got != want:
        diff = list(difflib.unified_diff(want.splitlines(), got.splitlines(), "fixture lib", "lib + unused parts",
                                         lineterm="", n=1))
        failures.append(f"board depends on unused library footprints ({len(diff)} diff lines):\n    "
                        + "\n    ".join(diff[:20]))
    out = os.path.join(fx, "build", "drc.json")
    run([kicad_cli(), "pcb", "drc", "--schematic-parity", "--format", "json", "--severity-all", "-o", out, pcb])
    if not os.path.exists(out):
        return failures + ["board DRC did not run"]
    with open(out, encoding="utf-8") as f:
        drc = json.load(f)
    items = [f"[{v['severity']}] {v['type']}: {v['description']}"
             for v in drc.get("violations", []) + drc.get("schematic_parity", [])]
    if items:
        failures.append("board from sync_pcb.py not clean:\n    " + "\n    ".join(items[:20]))
    return failures


def main():
    update = "--update" in sys.argv[1:]
    board = "--board" in sys.argv[1:]
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    fixtures = sorted(d for d in glob.glob(os.path.join(FIXTURES, "*")) if os.path.exists(os.path.join(d, "design.py")))
    if only:
        fixtures = [f for f in fixtures if os.path.basename(f) in only]
    failed = 0
    for fx in fixtures:
        failures = check(fx, update, board)
        label = os.path.relpath(fx, TOOL).replace("\\", "/")
        if failures:
            failed += 1
            print(f"FAIL {label}")
            for f in failures:
                print("  " + f)
        else:
            print(f"{'updated' if update else 'ok'}   {label}")
    if not fixtures:
        sys.exit("error: no fixtures found")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

"""Set ERC pin types on EasyEDA-imported symbols.

    python scripts/fix_pin_types.py [--lib-dir lib]

easyeda2kicad imports resistor pins as `input` and almost everything else as
`unspecified`. Left alone, ERC reports "input pin not driven" on every resistor net
and cannot check power pins at all. Rules:

  * a symbol whose reference prefix is in PASSIVE_PREFIXES gets every pin `passive`
    (connectors too: the rail they bring in is declared with a PWR_FLAG);
  * every other symbol (ICs, modules) needs an entry in <lib-dir>/pin_types.json,
    pin number -> KiCad pin type, taken from the datasheet's pin table:

        { "XC6206P332MR": { "_source": "Torex XC6206, pin configuration, SOT-23",
                            "1": "power_in", "2": "power_out", "3": "power_in" } }

    Keys starting with "_" are notes. "*" sets a default for unlisted pins.

Symbols with no rule are left untouched, listed with their pins, and the script
exits 1, so an untyped IC cannot reach a schematic unnoticed. Idempotent; called by
add_part.py after every import.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import project  # noqa: E402
PASSIVE_PREFIXES = {"R", "RN", "C", "L", "FB", "D", "LED", "J", "CN", "USB", "P", "H", "SW", "KEY",
                    "TP", "F", "Y", "X", "ANT", "BT", "BZ", "JP"}
PIN_TYPES = {"input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified",
             "power_in", "power_out", "open_collector", "open_emitter", "no_connect"}
PIN_RE = re.compile(r'\(pin (\w+) (\w+)(.*?\(name "([^"]*)".*?\(number "([^"]*)")', re.S)


def kicad_cli():
    return shutil.which("kicad-cli") or r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"


def fix(lib_dir, quiet=False):
    """Returns the list of symbols that still need a pin_types.json entry."""
    sym_path = os.path.join(lib_dir, project.lib_name(lib_dir) + ".kicad_sym")
    table_path = os.path.join(lib_dir, "pin_types.json")
    table = {}
    if os.path.exists(table_path):
        with open(table_path, encoding="utf-8") as f:
            table = json.load(f)
    for name, rule in table.items():
        bad = {v for k, v in rule.items() if not k.startswith("_")} - PIN_TYPES
        if bad:
            sys.exit(f"error: {table_path}: {name}: unknown pin type(s) {sorted(bad)}")

    with open(sym_path, encoding="utf-8") as f:
        text = f.read()
    starts = [m.start() for m in re.finditer(r'^\t\(symbol "', text, re.M)]
    out, pos, changed, untyped = [], 0, 0, []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else text.rstrip().rfind(")")
        block = text[s:e]
        name = re.match(r'\t\(symbol "([^"]+)"', block).group(1)
        ref = re.search(r'\(property\s+"Reference"\s+"([^"]*)"', block).group(1)
        rule = table.get(name)
        if rule is None and ref not in PASSIVE_PREFIXES:
            pins = ", ".join(f"{m.group(5)}={m.group(4)}" for m in PIN_RE.finditer(block))
            untyped.append(f"{name} (ref {ref}): {pins}")
            continue
        missing = []

        def repl(m):
            nonlocal changed
            want = "passive" if rule is None else rule.get(m.group(5), rule.get("*"))
            if want is None:
                missing.append(m.group(5))
                return m.group(0)
            if want != m.group(1):
                changed += 1
            return f"(pin {want} {m.group(2)}{m.group(3)}"

        block = PIN_RE.sub(repl, block)
        if missing:
            untyped.append(f"{name}: pin_types.json has no type for pin(s) {', '.join(missing)}")
        out.append(text[pos:s] + block)
        pos = e
    out.append(text[pos:])
    new = "".join(out)
    if new != text:
        with open(sym_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(new)
        # Round-trip through KiCad so a bad edit fails here, not in a schematic.
        res = subprocess.run([kicad_cli(), "sym", "upgrade", "--force", sym_path], capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(f"error: {sym_path} no longer loads:\n{res.stdout}{res.stderr}")
    if not quiet:
        print(f"{sym_path}: {changed} pin type(s) changed")
    return untyped


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lib-dir", default=os.path.join(ROOT, "lib"))
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    todo = fix(args.lib_dir)
    if todo:
        print("NO PIN TYPES (add to pin_types.json from the datasheet, then re-run):")
        for line in todo:
            print("  " + line)
        sys.exit(1)

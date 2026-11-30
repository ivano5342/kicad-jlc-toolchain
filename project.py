"""Repository settings shared by the scripts: the library name and the fab profile.

The repo root is the folder above scripts/. Settings come from <root>/hwproject.json,
every key optional:

    {
      "lib_name": "parts",       # the shared library: lib/<name>.kicad_sym, lib/<name>.pretty,
                                 # lib/<name>.3dshapes; footprints are <name>:<footprint>
      "lib_descr": "Project parts (LCSC imports)",   # descr in the lib tables
      "layers": 4                # copper layers for a board sync_pcb.py creates (2 or 4);
                                 # sync_pcb.py --layers overrides it per board
    }

Without "lib_name", the name is taken from the one *.kicad_sym in lib/ (so a repo
that already has a library needs no config). Fab rules and stackups per layer count
are in apply_jlc_rules.py.

Works in any Python 3 (repo venv or KiCad's): standard library only.
"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "hwproject.json")
LIB_DIR = os.path.join(ROOT, "lib")
DEFAULTS = {"lib_descr": "Project parts (LCSC imports)", "layers": 4}
KEYS = {"lib_name", "lib_descr", "layers"}


def config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        unknown = set(data) - KEYS
        if unknown:
            sys.exit(f"error: {CONFIG_PATH}: unknown key(s) {sorted(unknown)}; known: {sorted(KEYS)}")
        cfg.update(data)
    if cfg["layers"] not in (2, 4):
        sys.exit(f"error: {CONFIG_PATH}: layers must be 2 or 4, not {cfg['layers']}")
    return cfg


def lib_name(lib_dir=LIB_DIR):
    """The library nickname: hwproject.json "lib_name", else the one *.kicad_sym in lib_dir."""
    name = config().get("lib_name")
    if name:
        return name
    found = sorted(os.path.basename(p)[:-len(".kicad_sym")] for p in glob.glob(os.path.join(lib_dir, "*.kicad_sym")))
    if len(found) == 1:
        return found[0]
    if not found:
        sys.exit(f'error: no library in {lib_dir} yet: set "lib_name" in {CONFIG_PATH}')
    sys.exit(f'error: several libraries in {lib_dir} ({", ".join(found)}): set "lib_name" in {CONFIG_PATH}')


if __name__ == "__main__":
    cfg = config()
    print(f"root:     {ROOT}")
    print(f"config:   {CONFIG_PATH if os.path.exists(CONFIG_PATH) else '(none, defaults)'}")
    print(f"library:  {lib_name()}  ({cfg['lib_descr']})")
    print(f"layers:   {cfg['layers']} (for new boards)")

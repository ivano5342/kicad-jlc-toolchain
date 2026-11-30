"""Rename the shared library, e.g. after seeding a new repo with another project's lib/.

    python scripts/rename_lib.py <old> <new>

In lib/: renames <old>.kicad_sym, <old>.pretty and <old>.3dshapes, and rewrites the
references inside them (symbol Footprint fields "<old>:..." and footprint 3D model
paths ".../<old>.3dshapes/..."), plus the Footprint column of parts.csv.
In the repo: sets "lib_name" in hwproject.json, rewrites the library entry in every
project's sym-lib-table / fp-lib-table (projects two levels down), and rewrites the
footprint library ids and model paths in every .kicad_pcb, so placed and routed boards
keep their footprints. Schematics are generated: re-run gen_schematic.py for each
project afterwards (this lists them). design.py files naming "<old>:symbol" are listed
for a hand edit.

Refuses to run if <new> already exists in lib/. Close KiCad first.
"""
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project  # noqa: E402

ROOT, LIB = project.ROOT, project.LIB_DIR
NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def rewrite(path, pairs):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    new = text
    for pattern, repl in pairs:
        new = re.sub(pattern, repl, new)
    if new != text:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(new)
        return True
    return False


def rename_tables(old):
    """Replace the <old> entry in every project's lib tables with the configured library."""
    import link_lib
    _, entries = link_lib.entries()
    for fname, entry in entries.items():
        for table in glob.glob(os.path.join(ROOT, "*", "*", fname)):
            if rewrite(table, [(rf'(?m)^[ \t]*\(lib \(name "{re.escape(old)}"\).*$', entry.replace("\\", "\\\\"))]):
                print(f"{os.path.relpath(table, ROOT)}: entry renamed")


def main(old, new):
    for n in (old, new):
        if not NAME_RE.fullmatch(n):
            sys.exit(f"error: {n!r} is not a usable library name")
    parts = {ext: os.path.join(LIB, old + ext) for ext in (".kicad_sym", ".pretty", ".3dshapes")}
    if not os.path.exists(parts[".kicad_sym"]):
        sys.exit(f"error: no {parts['.kicad_sym']}")
    clash = [os.path.join(LIB, new + ext) for ext in parts if os.path.exists(os.path.join(LIB, new + ext))]
    if clash:
        sys.exit(f"error: already exists: {', '.join(clash)}")
    o, n = re.escape(old), new

    model = (rf"/{o}\.3dshapes/", f"/{n}.3dshapes/")
    rewrite(parts[".kicad_sym"], [(rf'(\(property "Footprint" "){o}:', rf"\g<1>{n}:")])
    for mod in glob.glob(os.path.join(parts[".pretty"], "*.kicad_mod")):
        rewrite(mod, [model])
    csv_path = os.path.join(LIB, "parts.csv")
    if os.path.exists(csv_path):
        rewrite(csv_path, [(rf",{o}:", f",{n}:")])
    for ext, src in parts.items():
        if os.path.exists(src):
            os.rename(src, os.path.join(LIB, new + ext))
    print(f"lib: {old}.* -> {new}.*")

    cfg = {}
    if os.path.exists(project.CONFIG_PATH):
        with open(project.CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    cfg["lib_name"] = new
    with open(project.CONFIG_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, indent=1)
        f.write("\n")
    print(f'{project.CONFIG_PATH}: lib_name = "{new}"')

    rename_tables(old)
    for pcb in glob.glob(os.path.join(ROOT, "*", "*", "*.kicad_pcb")):
        if rewrite(pcb, [(rf'(\(footprint "){o}:', rf"\g<1>{n}:"), model]):
            print(f"{os.path.relpath(pcb, ROOT)}: footprint library ids renamed")
    for design in glob.glob(os.path.join(ROOT, "*", "*", "design.py")):
        rel = os.path.relpath(design, ROOT)
        with open(design, encoding="utf-8") as f:
            if f'"{old}:' in f.read():
                print(f'{rel}: names "{old}:..." symbols: change them to "{new}:..." by hand')
        print(f"regenerate: python scripts/gen_schematic.py {rel}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    main(sys.argv[1], sys.argv[2])

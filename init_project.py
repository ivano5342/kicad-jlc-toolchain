"""Set up a new hardware project around this toolchain (mounted at <project>/scripts/).

    python scripts/init_project.py <lib_name> [--layers 2|4]

Creates, in the project root (the folder above scripts/), whatever is missing:
    hwproject.json   {"lib_name": <lib_name>, "layers": <layers>}
    lib/             the project's parts library folder (add_part.sh fills it)
    hardware/        one folder per board below it (then scripts/link_lib.py on each)
    .gitignore       generated folders, the venv, KiCad caches and backups
    .gitattributes   LF line endings for KiCad files and scripts
    CLAUDE.md        imports scripts/README.md, plus a section for the project's own notes
Existing files are never overwritten; each one is reported as kept.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project  # noqa: E402

ROOT = project.ROOT

GITIGNORE = """\
# generated
reports/
output/
build/
# Python
.venv/
__pycache__/
# KiCad
*-backups/
fp-info-cache
*.kicad_prl
*.lck
# datasheets are large; keep docs/datasheets/index.csv
docs/datasheets/*.pdf
docs/datasheets/*.txt
"""

GITATTRIBUTES = """\
* text=auto
*.sh text eol=lf
*.py text eol=lf
*.md text eol=lf
*.json text eol=lf
*.csv text eol=lf
*.kicad_pcb text eol=lf
*.kicad_sch text eol=lf
*.kicad_pro text eol=lf
*.kicad_sym text eol=lf
*.kicad_mod text eol=lf
*.kicad_dru text eol=lf
sym-lib-table text eol=lf
fp-lib-table text eol=lf
*.step binary
*.stl binary
*.zip binary
*.png binary
*.pdf binary
"""

CLAUDE_MD = """\
# {name}

@scripts/README.md

The toolchain reference above comes from the `scripts/` submodule. Project-specific notes
go below: what the boards are, decisions made, and anything that overrides the toolchain
defaults.

## Project notes
"""


def write(path, text):
    rel = os.path.relpath(path, ROOT)
    if os.path.exists(path):
        print(f"kept     {rel}")
        return
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"created  {rel}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lib_name", help="name of the project's parts library, e.g. parts")
    ap.add_argument("--layers", type=int, choices=(2, 4), default=4, help="default for new boards")
    args = ap.parse_args()
    for d in ("lib", "hardware"):
        path = os.path.join(ROOT, d)
        if os.path.isdir(path):
            print(f"kept     {d}/")
        else:
            os.makedirs(path)
            print(f"created  {d}/")
    write(project.CONFIG_PATH, json.dumps({"lib_name": args.lib_name, "layers": args.layers}, indent=1) + "\n")
    write(os.path.join(ROOT, ".gitignore"), GITIGNORE)
    write(os.path.join(ROOT, ".gitattributes"), GITATTRIBUTES)
    write(os.path.join(ROOT, "CLAUDE.md"), CLAUDE_MD.format(name=os.path.basename(ROOT)))
    cfg = project.config()
    print(f"library {cfg.get('lib_name')}, {cfg['layers']} layers for new boards. Next: create hardware/<board>/ "
          "and run python scripts/link_lib.py hardware/<board>")


if __name__ == "__main__":
    main()

"""Add the shared project library to a KiCad project's sym-lib-table and fp-lib-table.

    python scripts/link_lib.py <project_dir>     (e.g. hardware/sensor)

The library name and description come from scripts/project.py (hwproject.json).
The project must sit two levels below the repo root so ${KIPRJMOD}/../../lib resolves.
Safe to re-run: it leaves an existing entry of that name alone.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project  # noqa: E402

ROOT = project.ROOT
HEADERS = {"sym-lib-table": "sym_lib_table", "fp-lib-table": "fp_lib_table"}


def entries():
    name, descr = project.lib_name(), project.config()["lib_descr"]
    return name, {
        "sym-lib-table": f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/../../lib/{name}.kicad_sym")'
                         f'(options "")(descr "{descr}"))',
        "fp-lib-table": f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/../../lib/{name}.pretty")'
                        f'(options "")(descr "{descr}"))',
    }


def link(project_dir):
    rel = os.path.relpath(os.path.abspath(project_dir), ROOT)
    if rel.startswith("..") or len(rel.replace("\\", "/").split("/")) != 2:
        sys.exit(f"error: {project_dir} must be exactly two levels below the repo root")
    name, table_entries = entries()
    for fname, entry in table_entries.items():
        path = os.path.join(project_dir, fname)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            if f'(name "{name}")' in text:
                print(f"{path}: already linked")
                continue
            text = text.rstrip()
            assert text.endswith(")"), f"unexpected format in {path}"
            text = text[:-1].rstrip() + "\n" + entry + "\n)\n"
        else:
            text = f"({HEADERS[fname]}\n  (version 7)\n{entry}\n)\n"
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"{path}: linked")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    link(sys.argv[1])

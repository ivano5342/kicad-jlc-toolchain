"""Where KiCad 10 is installed: kicad-cli, the Python that has pcbnew, the stock libraries.

kicad-cli on PATH comes first. Everything else is in the platform's default place:

    Windows   C:\\Program Files\\KiCad\\10.0, with a bundled python.exe that has pcbnew
    Linux     the distribution package: /usr/share/kicad, and pcbnew in /usr/bin/python3

_common.sh does the same for the shell scripts: keep the two in step.
`python scripts/kicad_env.py` prints what this machine resolves to.

Works in any Python 3 (repo venv or KiCad's): standard library only.
"""
import os
import shutil
import sys

WINDOWS = sys.platform == "win32"
if WINDOWS:
    _ROOT = r"C:\Program Files\KiCad\10.0"
    _CLI = _ROOT + r"\bin\kicad-cli.exe"
    _PYTHON = _ROOT + r"\bin\python.exe"
    _SHARE = _ROOT + r"\share\kicad"
else:
    _CLI = "/usr/bin/kicad-cli"
    _PYTHON = "/usr/bin/python3"
    _SHARE = "/usr/share/kicad"
STOCK_SYMBOLS = os.path.join(_SHARE, "symbols")
STOCK_FOOTPRINTS = os.path.join(_SHARE, "footprints")


def kicad_cli():
    """kicad-cli: on PATH, else beside this interpreter (KiCad's own Python on Windows),
    else the default install."""
    found = shutil.which("kicad-cli")
    if found:
        return found
    for cand in (os.path.join(os.path.dirname(sys.executable), os.path.basename(_CLI)), _CLI):
        if os.path.exists(cand):
            return cand
    sys.exit("error: kicad-cli not found (install KiCad 10 or add its bin folder to PATH)")


def kicad_python():
    """The interpreter that can import pcbnew ("KiCad's Python"). On Windows it sits beside
    kicad-cli; on Linux it is the system Python, never the repo venv."""
    if WINDOWS:
        beside = os.path.join(os.path.dirname(kicad_cli()), "python.exe")
        if os.path.exists(beside):
            return beside
    return _PYTHON


if __name__ == "__main__":
    print(f"kicad-cli:      {kicad_cli()}")
    print(f"KiCad's Python: {kicad_python()}")
    print(f"symbols:        {STOCK_SYMBOLS}")
    print(f"footprints:     {STOCK_FOOTPRINTS}")

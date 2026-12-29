# Shared helpers for the scripts in this folder. Source it, don't run it.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Same lookup as kicad_env.py: keep the two in step.
KICAD_WIN="/c/Program Files/KiCad/10.0/bin"   # Windows default install, under Git Bash

# Find kicad-cli: PATH first, then the default KiCad 10 install location.
if command -v kicad-cli >/dev/null 2>&1; then
  KICAD_CLI="kicad-cli"
elif [ -x "$KICAD_WIN/kicad-cli.exe" ]; then
  KICAD_CLI="$KICAD_WIN/kicad-cli.exe"
else
  echo "error: kicad-cli not found (install KiCad 10 or add its bin/ to PATH)" >&2
  exit 127
fi

# Python for report summaries: repo venv if present, else system python.
if [ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
  PY="$REPO_ROOT/.venv/Scripts/python.exe"
elif [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  PY="$REPO_ROOT/.venv/bin/python"
elif command -v python >/dev/null 2>&1; then
  PY="python"
else
  PY="python3"   # Ubuntu has no plain "python"
fi

# KiCad's Python, the interpreter with pcbnew: bundled on Windows, the system one on Linux.
if [ -x "$KICAD_WIN/python.exe" ]; then
  KPY="$KICAD_WIN/python.exe"
else
  KPY="/usr/bin/python3"
fi

kicad() { "$KICAD_CLI" "$@"; }

need_file() {
  if [ ! -f "$1" ]; then echo "error: file not found: $1" >&2; exit 2; fi
}

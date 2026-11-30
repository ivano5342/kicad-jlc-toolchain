# Shared helpers for the scripts in this folder. Source it, don't run it.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Find kicad-cli: PATH first, then the default KiCad 10 install location.
if command -v kicad-cli >/dev/null 2>&1; then
  KICAD_CLI="kicad-cli"
elif [ -x "/c/Program Files/KiCad/10.0/bin/kicad-cli.exe" ]; then
  KICAD_CLI="/c/Program Files/KiCad/10.0/bin/kicad-cli.exe"
else
  echo "error: kicad-cli not found (install KiCad 10 or add its bin/ to PATH)" >&2
  exit 127
fi

# Python for report summaries: repo venv if present, else system python.
if [ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
  PY="$REPO_ROOT/.venv/Scripts/python.exe"
elif [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  PY="$REPO_ROOT/.venv/bin/python"
else
  PY="python"
fi

kicad() { "$KICAD_CLI" "$@"; }

need_file() {
  if [ ! -f "$1" ]; then echo "error: file not found: $1" >&2; exit 2; fi
}

#!/usr/bin/env bash
# Run ERC on a schematic and write a JSON report.
#   scripts/erc.sh <root.kicad_sch> [out.json]
# Default output: reports/<schematic>-erc.json. Exit 1 if any error-level item.
source "$(dirname "$0")/_common.sh"

SCH="${1:?usage: erc.sh <root.kicad_sch> [out.json]}"
need_file "$SCH"
NAME="$(basename "$SCH" .kicad_sch)"
OUT="${2:-$REPO_ROOT/reports/$NAME-erc.json}"
mkdir -p "$(dirname "$OUT")"

kicad sch erc --format json --severity-all --units mm -o "$OUT" "$SCH"
"$PY" "$REPO_ROOT/scripts/summarize_report.py" "$OUT"

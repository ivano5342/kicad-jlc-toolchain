#!/usr/bin/env bash
# Run DRC on a board and write a JSON report.
#   scripts/drc.sh [--fast] <board.kicad_pcb> [out.json]
# Default output: reports/<board>-drc.json. Checks schematic parity when a
# matching .kicad_sch sits next to the board. Exit 1 if any error-level item.
#   --fast   skip the schematic-parity check (about 4 s instead of 25 s). Use it
#            inside placement/routing loops; run without it before every commit.
# SKU variants: scripts/drc_variants.py runs the per-variant check.
source "$(dirname "$0")/_common.sh"

FAST=0
ARGV=()
for a in "$@"; do
  if [ "$a" = "--fast" ]; then FAST=1; else ARGV+=("$a"); fi
done
BOARD="${ARGV[0]:?usage: drc.sh [--fast] <board.kicad_pcb> [out.json]}"
need_file "$BOARD"
NAME="$(basename "$BOARD" .kicad_pcb)"
OUT="${ARGV[1]:-$REPO_ROOT/reports/$NAME-drc.json}"
mkdir -p "$(dirname "$OUT")"

ARGS=(pcb drc --format json --severity-all --units mm -o "$OUT")
if [ "$FAST" = 0 ] && [ -f "${BOARD%.kicad_pcb}.kicad_sch" ]; then ARGS+=(--schematic-parity); fi

kicad "${ARGS[@]}" "$BOARD"
if [ "$FAST" = 1 ]; then echo "(--fast: schematic parity NOT checked)"; fi
"$PY" "$REPO_ROOT/scripts/summarize_report.py" "$OUT"

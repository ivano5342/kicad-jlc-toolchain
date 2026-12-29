#!/usr/bin/env bash
# Export JLCPCB fab + assembly outputs for one board (optionally one variant/SKU).
#   scripts/export.sh [-o <dir>] <board.kicad_pcb> [variant]
# Writes output/<board>[-<variant>]/ (or <dir> with -o; the folder is emptied first):
#   gerbers/  Gerbers + Excellon drill (PTH/NPTH split), zipped as <name>-gerbers.zip
#   <name>-bom.csv   JLC BOM (Comment, Designator, Footprint, LCSC Part #), from the
#                    .kicad_sch next to the board; skipped if there is none
#   <name>-cpl.csv   JLC pick-and-place (Designator, Mid X, Mid Y, Layer, Rotation),
#                    with the per-footprint corrections from lib/cpl_rotations.csv
#   <name>.step      3D model of the assembled board
# variant: a variant (SKU) defined on the board; anything else is an error, because
#   kicad-cli silently exports the default for an unknown name. "all" exports every
#   variant (or the plain board if it has none), each into output/<board>[-<variant>]/
#   (or <dir>/<tag>/). The export fails if a BOM line has no LCSC number or the BOM
#   and the CPL list different parts.
source "$(dirname "$0")/_common.sh"

OUT=""
ARGV=()
while [ $# -gt 0 ]; do
  case "$1" in
    -o) OUT="${2:?-o needs a directory}"; shift 2 ;;
    *) ARGV+=("$1"); shift ;;
  esac
done
BOARD="${ARGV[0]:?usage: export.sh [-o <dir>] <board.kicad_pcb> [variant]}"
VARIANT="${ARGV[1]:-}"
need_file "$BOARD"
NAME="$(basename "$BOARD" .kicad_pcb)"
SCH="${BOARD%.kicad_pcb}.kicad_sch"

# Variant names from the board file's (variants ...) block.
# (Windows Python prints CRLF; tr drops the CR so the names are clean.)
mapfile -t VARIANTS < <("$PY" - "$BOARD" <<'EOF' | tr -d '\r'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"^\t\(variants\b(.*?)^\t\)", text, re.M | re.S)
for name in re.findall(r'\(variant\s+\(name "([^"]+)"\)', m.group(1) if m else ""):
    print(name)
EOF
)
if [ "$VARIANT" = "all" ]; then
  # A board with variants has no "default" SKU: without --variant nothing is DNP
  # and the variants' not-in-BOM flags are not applied, so that export is skipped.
  LIST=("${VARIANTS[@]}")
  if [ ${#LIST[@]} -eq 0 ]; then LIST=(""); fi
  for v in "${LIST[@]}"; do
    t="$NAME${v:+-$v}"
    bash "$0" ${OUT:+-o "$OUT/$t"} "$BOARD" $v
  done
  exit 0
fi
if [ -n "$VARIANT" ] && [[ ! " ${VARIANTS[*]} " == *" $VARIANT "* ]]; then
  echo "error: no variant '$VARIANT' on $BOARD (have: ${VARIANTS[*]:-none})" >&2
  exit 2
fi
TAG="$NAME${VARIANT:+-$VARIANT}"
OUT="${OUT:-$REPO_ROOT/output/$TAG}"
VARG=()
if [ -n "$VARIANT" ]; then VARG=(--variant "$VARIANT"); fi

# The folder is wiped, so refuse anything that is not clearly an export folder.
if [ -d "$OUT" ] && [ -n "$(ls -A "$OUT")" ] && [ ! -d "$OUT/gerbers" ]; then
  echo "error: $OUT exists, is not empty and does not look like an export folder" >&2
  exit 2
fi
rm -rf "$OUT"
mkdir -p "$OUT/gerbers"

# Layer list follows the board's copper count (2 or 4 layers).
CU="F.Cu,B.Cu"
if grep -q '"In1.Cu"' "$BOARD"; then CU="F.Cu,In1.Cu,In2.Cu,B.Cu"; fi
LAYERS="$CU,F.Paste,B.Paste,F.Silkscreen,B.Silkscreen,F.Mask,B.Mask,Edge.Cuts"

echo "== gerbers"
kicad pcb export gerbers -o "$OUT/gerbers/" -l "$LAYERS" \
  --no-x2 --no-netlist --subtract-soldermask --check-zones "${VARG[@]}" "$BOARD"

echo "== drill"
kicad pcb export drill -o "$OUT/gerbers/" --format excellon --excellon-units mm \
  --excellon-zeros-format decimal --excellon-oval-format alternate \
  --excellon-separate-th --drill-origin absolute "$BOARD"

echo "== zip"
"$PY" - "$OUT/gerbers" "$OUT/$TAG-gerbers.zip" <<'EOF'
import pathlib, sys, zipfile
src, dst = pathlib.Path(sys.argv[1]), sys.argv[2]
with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
    for p in sorted(src.iterdir()):
        z.write(p, p.name)
print(f"  {dst} ({len(list(src.iterdir()))} files)")
EOF

echo "== pick-and-place"
kicad pcb export pos -o "$OUT/$TAG-pos-raw.csv" --format csv --units mm --side both \
  --exclude-dnp "${VARG[@]}" "$BOARD"
"$PY" - "$OUT/$TAG-pos-raw.csv" "$OUT/$TAG-cpl.csv" "$REPO_ROOT/lib/cpl_rotations.csv" <<'EOF'
import csv, re, sys
src, dst, table = sys.argv[1], sys.argv[2], sys.argv[3]
# lib/cpl_rotations.csv: footprint regex, degrees to add. JLC's reel orientation
# differs from the footprint's zero orientation for some packages; the table is
# filled in from JLC's placement preview. First matching row wins.
rules = []
try:
    with open(table, newline="", encoding="utf-8") as f:
        for row in csv.reader(f):
            if row and not row[0].lstrip().startswith("#") and row[0] != "footprint_regex":
                rules.append((re.compile(row[0]), float(row[1])))
except FileNotFoundError:
    pass
with open(src, newline="", encoding="utf-8") as f:
    rows = list(csv.DictReader(f))
corrected = []
with open(dst, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
    for r in rows:
        layer = "Top" if r["Side"].lower().startswith("top") else "Bottom"
        rot = float(r["Rot"])
        add = next((deg for rx, deg in rules if rx.fullmatch(r["Package"])), 0.0)
        if add:
            # Bottom-side rotations are mirrored, so the correction is too.
            rot = (rot + (add if layer == "Top" else -add)) % 360
            corrected.append(r["Ref"])
        w.writerow([r["Ref"], r["PosX"] + "mm", r["PosY"] + "mm", layer, f"{rot:.6f}"])
print(f"  {dst} ({len(rows)} parts" + (f", rotation corrected on {' '.join(corrected)}" if corrected else "") + ")")
EOF
rm -f "$OUT/$TAG-pos-raw.csv"

if [ -f "$SCH" ]; then
  echo "== bom"
  kicad sch export bom -o "$OUT/$TAG-bom.csv" \
    --fields 'Value,Reference,Footprint,LCSC,${QUANTITY}' \
    --labels 'Comment,Designator,Footprint,LCSC Part #,Quantity' \
    --group-by 'Value,Footprint,LCSC' --ref-range-delimiter '' \
    --exclude-dnp "${VARG[@]}" "$SCH"
  # JLC needs an LCSC number on every BOM line, and the BOM and the CPL must list
  # the same parts: a part in only one of them is silently left off the board.
  echo "== bom/cpl check"
  "$PY" - "$OUT/$TAG-bom.csv" "$OUT/$TAG-cpl.csv" <<'EOF'
import csv, sys
with open(sys.argv[1], newline="", encoding="utf-8") as f:
    bom = list(csv.DictReader(f))
with open(sys.argv[2], newline="", encoding="utf-8") as f:
    cpl = {r["Designator"] for r in csv.DictReader(f)}
refs = {d for r in bom for d in r["Designator"].split(",")}
bad = [r["Designator"] for r in bom if not r["LCSC Part #"].strip()]
errs = []
if bad:
    errs.append("BOM lines without an LCSC number: " + "; ".join(bad))
if refs - cpl:
    errs.append("in the BOM but not the CPL: " + " ".join(sorted(refs - cpl)))
if cpl - refs:
    errs.append("in the CPL but not the BOM: " + " ".join(sorted(cpl - refs)))
for e in errs:
    print("  error: " + e)
if errs:
    sys.exit(1)
print(f"  {len(bom)} BOM lines, {len(refs)} parts, all with LCSC numbers, same parts as the CPL")
EOF
else
  echo "== bom: skipped (no $SCH)"
fi

echo "== step"
kicad pcb export step -o "$OUT/$TAG.step" -f --subst-models "${VARG[@]}" "$BOARD"

echo "done: $OUT"
ls -1 "$OUT"

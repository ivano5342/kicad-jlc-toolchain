"""Print a short summary of a kicad-cli DRC or ERC JSON report.

Usage: python summarize_report.py <report.json>
Exit code: 0 if there are no errors, 1 if there is at least one error.
"""
import json
import sys
from collections import Counter


def items_of(report):
    # DRC: violations, unconnected_items, schematic_parity at top level.
    # ERC: violations nested under each sheet.
    for key in ("violations", "unconnected_items", "schematic_parity"):
        for v in report.get(key, []):
            yield key, v
    for sheet in report.get("sheets", []):
        for v in sheet.get("violations", []):
            yield sheet.get("path", "/"), v


def main(path):
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    kind = "ERC" if "sheets" in report else "DRC"
    items = list(items_of(report))
    by_sev = Counter(v.get("severity", "?") for _, v in items)
    by_type = Counter((v.get("severity", "?"), v.get("type", "?")) for _, v in items)

    print(f"{kind} report: {path}")
    print(f"  source: {report.get('source', '?')}  kicad: {report.get('kicad_version', '?')}")
    print(f"  total: {len(items)}  " + "  ".join(f"{s}: {n}" for s, n in sorted(by_sev.items())))
    for (sev, typ), n in sorted(by_type.items()):
        print(f"    [{sev}] {typ}: {n}")
    return 1 if by_sev.get("error", 0) else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))

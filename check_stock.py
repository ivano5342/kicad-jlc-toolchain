"""Check JLCPCB assembly stock and basic/extended status for LCSC part numbers.

    .venv/Scripts/python.exe scripts/check_stock.py C5446 C25905 ...
    .venv/Scripts/python.exe scripts/check_stock.py --bom output/<board>/<board>-bom.csv
    .venv/Scripts/python.exe scripts/check_stock.py --search "TYPE-C 6P"
    add --json <file> to keep a dated snapshot of the result

Source: the JSON endpoint behind jlcpcb.com/parts (unauthenticated and undocumented,
so it can change without notice). Only the part number or search text is sent.
Tiers: `basic`; `preferred-ext` (extended part without the extended-part fee);
`extended`. Exit 1 if any requested part is missing or has zero stock.
"""
import argparse
import csv
import json
import sys
import time

import requests

URL = "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (parts-check script)"}


def query(keyword, page_size=10):
    for attempt in range(3):
        try:
            r = requests.post(URL, headers=HEADERS, timeout=20,
                              json={"keyword": keyword, "currentPage": 1, "pageSize": page_size})
            r.raise_for_status()
            data = r.json()
            if data.get("code") != 200:
                raise RuntimeError(f"api code {data.get('code')}: {data.get('message')}")
            return (data["data"]["componentPageInfo"] or {}).get("list") or []
        except Exception as e:  # network hiccup / rate limit: back off and retry
            err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"query failed for {keyword}: {err}")


def tier(c):
    if c.get("componentLibraryType") == "base":
        return "basic"
    return "preferred-ext" if c.get("preferredComponentFlag") else "extended"


def row(c):
    price = (c.get("componentPrices") or [{}])[0].get("productPrice")
    return {
        "lcsc": c.get("componentCode"), "mpn": c.get("componentModelEn"),
        "mfr": c.get("componentBrandEn"), "package": c.get("componentSpecificationEn"),
        "tier": tier(c), "stock": c.get("stockCount", 0), "price1": price,
        "desc": c.get("erpComponentName") or c.get("describe") or "",
    }


def show(rows):
    print(f"{'LCSC':<10}{'tier':<15}{'stock':>9}  {'$@1':>7}  {'package':<18}{'MPN':<28}desc")
    for r in rows:
        print(f"{r['lcsc'] or '?':<10}{r['tier']:<15}{r['stock']:>9}  {r['price1'] or 0:>7.4f}  "
              f"{(r['package'] or '')[:17]:<18}{(r['mpn'] or '')[:27]:<28}{r['desc'][:50]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lcsc", nargs="*")
    ap.add_argument("--bom", help="JLC BOM csv with an 'LCSC Part #' column")
    ap.add_argument("--search", help="free-text search instead of exact part numbers")
    ap.add_argument("--json", help="also write the rows to this JSON file")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.search:
        rows = [row(c) for c in query(args.search, 25)]
        rows.sort(key=lambda r: (r["tier"] != "basic", -r["stock"]))
        show(rows)
        return 0

    ids = [s.upper() for s in args.lcsc]
    if args.bom:
        with open(args.bom, newline="", encoding="utf-8") as f:
            ids += [r["LCSC Part #"].strip().upper() for r in csv.DictReader(f) if r.get("LCSC Part #")]
    ids = list(dict.fromkeys(ids))
    rows, bad = [], []
    for lcsc in ids:
        hit = [c for c in query(lcsc) if c.get("componentCode") == lcsc]
        if not hit:
            rows.append({"lcsc": lcsc, "mpn": "NOT FOUND", "mfr": "", "package": "", "tier": "-",
                         "stock": 0, "price1": 0, "desc": ""})
        else:
            rows.append(row(hit[0]))
        if rows[-1]["stock"] <= 0:
            bad.append(lcsc)
        time.sleep(0.3)
    show(rows)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)
    if bad:
        print("NO STOCK / NOT FOUND:", ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

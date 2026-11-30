"""Fetch the datasheet PDF for LCSC part numbers into docs/datasheets/.

    .venv/Scripts/python.exe scripts/get_datasheet.py C5446 C456012 [...]
    .venv/Scripts/python.exe scripts/get_datasheet.py --dry-run C5446    (show name, source, size; download nothing)

The workflow (README.md) requires reading the datasheet before choosing support components and
citing the section. The LCSC datasheet page is a JavaScript viewer that cannot be
read from here, and manufacturer sites often refuse scripted requests, but JLCPCB's
parts API returns a direct link to the PDF it hosts for each part. This saves that
PDF as docs/datasheets/<C#>_<MPN>.pdf and records it in docs/datasheets/index.csv
(LCSC, MPN, manufacturer, file, bytes, sha256, fetched, source page).

The PDFs are gitignored (third-party documents, easily re-fetched); index.csv is
committed so the set of datasheets a design was based on is on record. A file that
already exists is kept unless --force is given. Only the part number is sent.
Read the result with the Read tool (pages="1-5" etc.).
"""
import argparse
import csv
import datetime
import hashlib
import os
import re
import sys

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "docs", "datasheets")
INDEX = os.path.join(DEST, "index.csv")
API = "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
UA = {"User-Agent": "Mozilla/5.0 (datasheet fetch script)"}
FIELDS = ["LCSC", "MPN", "Manufacturer", "File", "Bytes", "SHA256", "Fetched", "Source"]
MAX_BYTES = 60 * 1024 * 1024


def lookup(lcsc):
    r = requests.post(API, headers={**UA, "Content-Type": "application/json"}, timeout=20,
                      json={"keyword": lcsc, "currentPage": 1, "pageSize": 10})
    r.raise_for_status()
    items = ((r.json().get("data") or {}).get("componentPageInfo") or {}).get("list") or []
    return next((c for c in items if c.get("componentCode") == lcsc), None)


def load_index():
    if not os.path.exists(INDEX):
        return {}
    with open(INDEX, newline="", encoding="utf-8") as f:
        return {row["LCSC"]: row for row in csv.DictReader(f)}


def save_index(index):
    with open(INDEX, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for key in sorted(index, key=lambda s: int(s[1:])):
            w.writerow(index[key])


def fetch(lcsc, dry_run, force, index):
    part = lookup(lcsc)
    if part is None:
        print(f"{lcsc}: not found in JLCPCB's parts list")
        return False
    mpn = part.get("componentModelEn") or "unknown"
    url = part.get("dataManualFileAccessIdUrl")
    page = part.get("dataManualUrl") or ""
    name = f"{lcsc}_{re.sub(r'[^A-Za-z0-9._-]+', '-', mpn).strip('-')}.pdf"
    path = os.path.join(DEST, name)
    if not url:
        print(f"{lcsc}: {mpn}: JLCPCB hosts no datasheet file (page: {page or 'none'})")
        return False
    if os.path.exists(path) and not force:
        print(f"{lcsc}: {name} already present ({os.path.getsize(path)} bytes); --force to re-fetch")
        return True
    with requests.get(url, headers=UA, timeout=60, stream=True) as r:
        r.raise_for_status()
        size = r.headers.get("Content-Length", "?")
        if dry_run:
            print(f"{lcsc}: would save docs/datasheets/{name}  ({size} bytes, {r.headers.get('Content-Type', '?')}, "
                  f"from {url.split('?')[0]})")
            return True
        data = b""
        for chunk in r.iter_content(1 << 16):
            data += chunk
            if len(data) > MAX_BYTES:
                print(f"{lcsc}: larger than {MAX_BYTES} bytes, not saved")
                return False
    if not data.startswith(b"%PDF"):
        print(f"{lcsc}: {mpn}: the file JLCPCB returned is not a PDF, not saved")
        return False
    os.makedirs(DEST, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    index[lcsc] = {"LCSC": lcsc, "MPN": mpn, "Manufacturer": part.get("componentBrandEn") or "",
                   "File": name, "Bytes": len(data), "SHA256": hashlib.sha256(data).hexdigest(),
                   "Fetched": datetime.date.today().isoformat(), "Source": page or url.split("?")[0]}
    print(f"{lcsc}: saved docs/datasheets/{name} ({len(data)} bytes)")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lcsc", nargs="+")
    ap.add_argument("--dry-run", action="store_true", help="report name, size and source without downloading")
    ap.add_argument("--force", action="store_true", help="re-fetch files that already exist")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ids = [s.strip().upper() for s in args.lcsc]
    bad = [s for s in ids if not re.fullmatch(r"C\d+", s)]
    if bad:
        sys.exit(f"error: not LCSC numbers: {', '.join(bad)}")
    index = load_index()
    results = []
    for lcsc in ids:
        try:
            results.append(fetch(lcsc, args.dry_run, args.force, index))
        except requests.RequestException as e:
            print(f"{lcsc}: request failed: {e}")
            results.append(False)
    if not args.dry_run and any(results):
        os.makedirs(DEST, exist_ok=True)
        save_index(index)
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()

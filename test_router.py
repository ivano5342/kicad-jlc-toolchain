"""Regression test for route.py over the boards in tests/router/ (in the toolchain).

    python scripts/test_router.py            # route every fixture and check it
    python scripts/test_router.py --update   # accept the current metrics as golden
    python scripts/test_router.py channel    # only the named fixture(s)

Fixtures (tests/router/make_fixtures.py builds all but the first; see its docstring):
  smoketest  a placed smoke-test board (tests/router/smoketest/), tracks cleared
             (--clear) and routed again with its smoketest.route.json
  crossing   eight fully crossing nets, plane fan-out, a three-pad tree
  outline    L-shaped board, hole cut-out, rule-area band, fixed pre-route, SOIC-8
  channel    one layer, no vias: only completes if the router rips a net up
  module     ESP32-S3 module: the antenna keep-out is a rule area inside the footprint
  rules      netclass widths and clearances, a fixed arc, a GND pour on a signal layer
  finepitch  QFN-16 at 0.5 mm pitch, placed off the routing grid
  pour2l     2 layers: GND routed as tracks, then poured on both layers and stitched

For each fixture the router must exit 0, and KiCad's DRC (all severities) must
report no violation and no unconnected item. The exception is library-link
warnings (lib_footprint_issues / lib_footprint_mismatch): the fixture copies have no
fp-lib-table for the footprints they carry, which says nothing about routing.

Metrics (track length, vias, rip-ups, seconds) are compared with
tests/router/<name>/golden.json. More than 10 % extra length or vias, or 3x the time,
fails: a change that makes routes worse should be a decision, not an accident.
Fewer is reported, and accepted with --update. channel must report a rip-up. On
rules, every +5V track must be 0.5 mm (its netclass), every /S track 0.2 mm, and GND
must get no track (the pour already joins its pads). On pour2l, GND must end with
a router pour on each copper layer and at least one stitching via.
Boards are built in tests/router/build/ (gitignored).

Also checked: the router refuses a config that names a net not on the board.
"""
import json
import os
import re
import shutil
import subprocess
import sys

TOOL = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.join(TOOL, "tests", "router")
BUILD = os.path.join(TESTS, "build")
ROUTE = os.path.join(TOOL, "route.py")
FIXTURES = ["smoketest", "crossing", "outline", "channel", "module", "rules", "finepitch", "pour2l"]
IGNORED = {"lib_footprint_issues", "lib_footprint_mismatch"}
MUST_RIP = {"channel"}

sys.path.insert(0, TOOL)
from kicad_env import kicad_cli, kicad_python  # noqa: E402

KPY = kicad_python()     # route.py needs pcbnew


def run(cmd):
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    res.stderr = "\n".join(l for l in res.stderr.splitlines() if "memory leak" not in l)
    return res


def prepare():
    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD)
    os.makedirs(BUILD)
    res = run([KPY, os.path.join(TESTS, "make_fixtures.py"), BUILD])
    if res.returncode != 0:
        sys.exit(f"make_fixtures.py failed:\n{res.stdout}{res.stderr}")
    d = os.path.join(BUILD, "smoketest")
    os.makedirs(d)
    for ext in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(os.path.join(TESTS, "smoketest", "smoketest" + ext), d)
    for name in FIXTURES:
        shutil.copy(os.path.join(TESTS, name, name + ".route.json"), os.path.join(BUILD, name))


def check(name, update):
    failures = []
    pcb = os.path.join(BUILD, name, name + ".kicad_pcb")
    report = os.path.join(BUILD, name, "route-report.json")
    res = run([KPY, ROUTE, pcb, "--report", report] + (["--clear"] if name == "smoketest" else []))
    print("  " + "\n  ".join(res.stdout.strip().splitlines()))
    if res.returncode != 0:
        return [f"route.py exited {res.returncode}:\n{res.stderr}"]
    out = os.path.join(BUILD, name, "drc.json")
    run([kicad_cli(), "pcb", "drc", "--format", "json", "--severity-all", "-o", out, pcb])
    if not os.path.exists(out):
        return ["DRC did not run"]
    with open(out, encoding="utf-8") as f:
        drc = json.load(f)
    bad = [v for v in drc.get("violations", []) if v["type"] not in IGNORED]
    for v in bad[:15]:
        failures.append(f"DRC [{v['severity']}] {v['type']}: {v['description']} "
                        f"({'; '.join(i['description'] for i in v['items'])})")
    if drc.get("unconnected_items"):
        failures.append(f"DRC: {len(drc['unconnected_items'])} unconnected item(s)")

    if name in EXTRA:
        failures += EXTRA[name](pcb)
    with open(report, encoding="utf-8") as f:
        rep = json.load(f)
    got = {"length_mm": rep["length_mm"], "vias": rep["vias"], "tracks": rep["tracks"],
           "rips": sum(rep["rips"].values()), "seconds": rep["seconds"]}
    if name in MUST_RIP and not got["rips"]:
        failures.append("no rip-up happened: the fixture no longer tests it")
    golden = os.path.join(TESTS, name, "golden.json")
    if update:
        if not failures:
            with open(golden, "w", encoding="utf-8", newline="\n") as f:
                json.dump(got, f, indent=1, sort_keys=True)
                f.write("\n")
        return failures
    if not os.path.exists(golden):
        return failures + [f"no {os.path.relpath(golden, TOOL)} (run with --update)"]
    with open(golden, encoding="utf-8") as f:
        want = json.load(f)
    for key, limit in (("length_mm", 1.10), ("vias", 1.10)):
        if got[key] > want[key] * limit + 1e-9:
            failures.append(f"{key} {got[key]} is more than {round((limit - 1) * 100)} % over golden {want[key]}")
        elif got[key] < want[key]:
            print(f"  better than golden: {key} {got[key]} < {want[key]} (accept with --update)")
    if got["seconds"] > max(3 * want["seconds"], want["seconds"] + 2):
        failures.append(f"took {got['seconds']} s, golden {want['seconds']} s")
    return failures


def tracks(pcb):
    """[(net, width, layer)] of every straight track segment in the board file."""
    with open(pcb, encoding="utf-8") as f:
        text = f.read()
    out = []
    for body in re.findall(r"\(segment\s(.*?)\(uuid", text, re.S):
        net = re.search(r'\(net "([^"]*)"\)', body)
        width = re.search(r"\(width ([\d.]+)\)", body)
        layer = re.search(r'\(layer "([^"]+)"\)', body)
        out.append((net.group(1) if net else "", float(width.group(1)), layer.group(1)))
    return out


def check_rules(pcb):
    failures = []
    segs = tracks(pcb)
    for net, want in (("+5V", 0.5), ("/S", 0.2)):
        widths = sorted({w for n, w, _ in segs if n == net})
        if not widths:
            failures.append(f"{net}: no tracks")
        elif widths != [want]:
            failures.append(f"{net}: track widths {widths}, netclass says {want}")
    if any(n == "GND" for n, _, _ in segs):
        failures.append("GND got tracks although the F.Cu pour already joins its pads")
    return failures


def check_pour2l(pcb):
    """GND: one router pour on each copper layer, and stitching vias between them."""
    with open(pcb, encoding="utf-8") as fh:
        text = fh.read()
    failures = []
    zones = re.findall(r'\(zone\b.*?\(name "GND pour \(route\.py\)"\)', text, re.S)
    for layer in ("F.Cu", "B.Cu"):
        if not any(f'(layer "{layer}")' in z for z in zones):
            failures.append(f"no router GND pour on {layer}")
    with open(os.path.join(os.path.dirname(pcb), "route-report.json"), encoding="utf-8") as fh:
        stitched = json.load(fh).get("stitch_vias", {}).get("GND", 0)
    if stitched < 1:
        failures.append("no GND stitching vias")
    return failures


EXTRA = {"rules": check_rules, "pour2l": check_pour2l}


def check_unknown_net():
    """A config naming a net that is not on the board must be refused."""
    d = os.path.join(BUILD, "unknown-net")
    os.makedirs(d)
    pcb = os.path.join(d, "crossing.kicad_pcb")
    shutil.copy(os.path.join(BUILD, "crossing", "crossing.kicad_pcb"), pcb)
    cfg = os.path.join(d, "bad.route.json")
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"order": ["/S1", "/NOT_A_NET"]}, f)
    res = run([KPY, ROUTE, pcb, "--config", cfg])
    if res.returncode == 0 or "/NOT_A_NET" not in res.stderr:
        return [f"route.py accepted an unknown net (exit {res.returncode}):\n{res.stdout}{res.stderr}"]
    return []


def main():
    update = "--update" in sys.argv[1:]
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    unknown = [n for n in only if n not in FIXTURES]
    if unknown:
        sys.exit(f"error: unknown fixture(s) {', '.join(unknown)} (have: {', '.join(FIXTURES)})")
    prepare()
    failed = 0
    for name in only or FIXTURES:
        print(f"-- {name}")
        failures = check(name, update)
        print(f"{'FAIL' if failures else ('updated' if update else 'ok')}   tests/router/{name}")
        for f in failures:
            print("  " + f)
        failed += bool(failures)
    if not only:
        failures = check_unknown_net()
        print(f"{'FAIL' if failures else 'ok'}   unknown net in config is refused")
        for f in failures:
            print("  " + f)
        failed += bool(failures)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

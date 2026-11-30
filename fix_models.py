"""Make imported 3D models trustworthy: STEP only, placement checked, body outline drawn.

    .venv/Scripts/python.exe scripts/fix_models.py [--lib-dir lib] [footprint ...]
    .venv/Scripts/python.exe scripts/fix_models.py --set <footprint> X Y Z [--lib-dir lib]
    .venv/Scripts/python.exe scripts/fix_models.py --nudge <footprint> DX DY DZ [--lib-dir lib]

Why: easyeda2kicad writes two models per part. The .wrl has the placement baked in,
the .step does not, and the footprint points at the .wrl. KiCad's viewer then shows
one thing while `kicad-cli pcb export step --subst-models` exports another (seen in
the smoke test: a connector 1.5 mm off, capacitors half sunk into the board). And
for some parts the baked-in placement is itself wrong (a USB-C body 2.45 mm off its
pads). An enclosure fit check built on that STEP would be wrong.

For each footprint (all by default) this script:
  1. Repoints the footprint at the .step and gives it the offset that puts the STEP
     where the .wrl was. If <lib-dir>/model_offsets.json has an entry for the
     footprint, that offset is used instead. Unreferenced .wrl files are deleted.
  2. Checks the placed model against the footprint: the model's XY centre must be
     within CENTRE_TOL of the centre of pads + silk, and its underside must sit on
     the board (through-hole legs may go below). Failures are printed as MISMATCH
     and the script exits 1. Fix one with --set (absolute offset) or --nudge (added
     to the current offset, which every report line shows). Offsets are in mm in
     KiCad model axes: +x right, +y towards footprint -y, +z up. Both record the
     result in model_offsets.json, so a re-import keeps it.
  3. For footprints that pass, draws the model's XY bounding box as a rectangle on
     F.Fab. EasyEDA footprints have no fab outline, so this is the only record of the
     real body; scripts/fix_footprints.py builds the courtyard from pads + F.Fab.
     Courtyards of footprints whose outline changed are rebuilt (KiCad's Python).

STEP bounding boxes are cached in <lib>.3dshapes/bbox.json (build123d is slow to
import). Model rotation: KiCad's +z rotation is clockwise seen from above, verified
against a STEP export on 2026-11-10; x/y rotations are assumed to follow the same
sign and are flagged for a visual check.
"""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sexpr import block_end, child, children, parse  # noqa: E402
import project  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CENTRE_TOL = 0.6       # mm, model centre vs footprint centre
SEAT_TOL = 0.15        # mm, model underside vs board surface
LEG_DEPTH = 4.0        # mm, how far through-hole legs may go below the surface
NUM = r"-?\d+\.?\d*(?:[eE][-+]?\d+)?"


def kicad_cli():
    return shutil.which("kicad-cli") or r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"


class Lib:
    def __init__(self, lib_dir):
        self.dir = lib_dir
        name = project.lib_name(lib_dir)
        self.pretty = os.path.join(lib_dir, name + ".pretty")
        self.shapes = os.path.join(lib_dir, name + ".3dshapes")
        self.offsets_path = os.path.join(lib_dir, "model_offsets.json")
        self.cache_path = os.path.join(self.shapes, "bbox.json")
        self.offsets = self._load(self.offsets_path)
        self.cache = self._load(self.cache_path)
        self.cache_dirty = False

    @staticmethod
    def _load(path):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        return {}

    def save(self):
        if self.cache_dirty:
            with open(self.cache_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(self.cache, f, indent=1, sort_keys=True)
                f.write("\n")

    def names(self):
        return sorted(f[:-10] for f in os.listdir(self.pretty) if f.endswith(".kicad_mod"))

    def bbox(self, filename):
        """(x0, x1, y0, y1, z0, z1) in mm, model frame."""
        path = os.path.join(self.shapes, filename)
        if filename.lower().endswith(".wrl"):
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            xs, ys, zs = [], [], []
            for m in re.finditer(r"point\s*\[(.*?)\]", text, re.S):
                nums = [float(v) * 2.54 for v in re.findall(NUM, m.group(1))]  # VRML unit: 0.1 inch
                xs += nums[0::3]
                ys += nums[1::3]
                zs += nums[2::3]
            return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))
        size = os.path.getsize(path)
        hit = self.cache.get(filename)
        if hit and hit.get("size") == size:
            return tuple(hit["bbox"])
        from build123d import import_step  # slow import, only when the cache misses
        bb = import_step(path).bounding_box()
        box = [round(v, 4) for v in (bb.min.X, bb.max.X, bb.min.Y, bb.max.Y, bb.min.Z, bb.max.Z)]
        self.cache[filename] = {"size": size, "bbox": box}
        self.cache_dirty = True
        return tuple(box)


def rotate(p, rot):
    """KiCad model rotation (degrees about x, y, z), clockwise-positive."""
    x, y, z = p
    for axis, deg in enumerate(rot):
        a = math.radians(-deg)
        c, s = math.cos(a), math.sin(a)
        if axis == 0:
            y, z = y * c - z * s, y * s + z * c
        elif axis == 1:
            x, z = x * c + z * s, -x * s + z * c
        else:
            x, y = x * c - y * s, x * s + y * c
    return x, y, z


def placed_box(box, rot, offset):
    pts = [rotate((x, y, z), rot) for x in box[0:2] for y in box[2:4] for z in box[4:6]]
    return tuple(f(p[i] for p in pts) + offset[i] for i in range(3) for f in (min, max))


def footprint_box(tree):
    """Bounding box of pads + silk shapes in footprint coordinates, and whether it has PTH pads."""
    xs, ys, pth = [], [], False

    def add(x, y, r=0.0):
        xs.extend((x - r, x + r))
        ys.extend((y - r, y + r))

    for pad in children(tree, "pad"):
        at, size = child(pad, "at"), child(pad, "size")
        x, y = float(at[1]), float(at[2])
        w, h = float(size[1]), float(size[2])
        if len(at) > 3 and round(float(at[3])) % 180 == 90:
            w, h = h, w
        add(x - w / 2, y - h / 2)
        add(x + w / 2, y + h / 2)
        pth |= pad[2] == "thru_hole"
    for kind in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"):
        for g in children(tree, kind):
            layer = child(g, "layer")
            if not layer or layer[1] not in ("F.SilkS", "B.SilkS"):
                continue
            half = float((child(child(g, "stroke") or [], "width") or [0, 0])[1]) / 2
            if kind == "fp_circle":
                c, e = child(g, "center"), child(g, "end")
                r = math.hypot(float(e[1]) - float(c[1]), float(e[2]) - float(c[2]))
                add(float(c[1]), float(c[2]), r + half)
            elif kind == "fp_poly":
                for xy in children(child(g, "pts"), "xy"):
                    add(float(xy[1]), float(xy[2]), half)
            else:
                for key in ("start", "mid", "end"):
                    p = child(g, key)
                    if p:
                        add(float(p[1]), float(p[2]), half)
    if not xs:
        return None, pth
    return (min(xs), max(xs), min(ys), max(ys)), pth


def model_text(path, offset, rot):
    f = lambda v: f"{v:.4f}".rstrip("0").rstrip(".") if abs(v) > 5e-5 else "0"  # noqa: E731
    return (f'(model "{path}"\n\t\t(offset\n\t\t\t(xyz {f(offset[0])} {f(offset[1])} {f(offset[2])})\n\t\t)\n'
            f'\t\t(scale\n\t\t\t(xyz 1 1 1)\n\t\t)\n'
            f'\t\t(rotate\n\t\t\t(xyz {f(rot[0])} {f(rot[1])} {f(rot[2])})\n\t\t)\n\t)')


def fab_text(name, box):
    f = lambda v: f"{v:.3f}".rstrip("0").rstrip(".")  # noqa: E731
    return (f'\t(fp_rect\n\t\t(start {f(box[0])} {f(box[2])})\n\t\t(end {f(box[1])} {f(box[3])})\n'
            f'\t\t(stroke\n\t\t\t(width 0.1)\n\t\t\t(type default)\n\t\t)\n\t\t(fill no)\n'
            f'\t\t(layer "F.Fab")\n\t\t(uuid "{uuid.uuid4()}")\n\t)\n')


def process(lib, name):
    """Returns (report line, ok, file changed)."""
    path = os.path.join(lib.pretty, name + ".kicad_mod")
    with open(path, encoding="utf-8") as fh:
        text = original = fh.read()
    tree = parse(text)
    model = child(tree, "model")
    if model is None:
        return f"{name:<42} no 3D model", True, False
    mpath = model[1]
    offset = [float(v) for v in child(child(model, "offset"), "xyz")[1:4]]
    rot = [float(v) for v in child(child(model, "rotate"), "xyz")[1:4]]
    fname = os.path.basename(mpath)
    notes = []

    if fname.lower().endswith(".wrl"):
        step = fname[:-4] + ".step"
        if not os.path.exists(os.path.join(lib.shapes, step)):
            notes.append("no .step, kept .wrl")
        else:
            w, s = lib.bbox(fname), lib.bbox(step)
            if max(abs((w[i + 1] - w[i]) - (s[i + 1] - s[i])) for i in (0, 2, 4)) > 0.15:
                notes.append("STEP and WRL differ in size, check by render")
            d = rotate(tuple((w[i] + w[i + 1]) / 2 - (s[i] + s[i + 1]) / 2 for i in (0, 2, 4)), rot)
            offset = [offset[i] + d[i] for i in range(3)]
            mpath, fname = mpath[:-4] + ".step", step
            notes.append("switched to .step")
    if name in lib.offsets:
        if any(abs(a - b) > 1e-4 for a, b in zip(offset, lib.offsets[name])):
            notes.append("offset from model_offsets.json")
        offset = [float(v) for v in lib.offsets[name]]
    if not os.path.exists(os.path.join(lib.shapes, fname)):
        return f"{name:<42} MISMATCH model file missing: {fname}", False, False

    box = placed_box(lib.bbox(fname), rot, offset)
    fbox, pth = footprint_box(tree)
    mfp = (box[0], box[1], -box[3], -box[2])      # model y is up, footprint y is down
    problems = []
    if fbox:
        off = max(abs((mfp[0] + mfp[1]) - (fbox[0] + fbox[1])) / 2, abs((mfp[2] + mfp[3]) - (fbox[2] + fbox[3])) / 2)
        if off > CENTRE_TOL:
            problems.append(f"centre {off:.2f} mm off the footprint")
    else:
        off = 0.0
    low = -LEG_DEPTH if pth else -SEAT_TOL
    if not low <= box[4] <= SEAT_TOL:
        problems.append(f"underside at z = {box[4]:+.2f} mm")
    if rot[0] or rot[1]:
        notes.append("x/y rotation: check by render")

    # Leave the file alone when it already says the same thing: KiCad reformats,
    # reorders and re-UUIDs on save, so comparing text would rewrite every footprint
    # on every run. The body outline is recognised by layer: every rectangle on F.Fab
    # is ours (EasyEDA footprints have no fab layer).
    old_fabs = [g for g in children(tree, "fp_rect") if (child(g, "layer") or [0, ""])[1] == "F.Fab"]
    old_model = [float(v) for v in child(child(model, "offset"), "xyz")[1:4]]
    same_model = model[1] == mpath and all(abs(a - b) < 1e-4 for a, b in zip(old_model, offset))
    if problems:
        same_fab = not old_fabs
    else:
        same_fab = len(old_fabs) == 1 and all(
            abs(float(a) - b) < 2e-3
            for a, b in zip(child(old_fabs[0], "start")[1:3] + child(old_fabs[0], "end")[1:3],
                            (mfp[0], mfp[2], mfp[1], mfp[3])))
    unchanged = same_model and same_fab

    start = re.search(r"^\t\(model ", text, re.M).start() + 1
    text = text[:start] + model_text(mpath, offset, rot) + text[block_end(text, start):]
    for m in reversed(list(re.finditer(r"^\t\(fp_rect\b", text, re.M))):   # drop previous outlines
        end = block_end(text, m.start() + 1)
        if '(layer "F.Fab")' in text[m.start():end]:
            text = text[:m.start()] + text[end:].lstrip("\n")
    if not problems:
        at = re.search(r"^\t\(pad ", text, re.M) or re.search(r"^\t\(model ", text, re.M)
        text = text[:at.start()] + fab_text(name, mfp) + text[at.start():]
    changed = not unchanged and text != original
    if changed:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    line = (f"{name:<42} body x {mfp[0]:6.2f}..{mfp[1]:5.2f} y {mfp[2]:6.2f}..{mfp[3]:5.2f} "
            f"z {box[4]:5.2f}..{box[5]:4.2f}  centre off {off:.2f}  "
            f"offset ({offset[0]:g} {offset[1]:g} {offset[2]:g})")
    if problems:
        line += "  MISMATCH: " + "; ".join(problems)
    if notes:
        line += "  (" + "; ".join(notes) + ")"
    return line, not problems, changed


def rebuild_courtyards(lib, names):
    if not names:
        return
    py = os.path.join(os.path.dirname(kicad_cli()), "python.exe")
    if not os.path.exists(py):
        print("warning: KiCad's Python not found; courtyards not rebuilt for", ", ".join(names))
        return
    res = subprocess.run([py, "-I", "-u", os.path.join(ROOT, "scripts", "fix_footprints.py"), lib.pretty, *names],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    for ln in (res.stdout + res.stderr).splitlines():
        if ln.strip() and "memory leak" not in ln:
            print("  " + ln)


def run(lib_dir, names=None, courtyards=True):
    """Process footprints. Returns (failed names, changed names)."""
    lib = Lib(lib_dir)
    failed, changed = [], []
    for name in names or lib.names():
        line, ok, did = process(lib, name)
        print(line)
        if not ok:
            failed.append(name)
        if did:
            changed.append(name)
    lib.save()
    if changed:
        res = subprocess.run([kicad_cli(), "fp", "upgrade", "--force", lib.pretty], capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(f"error: footprint library no longer loads:\n{res.stdout}{res.stderr}")
    used = set()
    for name in lib.names():
        with open(os.path.join(lib.pretty, name + ".kicad_mod"), encoding="utf-8") as fh:
            used |= {os.path.basename(m) for m in re.findall(r'\(model "([^"]+)"', fh.read())}
    for f in sorted(os.listdir(lib.shapes)):
        if f.lower().endswith(".wrl") and f not in used and os.path.exists(os.path.join(lib.shapes, f[:-4] + ".step")):
            os.remove(os.path.join(lib.shapes, f))
            print(f"removed {f} (footprints use the .step)")
    if courtyards:
        rebuild_courtyards(lib, [n for n in changed if n not in failed])
    return failed, changed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="footprint names (default: all)")
    ap.add_argument("--lib-dir", default=os.path.join(ROOT, "lib"))
    ap.add_argument("--set", nargs=4, metavar=("FOOTPRINT", "X", "Y", "Z"),
                    help="record a model offset (mm) in model_offsets.json and apply it")
    ap.add_argument("--nudge", nargs=4, metavar=("FOOTPRINT", "DX", "DY", "DZ"),
                    help="like --set, but added to the footprint's current offset")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    names = args.names
    if args.set or args.nudge:
        lib = Lib(args.lib_dir)
        name, *xyz = args.set or args.nudge
        if name not in lib.names():
            sys.exit(f"error: no footprint named {name}")
        xyz = [float(v) for v in xyz]
        if args.nudge:
            with open(os.path.join(lib.pretty, name + ".kicad_mod"), encoding="utf-8") as f:
                model = child(parse(f.read()), "model")
            if model is None or not model[1].lower().endswith(".step"):
                sys.exit(f"error: {name} is not on a .step model yet; run fix_models.py once first")
            xyz = [round(float(c) + d, 4) for c, d in zip(child(child(model, "offset"), "xyz")[1:4], xyz)]
        lib.offsets[name] = xyz
        with open(lib.offsets_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(lib.offsets, f, indent=1, sort_keys=True)
            f.write("\n")
        names = [name]
    failed, _ = run(args.lib_dir, names)
    if failed:
        print("MISMATCH in:", ", ".join(failed),
              "- fix with --nudge <footprint> DX DY DZ (or --set), then look at a render")
        sys.exit(1)


if __name__ == "__main__":
    main()

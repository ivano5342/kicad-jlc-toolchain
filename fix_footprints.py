"""Rebuild the courtyard of imported footprints as one closed rectangle.

EasyEDA-converted footprints often have courtyards that are duplicated, open, or
only cover the body, not the pads (DRC: malformed_courtyard, or overlaps missed).
This replaces all F.CrtYd/B.CrtYd items with a rectangle around the pads and the
F.Fab body outline, plus a 0.25 mm margin (IPC-7351 nominal), on a 0.01 mm grid.
It also removes silkscreen that cannot be printed or would fail DRC: dots and outline
segments on pads, and all silkscreen of chip parts and the USB-C receptacle (NO_SILK).

The F.Fab outline comes from scripts/fix_models.py, which draws the 3D model's
bounding box there (EasyEDA footprints have no fab layer of their own). Silk is
deliberately not used: it is often only a partial outline or a polarity mark. Run
fix_models.py first, or the courtyard covers the pads only and can stop short of a
connector body.

Run with KiCad's Python (called automatically by add_part.py and fix_models.py):
    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/fix_footprints.py <lib.pretty> <name> [...]
"""
import math
import os
import re
import sys
import zlib

import pcbnew

MARGIN = pcbnew.FromMM(0.25)
GRID = pcbnew.FromMM(0.01)
WIDTH = pcbnew.FromMM(0.05)
BODY_LAYERS = {pcbnew.F_Fab, pcbnew.B_Fab}
NO_SILK = re.compile(r"^[RCLF]\d{4}$|^USB-C_")     # footprints that keep no silkscreen


def snap_out(v, up):
    return (math.ceil if up else math.floor)(v / GRID) * GRID


def fix(lib, name):
    # Fresh plugin per footprint: a reused one (or pcbnew.FootprintLoad) starts
    # returning untyped SwigPyObjects after a save.
    io = pcbnew.PCB_IO_KICAD_SEXPR()
    # Loading gives every item a fresh UUID, so without a seed each run rewrites the
    # whole file. Seeded by name, a re-run on an unchanged footprint is a no-op.
    pcbnew.KIID.SeedGenerator(zlib.crc32(name.encode()))
    fp = io.FootprintLoad(lib, name)
    if fp is None:
        print(f"{name}: not found in {lib}")
        return False

    # Plain-int extents: reassigning BOX2I.Merge()'s returned reference leaves a
    # dangling SWIG proxy and garbage coordinates.
    xs, ys = [], []
    boxes = [p.GetBoundingBox() for p in fp.Pads()]
    boxes += [g.GetBoundingBox() for g in fp.GraphicalItems()
              if g.Type() == pcbnew.PCB_SHAPE_T and g.GetLayer() in BODY_LAYERS]  # no text
    for bb in boxes:
        xs += [bb.GetLeft(), bb.GetRight()]
        ys += [bb.GetTop(), bb.GetBottom()]
    if not xs:
        print(f"{name}: no pads or body, left alone")
        return False

    # EasyEDA puts the first imported part's description on the footprint (R0402 ended
    # up saying "5.1KΩ ±1%" on every resistor). One footprint serves many parts, so
    # describe the land pattern only; part details live on the symbol and parts.csv.
    fp.SetLibDescription(f"{name}, {len(fp.Pads())} pads (EasyEDA land pattern)")

    # Delete(), not Remove(): see "SWIG pcbnew rules" in README.md.
    old = [g for g in fp.GraphicalItems() if g.GetLayer() in (pcbnew.F_CrtYd, pcbnew.B_CrtYd)]
    for g in old:
        fp.Delete(g)

    # EasyEDA drops tiny pin-1 circles (r ~0.03 mm) onto pads: unprintable at JLC's
    # 0.15 mm silk minimum and flagged by DRC as silk_over_copper. Remove silk
    # circles that overlap a pad.
    pad_ext = [(b.GetLeft(), b.GetTop(), b.GetRight(), b.GetBottom())
               for b in (p.GetBoundingBox() for p in fp.Pads())]

    def overlaps_pad(g):
        b = g.GetBoundingBox()
        l, t, r, btm = b.GetLeft(), b.GetTop(), b.GetRight(), b.GetBottom()
        return any(l <= pr and r >= pl and t <= pb and btm >= pt for pl, pt, pr, pb in pad_ext)

    # The same goes for outline segments that cross a pad (GH connector tabs). Chip
    # parts and the USB-C receptacle get no silkscreen at all: chip parts sit 0.2 mm
    # apart, where their outlines overlap each other (silk_overlap), and the
    # receptacle's outline lies beyond the board edge it overhangs.
    bare = bool(NO_SILK.match(name))
    dots = [g for g in fp.GraphicalItems()
            if g.Type() == pcbnew.PCB_SHAPE_T and g.GetLayer() in (pcbnew.F_SilkS, pcbnew.B_SilkS)
            and (bare or (g.GetShape() in (pcbnew.SHAPE_T_CIRCLE, pcbnew.SHAPE_T_SEGMENT) and overlaps_pad(g)))]
    for g in dots:
        fp.Delete(g)

    # Footprint graphics are stored relative to the footprint origin; FootprintLoad
    # returns it at (0, 0) with no rotation, so board and local coords match.
    x0 = snap_out(min(xs) - MARGIN, False)
    y0 = snap_out(min(ys) - MARGIN, False)
    x1 = snap_out(max(xs) + MARGIN, True)
    y1 = snap_out(max(ys) + MARGIN, True)
    rect = pcbnew.PCB_SHAPE(fp)
    rect.SetShape(pcbnew.SHAPE_T_RECT)
    rect.SetStart(pcbnew.VECTOR2I(int(x0), int(y0)))
    rect.SetEnd(pcbnew.VECTOR2I(int(x1), int(y1)))
    rect.SetLayer(pcbnew.F_CrtYd)
    rect.SetWidth(WIDTH)
    fp.Add(rect)

    n_old, n_dots = len(old), len(dots)   # counted before the save, while still valid
    io.FootprintSave(lib, fp)
    # The SWIG writer uses CRLF on Windows; the repo stores KiCad files as LF.
    path = os.path.join(lib, name + ".kicad_mod")
    with open(path, "rb") as f:
        data = f.read()
    with open(path, "wb") as f:
        f.write(data.replace(b"\r\n", b"\n"))
    print(f"{name}: courtyard {pcbnew.ToMM(x1 - x0):.2f} x {pcbnew.ToMM(y1 - y0):.2f} mm "
          f"(replaced {n_old} item(s)); removed {n_dots} silk item(s)")
    return True


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    lib, names = sys.argv[1], sys.argv[2:]
    if len(names) == 1:
        sys.exit(0 if fix(lib, names[0]) else 1)
    # KiCad's SWIG footprint I/O goes bad after a few load/save cycles in one
    # process, so handle each footprint in its own process.
    import subprocess
    rcs = [subprocess.run([sys.executable, "-I", "-u", __file__, lib, n]).returncode for n in names]
    sys.exit(0 if not any(rcs) else 1)

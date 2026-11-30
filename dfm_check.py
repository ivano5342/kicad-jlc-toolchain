"""DFM facts that DRC does not report, for the JLCPCB review (stage 5).

    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/dfm_check.py <board.kicad_pcb> [out.json]

Read-only. Prints one section per check and writes the same data to
reports/<board>-dfm.json. It reports facts and marks the ones outside the limits
below with "!!"; the triage (must fix or intentional) is done by a person.
Coordinates are mm from the top-left corner of the board outline.

Checks:
  board      outline size, Edge.Cuts arcs (inner-corner radii), copper layer count
  parts      side and type of every footprint; through-hole parts; parts not in the CPL
  drills     every drill size with its count; slots; PTH annular ring (JLC 0.15, 0.20 rec.)
  tracks     narrowest track per layer; via sizes
  via-in-pad vias whose hole lies inside an SMD pad, and vias whose hole edge is
             closer than VIA_PAD_GAP to an SMD pad of the same net (solder can wick
             into an untented via)
  mask       smallest gap between two pads of one footprint, less both mask
             expansions: the solder-mask dam (JLC 0.10)
  edge       SMD pads closer than EDGE_PAD to the outline; courtyards crossing it
  holes      copper and courtyards within HEAD_R of an unplated mounting hole
  balance    small two-pad parts whose pads connect to very different track widths
"""
import json
import math
import os
import sys
from collections import Counter, defaultdict

import pcbnew

MM = 1e6
RING_MIN, RING_REC = 0.15, 0.20
DAM_MIN = 0.10
VIA_PAD_GAP = 0.20      # via hole edge to an SMD pad of the same net
EDGE_PAD = 1.0          # SMD pad to board edge worth a look (depanel / handling)
HEAD_R = 3.0            # M3 pan head is 5.5 to 6.0 mm across
SMALL_PART = 2.0        # two-pad parts up to this pad pitch get the balance check
ARC_MIN_R = 0.5         # 1.0 mm router bit


def mm(v):
    return round(v / MM, 3)


def main():
    path = sys.argv[1]
    b = pcbnew.LoadBoard(path)
    name = os.path.splitext(os.path.basename(path))[0]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(root, "reports", name + "-dfm.json")
    outline = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(outline, False)
    bb = outline.BBox()          # centre line of Edge.Cuts, without the line width
    ox, oy = bb.GetX(), bb.GetY()

    def xy(p):
        return (mm(p.x - ox), mm(p.y - oy))

    rep = {}
    flags = []

    def flag(msg):
        flags.append(msg)
        print("  !! " + msg)

    # ---- board
    print("== board")
    arcs = []
    for d in b.GetDrawings():
        if d.GetLayer() == pcbnew.Edge_Cuts and d.GetClass() == "PCB_SHAPE" and d.GetShape() == pcbnew.SHAPE_T_ARC:
            arcs.append(mm(d.GetRadius()))
    rep["board"] = {"size": [mm(bb.GetWidth()), mm(bb.GetHeight())], "layers": b.GetCopperLayerCount(),
                    "edge_arc_radii": dict(Counter(arcs))}
    print(f"  {mm(bb.GetWidth())} x {mm(bb.GetHeight())} mm, {b.GetCopperLayerCount()} copper layers")
    print(f"  Edge.Cuts arc radii: {dict(Counter(arcs))}")
    if arcs and min(arcs) < ARC_MIN_R:
        flag(f"outline arc radius {min(arcs)} < {ARC_MIN_R}")
    ds = b.GetDesignSettings()
    mask_exp = ds.m_SolderMaskExpansion / MM
    print(f"  mask expansion {mask_exp}, min mask web {ds.m_SolderMaskMinWidth / MM}")

    # ---- parts
    print("== parts")
    fps = list(b.GetFootprints())
    side = Counter("bottom" if f.IsFlipped() else "top" for f in fps)
    th, nopos, bottom = [], [], []
    for f in fps:
        ref = f.GetReference()
        if f.IsFlipped():
            bottom.append(ref)
        if any(p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH for p in f.Pads()):
            th.append(ref)
        if f.GetAttributes() & pcbnew.FP_EXCLUDE_FROM_POS_FILES:
            nopos.append(ref)
    rep["parts"] = {"count": len(fps), "side": dict(side), "bottom": sorted(bottom),
                    "with_plated_holes": sorted(th), "not_in_cpl": sorted(nopos)}
    print(f"  {len(fps)} footprints: {dict(side)}")
    print(f"  with plated holes: {sorted(th)}")
    print(f"  excluded from CPL: {sorted(nopos)}")
    if bottom:
        flag(f"bottom-side parts (two-sided assembly): {sorted(bottom)}")

    # ---- drills
    print("== drills")
    drills = Counter()
    rings = []
    pads = []
    for f in fps:
        for p in f.Pads():
            pads.append((f, p))
            if not p.HasHole():
                continue
            dsz = p.GetDrillSize()
            kind = "PTH" if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH else "NPTH"
            key = (kind, mm(dsz.x), mm(dsz.y))
            drills[key] += 1
            if kind == "PTH":
                sz = p.GetSize(pcbnew.F_Cu)
                ring = min((sz.x - dsz.x) / 2, (sz.y - dsz.y) / 2) / MM
                rings.append((round(ring, 3), f.GetReference(), p.GetNumber()))
    vias = [t for t in b.GetTracks() if t.GetClass() == "PCB_VIA"]
    via_sizes = Counter((mm(v.GetWidth(pcbnew.F_Cu)), mm(v.GetDrill())) for v in vias)
    for (kind, dx, dy), n in sorted(drills.items()):
        print(f"  {kind} {dx}" + (f" x {dy} slot" if dx != dy else "") + f": {n}")
    for (w, d), n in sorted(via_sizes.items()):
        print(f"  via {d} drill / {w} pad: {n}  (ring {round((w - d) / 2, 3)})")
    rings.sort()
    rep["drills"] = {"pads": [[k, dx, dy, n] for (k, dx, dy), n in sorted(drills.items())],
                     "vias": [[d, w, n] for (w, d), n in sorted(via_sizes.items())],
                     "min_pth_rings": rings[:10]}
    if rings:
        print(f"  smallest PTH annular rings: {rings[:6]}")
        for r, ref, num in rings:
            if r < RING_MIN:
                flag(f"PTH ring {r} < {RING_MIN} on {ref}.{num}")
        low = sorted({ref for r, ref, _ in rings if RING_MIN <= r < RING_REC})
        if low:
            print(f"  ring between {RING_MIN} and {RING_REC} (allowed, below recommended): {low}")

    # ---- tracks
    print("== tracks")
    wmin = {}
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            continue
        ln = b.GetLayerName(t.GetLayer())
        w = mm(t.GetWidth())
        if ln not in wmin or w < wmin[ln][0]:
            wmin[ln] = (w, t.GetNetname(), xy(t.GetStart()))
    for ln, v in sorted(wmin.items()):
        print(f"  {ln}: narrowest {v[0]} ({v[1]} at {v[2]})")
    rep["tracks"] = {k: list(v) for k, v in wmin.items()}

    # ---- via in pad / via near pad
    print("== via-in-pad")
    smd = [(f, p) for f, p in pads if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
    inpad, near = [], []
    for v in vias:
        pos = v.GetPosition()
        r = v.GetDrill() / 2
        top = v.TopLayer() == pcbnew.F_Cu
        bot = v.BottomLayer() == pcbnew.B_Cu
        for f, p in smd:
            on_top = p.IsOnLayer(pcbnew.F_Cu)
            if (on_top and not top) or (not on_top and not bot):
                continue
            pb = p.GetBoundingBox()
            if abs(pos.x - pb.Centre().x) > pb.GetWidth() / 2 + MM or abs(pos.y - pb.Centre().y) > pb.GetHeight() / 2 + MM:
                continue
            lay = pcbnew.F_Cu if on_top else pcbnew.B_Cu
            poly = p.GetEffectivePolygon(lay, pcbnew.ERROR_INSIDE)
            dist = 0 if poly.Contains(pcbnew.VECTOR2I(pos.x, pos.y)) else poly.Outline(0).Distance(pcbnew.VECTOR2I(pos.x, pos.y))
            sz = p.GetSize(lay)
            rec = {"ref": f.GetReference(), "pad": p.GetNumber(), "net": v.GetNetname(), "at": xy(pos),
                   "pad_size": [mm(sz.x), mm(sz.y)], "same_net": p.GetNetCode() == v.GetNetCode()}
            if dist == 0:
                inpad.append(rec)
            elif rec["same_net"] and dist / MM - r / MM < VIA_PAD_GAP:
                rec["hole_to_pad"] = round(dist / MM - r / MM, 3)
                near.append(rec)
    by = defaultdict(list)
    for r_ in inpad:
        by[(r_["ref"], r_["pad"], tuple(r_["pad_size"]), r_["net"])].append(r_["at"])
    for (ref, pad, size, net), at in sorted(by.items()):
        print(f"  in pad: {ref}.{pad} {size[0]} x {size[1]} {net}: {len(at)} via(s)")
    near.sort(key=lambda r_: r_["hole_to_pad"])
    print(f"  hole edge within {VIA_PAD_GAP} of a same-net SMD pad: {len(near)}")
    for r_ in near[:25]:
        print(f"    {r_['ref']}.{r_['pad']} {r_['net']} gap {r_['hole_to_pad']} at {r_['at']}")
    rep["via_in_pad"] = inpad
    rep["via_near_pad"] = near
    tent = [(v.IsTented(pcbnew.F_Mask), v.IsTented(pcbnew.B_Mask)) for v in vias]
    print(f"  vias tented (front, back): {dict(Counter(tent))}")
    rep["via_tenting"] = {str(k): n for k, n in Counter(tent).items()}

    # ---- mask dam inside footprints
    print("== mask dam (pads of one footprint)")
    dams = []
    for f in fps:
        ps = [p for p in f.Pads() if p.IsOnLayer(pcbnew.F_Mask) or p.IsOnLayer(pcbnew.B_Mask)]
        best = None
        for i in range(len(ps)):
            bi = ps[i].GetBoundingBox()
            for j in range(i + 1, len(ps)):
                if ps[i].GetNetCode() == ps[j].GetNetCode():
                    continue
                bj = ps[j].GetBoundingBox()
                gx = max(bi.GetLeft() - bj.GetRight(), bj.GetLeft() - bi.GetRight())
                gy = max(bi.GetTop() - bj.GetBottom(), bj.GetTop() - bi.GetBottom())
                gap = max(gx, gy) if (gx < 0 or gy < 0) else math.hypot(gx, gy)
                if best is None or gap < best[0]:
                    best = (gap, ps[i].GetNumber(), ps[j].GetNumber())
        if best:
            dam = round(best[0] / MM - 2 * mask_exp, 3)
            dams.append((dam, f.GetReference(), str(f.GetFPID().GetLibItemName()), best[1], best[2]))
    dams.sort()
    seen = set()
    for dam, ref, fpn, a, c in dams:
        if fpn in seen:
            continue
        seen.add(fpn)
        if dam < 0.25:
            print(f"  {dam}  {fpn} ({ref} pads {a}/{c})")
        if dam < DAM_MIN:
            flag(f"mask dam {dam} < {DAM_MIN} in {fpn} ({ref})")
    rep["mask_dams"] = [list(d) for d in dams if d[0] < 0.25]

    # ---- edge
    print("== edge")
    edge_pads = []
    for f, p in smd:
        c = p.GetPosition()
        pt = pcbnew.VECTOR2I(c.x, c.y)
        d = min([outline.Outline(0).Distance(pt, True)]
                + [outline.Hole(0, h).Distance(pt, True) for h in range(outline.HoleCount(0))])
        sz = p.GetSize(pcbnew.F_Cu)
        d = d / MM - min(sz.x, sz.y) / 2 / MM
        if d < EDGE_PAD:
            edge_pads.append((round(d, 2), f.GetReference()))
    worst = {}
    for d, ref in edge_pads:
        worst[ref] = min(d, worst.get(ref, 99))
    print(f"  parts with an SMD pad within about {EDGE_PAD} of the outline: {sorted(worst.items(), key=lambda kv: kv[1])}")
    over = []
    for f in fps:
        cy = f.GetCourtyard(pcbnew.B_CrtYd if f.IsFlipped() else pcbnew.F_CrtYd)
        if cy.OutlineCount() == 0:
            continue
        cb = cy.BBox()
        o = [mm(bb.GetLeft() - cb.GetLeft()), mm(bb.GetTop() - cb.GetTop()),
             mm(cb.GetRight() - bb.GetRight()), mm(cb.GetBottom() - bb.GetBottom())]
        if max(o) > 0:
            over.append((f.GetReference(), dict(zip(("left", "top", "right", "bottom"), o))))
    for ref, o in over:
        print(f"  courtyard beyond the outline: {ref} " + ", ".join(f"{k} {v}" for k, v in o.items() if v > 0))
    rep["edge"] = {"pads_near_edge": worst, "courtyard_overhang": over}

    # ---- mounting holes
    print("== mounting holes")
    holes = [(f, p) for f, p in pads if p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH and p.GetDrillSize().x >= 2.5 * MM]
    hrep = []
    for f, p in holes:
        c = p.GetPosition()
        hits = set()
        for g in fps:
            if g is f:
                continue
            cy = g.GetCourtyard(pcbnew.F_CrtYd)
            if cy.OutlineCount() and (cy.Contains(pcbnew.VECTOR2I(c.x, c.y)) or cy.Outline(0).Distance(pcbnew.VECTOR2I(c.x, c.y)) < HEAD_R * MM):
                hits.add(g.GetReference())
        cu = set()
        for t in b.GetTracks():
            if t.GetClass() == "PCB_VIA":
                if math.hypot(t.GetPosition().x - c.x, t.GetPosition().y - c.y) < HEAD_R * MM + t.GetWidth(pcbnew.F_Cu) / 2:
                    cu.add("via " + t.GetNetname())
            elif t.GetLayer() in (pcbnew.F_Cu, pcbnew.B_Cu):
                seg = pcbnew.SEG(t.GetStart(), t.GetEnd())
                if seg.Distance(pcbnew.VECTOR2I(c.x, c.y)) < HEAD_R * MM + t.GetWidth() / 2:
                    cu.add(b.GetLayerName(t.GetLayer()) + " " + t.GetNetname())
        hrep.append({"ref": f.GetReference(), "at": xy(c), "drill": mm(p.GetDrillSize().x),
                     "courtyards": sorted(hits), "outer_copper": sorted(cu)})
        print(f"  {f.GetReference()} at {xy(c)} drill {mm(p.GetDrillSize().x)}: courtyards within {HEAD_R}: {sorted(hits)}; outer copper: {sorted(cu)}")
    rep["mounting_holes"] = hrep

    # ---- thermal balance of small two-pad parts
    print("== balance (small two-pad parts)")
    ends = defaultdict(list)   # (layer, x, y) -> widths
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            continue
        for e in (t.GetStart(), t.GetEnd()):
            ends[t.GetLayer()].append((e.x, e.y, t.GetWidth(), t.GetNetCode()))
    bal = []
    for f in fps:
        ps = [p for p in f.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
        if len(ps) != 2:
            continue
        a, c = ps
        if math.hypot(a.GetPosition().x - c.GetPosition().x, a.GetPosition().y - c.GetPosition().y) > SMALL_PART * MM:
            continue
        lay = pcbnew.B_Cu if f.IsFlipped() else pcbnew.F_Cu
        tot = []
        for p in ps:
            pb = p.GetBoundingBox()
            w = sum(wd for (x, y, wd, nc) in ends[lay] if nc == p.GetNetCode() and pb.Contains(pcbnew.VECTOR2I(x, y)))
            tot.append(w / MM)
        if max(tot) >= 1.0 and max(tot) > 3 * max(min(tot), 0.2):
            bal.append((f.GetReference(), round(tot[0], 2), round(tot[1], 2)))
    print(f"  copper width entering pad 1 / pad 2, where one side has 3x the other and 1 mm or more: {bal}")
    rep["balance"] = bal

    rep["flags"] = flags
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=1)
    print(f"== {len(flags)} flag(s); report: {out_path}")


if __name__ == "__main__":
    main()

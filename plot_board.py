"""Render a board region to a PNG, for looking at placement and routing (KiCad's Python).

    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/plot_board.py <board.kicad_pcb> <out.png>
        [--box X0 Y0 X1 Y1] [--scale PX_PER_MM] [--layers F.Cu,B.Cu,...] [--origin X Y]
        [--labels] [--nets] [--no-fill]

Draws the outline, zone fills, tracks, vias and pads of the given copper layers (default
all), F.Cu last. --box is in mm relative to --origin (default 100 100, the corner used
by the placement scripts). --labels writes each pad's "REF.PAD", --nets its net name.
A viewing aid only: kicad-cli DRC is the judge of the copper.
"""
import argparse
import sys

import pcbnew
from PIL import Image, ImageDraw, ImageFont

T = pcbnew.ToMM
COLORS = {"F.Cu": (200, 52, 52), "B.Cu": (60, 110, 220), "In1.Cu": (60, 160, 60), "In2.Cu": (190, 150, 40)}


def rings(poly):
    out = []
    for i in range(poly.OutlineCount()):
        o = poly.Outline(i)
        outer = [(T(o.CPoint(k).x), T(o.CPoint(k).y)) for k in range(o.PointCount())]
        holes = []
        for h in range(poly.HoleCount(i)):
            hc = poly.Hole(i, h)
            holes.append([(T(hc.CPoint(k).x), T(hc.CPoint(k).y)) for k in range(hc.PointCount())])
        out.append((outer, holes))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("out")
    ap.add_argument("--box", nargs=4, type=float)
    ap.add_argument("--scale", type=float, default=20.0)
    ap.add_argument("--layers")
    ap.add_argument("--origin", nargs=2, type=float, default=[100.0, 100.0])
    ap.add_argument("--labels", action="store_true")
    ap.add_argument("--nets", action="store_true")
    ap.add_argument("--no-fill", action="store_true")
    a = ap.parse_args()
    board = pcbnew.LoadBoard(a.board)
    ox, oy = a.origin
    if a.box:
        x0, y0, x1, y1 = a.box
    else:
        bb = board.GetBoardEdgesBoundingBox()
        x0, y0, x1, y1 = T(bb.GetLeft()) - ox - 1, T(bb.GetTop()) - oy - 1, T(bb.GetRight()) - ox + 1, T(bb.GetBottom()) - oy + 1
    s = a.scale
    W, H = int((x1 - x0) * s), int((y1 - y0) * s)
    if W * H > 60_000_000:
        sys.exit("error: image too large; lower --scale or give a --box")

    def px(p):
        return ((p[0] - ox - x0) * s, (p[1] - oy - y0) * s)

    names = a.layers.split(",") if a.layers else [board.GetLayerName(l) for l in board.GetEnabledLayers().CuStack()]
    order = [n for n in names if n != "F.Cu"][::-1] + [n for n in names if n == "F.Cu"]
    img = Image.new("RGB", (W, H), (16, 16, 16))
    font = ImageFont.load_default()

    def blend(layer_img, alpha):
        nonlocal img
        img = Image.composite(layer_img, img, alpha)

    for name in order:
        lid = board.GetLayerID(name)
        if lid < 0:
            sys.exit(f"error: no layer {name}")
        col = COLORS.get(name, (150, 150, 150))
        lay = Image.new("RGB", (W, H), col)
        dim = Image.new("RGB", (W, H), tuple(c // 3 for c in col))
        m_fill, m_cu = Image.new("L", (W, H), 0), Image.new("L", (W, H), 0)
        df, dc = ImageDraw.Draw(m_fill), ImageDraw.Draw(m_cu)
        if not a.no_fill:
            for z in board.Zones():
                if z.GetIsRuleArea() or not z.IsOnLayer(lid):
                    continue
                for outer, holes in rings(z.GetFilledPolysList(lid)):
                    df.polygon([px(p) for p in outer], fill=150)
                    for h in holes:
                        df.polygon([px(p) for p in h], fill=0)
        for t in board.GetTracks():
            if t.GetClass() == "PCB_VIA":
                p = px((T(t.GetPosition().x), T(t.GetPosition().y)))
                r = T(t.GetWidth(pcbnew.F_Cu)) * s / 2
                dc.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=255)
            elif t.GetLayer() == lid:
                pts = [px((T(t.GetStart().x), T(t.GetStart().y))), px((T(t.GetEnd().x), T(t.GetEnd().y)))]
                if t.GetClass() == "PCB_ARC":
                    pts.insert(1, px((T(t.GetMid().x), T(t.GetMid().y))))
                w = max(1, int(round(T(t.GetWidth()) * s)))
                dc.line(pts, fill=255, width=w)
                for p in (pts[0], pts[-1]):
                    dc.ellipse([p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2], fill=255)
        for fp in board.GetFootprints():
            for pad in fp.Pads():
                if not pad.IsOnLayer(lid):
                    continue
                poly = pcbnew.SHAPE_POLY_SET()
                pad.TransformShapeToPolygon(poly, lid, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
                for outer, _ in rings(poly):
                    dc.polygon([px(p) for p in outer], fill=255)
        blend(dim, m_fill)
        blend(lay, m_cu)
    d = ImageDraw.Draw(img)
    for t in board.GetTracks():        # via and pad holes
        if t.GetClass() == "PCB_VIA":
            p = px((T(t.GetPosition().x), T(t.GetPosition().y)))
            r = T(t.GetDrillValue()) * s / 2
            d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=(16, 16, 16))
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            p = px((T(pad.GetPosition().x), T(pad.GetPosition().y)))
            if pad.GetDrillSize().x > 0:
                r = T(pad.GetDrillSize().x) * s / 2
                d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=(16, 16, 16))
            text = []
            if a.labels:
                text.append(f"{fp.GetReference()}.{pad.GetNumber()}")
            if a.nets and pad.GetNetname():
                text.append(pad.GetNetname().split("/")[-1])
            if text and 0 <= p[0] < W and 0 <= p[1] < H:
                d.text((p[0] - 12, p[1] - 5 * len(text)), "\n".join(text), fill=(255, 255, 255), font=font)
    for dr in board.GetDrawings():     # outline
        if dr.GetLayer() != pcbnew.Edge_Cuts:
            continue
        if dr.GetShape() == pcbnew.SHAPE_T_ARC:
            pts = [px((T(v.x), T(v.y))) for v in (dr.GetStart(), dr.GetArcMid(), dr.GetEnd())]
        elif dr.GetShape() == pcbnew.SHAPE_T_RECT:   # the outline sync_pcb.py draws
            c0, c1 = dr.GetStart(), dr.GetEnd()
            pts = [px((T(cx), T(cy))) for cx, cy in ((c0.x, c0.y), (c1.x, c0.y), (c1.x, c1.y), (c0.x, c1.y), (c0.x, c0.y))]
        else:
            pts = [px((T(v.x), T(v.y))) for v in (dr.GetStart(), dr.GetEnd())]
        d.line(pts, fill=(230, 230, 60), width=2)
    for z in list(board.Zones()) + [z for fp in board.GetFootprints() for z in fp.Zones()]:
        if z.GetIsRuleArea():          # keep-outs, dashed-looking thin outline
            o = z.Outline().Outline(0)
            pts = [px((T(o.CPoint(k).x), T(o.CPoint(k).y))) for k in range(o.PointCount())]
            d.line(pts + pts[:1], fill=(200, 80, 200), width=1)
    step = 1 if s >= 15 else 5          # mm ticks along the top and left
    for k in range(int(x0), int(x1) + 1, step):
        d.text(((k - x0) * s + 2, 1), str(k), fill=(140, 140, 140), font=font)
        d.line([((k - x0) * s, 0), ((k - x0) * s, 6)], fill=(140, 140, 140))
    for k in range(int(y0), int(y1) + 1, step):
        d.text((1, (k - y0) * s + 2), str(k), fill=(140, 140, 140), font=font)
        d.line([(0, (k - y0) * s), (6, (k - y0) * s)], fill=(140, 140, 140))
    img.save(a.out)
    print(f"{a.out}: {W} x {H} px, box {x0:g} {y0:g} {x1:g} {y1:g} mm")


if __name__ == "__main__":
    main()

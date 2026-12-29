"""General grid router for KiCad boards (KiCad's Python, board closed).

    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/route.py <board.kicad_pcb> [--config cfg.json]
        [--clear] [--report out.json]

Routes every unrouted connection of a placed board and saves it in place. Existing
tracks and vias are kept as fixed copper (route the critical nets first, by hand or
with a dedicated script: RF feed, USB pair, regulator loops), unless --clear deletes
them first. kicad-cli DRC is the judge of the result: run scripts/drc.sh after.

Method
  * A grid of `grid` mm over the board outline (any shape, cut-outs included).
    Copper is rasterised from the real pad shapes, tracks and vias, inflated by
    clearance + half the new track's width + `slack` (an allowance for the path
    running between grid points).
  * Each net is grown as a tree: the pads (with any copper already joining them)
    form clusters; the nearest cluster is joined to the tree by A* (8 directions,
    no acute angles, costs for length, bends and vias, extra cost inside soft
    keep-outs) until all clusters are one.
  * Rip-up and reroute: when a connection is blocked, it is searched again with the
    copper this run has laid treated as costly instead of solid. The nets in the way
    are ripped up and queued again; each net may be ripped up, and may retry, at
    most `max_rips` times.
  * Plane nets (`planes`) are not routed: each SMD pad gets a stub to the nearest
    legal via site, and a zone over the whole board is added on the plane layer if
    the board has none for that net there. Zones are filled before saving.
  * Hard keep-outs: KiCad rule areas (no tracks / no vias, per layer), on the board
    or inside footprints (an RF module's antenna keep-out), and the board edge.
    Soft keep-outs: courtyards of footprints whose reference matches a pattern.
  * Design rules per net come from its netclass (track width, clearance, via size),
    read from the project file. Between two nets the larger clearance applies.
  * Fixed copper: pads, tracks, arcs (as short chords), vias, and the current fill of
    copper zones on the signal layers. Zones are refilled before routing, so the
    fill matches the board; a zone of another net is an obstacle, a zone of the
    same net joins the pads it touches (so they need no track). All zones are
    refilled before saving.
  * Pads the grid cannot reach (fine pitch: a 0.25 mm pad at 0.5 mm pitch leaves a
    free channel only ~0.05 mm wide, which a 0.1 mm grid hits only by luck) get an
    off-grid stub from the pad centre to the nearest free grid cell, checked against
    the exact copper geometry. Plane fan-out may put the via inside a large pad
    (an exposed pad), see via_in_pad_min.

Config (JSON; default <board>.route.json next to the board, all keys optional):
  {
    "grid": 0.1,                    # mm
    "clearance": 0.20,              # mm, a floor for every net; default none
    "clearance_margin": 0.05,       # added to each netclass clearance
    "edge_clearance": 0.40,         # copper to board edge
    "slack": 0.05,                  # see above; keep >= grid / 2
    "track_width": 0.20,            # a floor; default: the net's netclass width
    "widths": {"VBUS": 0.40},       # per net; below the netclass width is an error
    "via": {"diameter": 0.45, "drill": 0.25},   # a floor; default: the netclass via
    "via_in_pad_min": 1.5,          # vias allowed inside own SMD pads at least this
                                    # big on their short side (0 = never)
    "hole_clearance": 0.25,         # via hole to hole (JLC: 0.20)
    "signal_layers": ["F.Cu", "B.Cu"],
    "planes": {"GND": "In1.Cu"},    # net -> layer; those nets get vias, not tracks
    "pours": {"GND": ["F.Cu", "B.Cu"]},   # net -> layers: a board-sized pour added AFTER
                                    # routing (the net is still routed as tracks, so the
                                    # pour only adds copper). For 2-layer boards, where a
                                    # plane cannot share a signal layer. Pours are named
                                    # "<net> pour (route.py)"; --clear deletes those (and
                                    # only those) with the tracks.
    "stitch": {"GND": 3.0},         # net -> pitch, mm: stitching vias on that lattice,
                                    # after the zones are filled, wherever a via is legal
                                    # for the net and lies wholly inside its filled copper
                                    # on every layer it has a zone on (so >= 2 zone layers).
                                    # Copper on non-signal layers other than zones is not
                                    # checked (the router lays none there).
    "plane_stub_width": 0.30,
    "fanout_first": false,          # true: plane fan-out before the signals, so they
                                    # route around its vias (dense boards, where a
                                    # late fan-out finds no via site left)
    "order": ["/CC1"],              # routed first, in this order; the rest shortest first
    "skip": [],                     # nets left alone (routed by hand later)
    "soft_keepouts": [{"refs": "^J", "cost": 4, "vias": false}],
    "costs": {"via": 150, "bend45": 3, "bend90": 8, "ripup": 40},
    "max_rips": 3,
    "greed": 1.3                    # A* heuristic weight: 1 = shortest paths, higher = faster
  }
ROUTE_DEBUG=1 in the environment prints each net and search (window, time) to stderr.

Every net named in the config must exist on the board (KiCad names: "/NET" for
local labels on the root sheet, plain names for power rails).

Limits: no differential pairs, length matching or impedance control; one via type
(through); tracks run on the grid apart from pad-escape stubs and joins to existing
tracks. A copper pour of another net is a hard obstacle on its layer: route before
pouring signal layers, or expect vias around the pour.
"""
import argparse
import heapq
import json
import math
import os
import re
import sys
import time
import zlib

import numpy as np
import pcbnew

T, MM = pcbnew.ToMM, pcbnew.FromMM
POUR_NAME = "{net} pour (route.py)"   # zones the "pours" option adds; --clear deletes them
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
DEFAULTS = {
    "grid": 0.1, "clearance": None, "edge_clearance": 0.40, "slack": 0.05, "track_width": None,
    "widths": {}, "via": None, "hole_clearance": 0.25, "clearance_margin": 0.05, "via_in_pad_min": 1.5, "signal_layers": ["F.Cu", "B.Cu"],
    "planes": {}, "pours": {}, "stitch": {}, "plane_stub_width": 0.30, "fanout_first": False, "order": [], "skip": [], "soft_keepouts": [],
    "costs": {"via": 150, "bend45": 3, "bend90": 8, "ripup": 40}, "max_rips": 3, "greed": 1.3,
}


# ---- geometry on the grid -------------------------------------------------------------

def rings_of(poly):
    """SHAPE_POLY_SET -> list of closed rings (N x 2 arrays, mm), outlines and holes."""
    out = []
    for i in range(poly.OutlineCount()):
        for lc in [poly.Outline(i)] + [poly.Hole(i, h) for h in range(poly.HoleCount(i))]:
            pts = np.array([(T(lc.CPoint(k).x), T(lc.CPoint(k).y)) for k in range(lc.PointCount())])
            if len(pts) >= 3:
                out.append(pts)
    return out


def seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = np.clip(((px - ax) * dx + (py - ay) * dy) / L2, 0, 1) if L2 else 0
    return np.hypot(px - (ax + t * dx), py - (ay + t * dy))


def rings_edge_dist(px, py, rings):
    dist = np.full(np.broadcast(px, py).shape, np.inf)
    for pts in rings:
        for (ax, ay), (bx, by) in zip(pts, np.roll(pts, -1, axis=0)):
            dist = np.minimum(dist, seg_dist(px, py, ax, ay, bx, by))
    return dist


def point_seg(px, py, ax, ay, bx, by):
    """Distance from points (arrays) to segments (arrays), elementwise."""
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = np.clip(np.where(L2 > 0, ((px - ax) * dx + (py - ay) * dy) / np.where(L2 > 0, L2, 1), 0), 0, 1)
    return np.hypot(px - (ax + t * dx), py - (ay + t * dy))


def seg_segs(a, b, P, Q):
    """Distance from segment a-b to each segment P[k]-Q[k] (N x 2 arrays)."""
    (ax, ay), (bx, by) = a, b
    px, py, qx, qy = P[:, 0], P[:, 1], Q[:, 0], Q[:, 1]

    def orient(x1, y1, x2, y2, x3, y3):
        return np.sign((x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1))

    o1, o2 = orient(ax, ay, bx, by, px, py), orient(ax, ay, bx, by, qx, qy)
    o3, o4 = orient(px, py, qx, qy, ax, ay), orient(px, py, qx, qy, bx, by)
    cross = (o1 * o2 < 0) & (o3 * o4 < 0)
    d = np.minimum.reduce([point_seg(ax, ay, px, py, qx, qy), point_seg(bx, by, px, py, qx, qy),
                           point_seg(px, py, ax, ay, bx, by), point_seg(qx, qy, ax, ay, bx, by)])
    return np.where(cross, 0.0, d)


def inside_rings(x, y, rings):
    inside = False
    for pts in rings:
        for (ax, ay), (bx, by) in zip(pts, np.roll(pts, -1, axis=0)):
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                inside = not inside
    return inside


def item_seg_dist(it, a, b):
    """Distance from segment a-b (centre line) to the item's copper edge (0 if inside)."""
    kind = it.shape[0]
    if kind == "seg":
        _, ax, ay, bx, by, w = it.shape
        return float(seg_segs(a, b, np.array([[ax, ay]]), np.array([[bx, by]]))[0]) - w / 2
    if kind == "circle":
        _, x, y, d = it.shape
        return float(point_seg(x, y, a[0], a[1], b[0], b[1])) - d / 2
    if inside_rings(a[0], a[1], it.shape[1]) or inside_rings(b[0], b[1], it.shape[1]):
        return 0.0
    P = np.vstack(it.shape[1])
    Q = np.vstack([np.roll(r, -1, axis=0) for r in it.shape[1]])
    return float(seg_segs(a, b, P, Q).min())


def arc_points(t, step=0.2):
    """A PCB_ARC as a polyline (mm), chords of about `step`."""
    s, m, e, c = t.GetStart(), t.GetMid(), t.GetEnd(), t.GetCenter()
    sx, sy, mx, my, ex, ey, cx, cy = (T(v) for v in (s.x, s.y, m.x, m.y, e.x, e.y, c.x, c.y))
    r = math.hypot(sx - cx, sy - cy)
    a0, am, a2 = (math.atan2(y - cy, x - cx) for x, y in ((sx, sy), (mx, my), (ex, ey)))
    d_m, d_e = (am - a0) % (2 * math.pi), (a2 - a0) % (2 * math.pi)
    sweep = d_e if d_m <= d_e else d_e - 2 * math.pi
    n = max(2, int(math.ceil(abs(sweep) * r / step)))
    pts = [(cx + r * math.cos(a0 + sweep * k / n), cy + r * math.sin(a0 + sweep * k / n)) for k in range(n + 1)]
    pts[0], pts[-1] = (sx, sy), (ex, ey)
    return pts


def rings_mask(px, py, rings, r):
    """Cells inside the rings (even-odd) or within r of an edge."""
    inside = np.zeros(np.broadcast(px, py).shape, dtype=bool)
    dist = np.full(inside.shape, np.inf)
    for pts in rings:
        a, b = pts, np.roll(pts, -1, axis=0)
        for (ax, ay), (bx, by) in zip(a, b):
            if ay != by:
                inside ^= ((ay > py) != (by > py)) & (px < (bx - ax) * (py - ay) / (by - ay) + ax)
            if r > 0:
                dist = np.minimum(dist, seg_dist(px, py, ax, ay, bx, by))
    return inside | (dist <= r + 1e-9) if r > 0 else inside


class Grid:
    def __init__(self, x0, y0, x1, y1, g):
        self.g = g
        self.ox, self.oy = math.floor(x0 / g) * g, math.floor(y0 / g) * g
        self.nx = int(math.ceil((x1 - self.ox) / g)) + 1
        self.ny = int(math.ceil((y1 - self.oy) / g)) + 1

    def xy(self, i, j):
        return round(self.ox + i * self.g, 6), round(self.oy + j * self.g, 6)

    def window(self, bbox, r):
        x0, y0, x1, y1 = bbox
        g = self.g
        i0 = max(0, int(math.floor((x0 - r - self.ox) / g)))
        j0 = max(0, int(math.floor((y0 - r - self.oy) / g)))
        i1 = min(self.nx - 1, int(math.ceil((x1 + r - self.ox) / g)))
        j1 = min(self.ny - 1, int(math.ceil((y1 + r - self.oy) / g)))
        if i1 < i0 or j1 < j0:
            return None
        px = (self.ox + np.arange(i0, i1 + 1) * g)[:, None]
        py = (self.oy + np.arange(j0, j1 + 1) * g)[None, :]
        return (slice(i0, i1 + 1), slice(j0, j1 + 1)), px, py


class Item:
    """Copper (pad, track, via) or keep-out geometry, with cached raster masks."""

    def __init__(self, net, layers, shape, fixed, smd=False, hole=0.0):
        self.net, self.layers, self.shape, self.fixed, self.smd, self.hole = net, layers, shape, fixed, smd, hole
        self.clear = 0.0            # the clearance of the item's net; set by Router.tag()
        self.arc = False            # a chord of an arc track
        self.cells = None           # cached grid cells under the item
        kind = shape[0]
        if kind == "rings":
            pts = np.vstack(shape[1])
            self.bbox = (pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max())
        elif kind == "seg":
            _, ax, ay, bx, by, w = shape
            self.bbox = (min(ax, bx) - w / 2, min(ay, by) - w / 2, max(ax, bx) + w / 2, max(ay, by) + w / 2)
        else:   # circle
            _, x, y, d = shape
            self.bbox = (x - d / 2, y - d / 2, x + d / 2, y + d / 2)
        self.cache = {}

    def mask(self, grid, r):
        """(window slices, bool submask) of cells within r of the item, or None."""
        key = round(r, 6)
        if key not in self.cache:
            win = grid.window(self.bbox, r)
            if win is None:
                self.cache[key] = None
            else:
                sl, px, py = win
                kind = self.shape[0]
                if kind == "rings":
                    m = rings_mask(px, py, self.shape[1], r)
                elif kind == "seg":
                    _, ax, ay, bx, by, w = self.shape
                    m = seg_dist(px, py, ax, ay, bx, by) <= r + w / 2 + 1e-9
                else:
                    _, x, y, d = self.shape
                    m = np.hypot(px - x, py - y) <= r + d / 2 + 1e-9
                self.cache[key] = (sl, m) if m.any() else None
        return self.cache[key]

    def deep(self, grid, r):
        """(slices, mask) of cells inside a rings item and more than r from its edge."""
        win = grid.window(self.bbox, 0)
        if win is None or self.shape[0] != "rings":
            return None
        sl, px, py = win
        m = rings_mask(px, py, self.shape[1], 0) & (rings_edge_dist(px, py, self.shape[1]) > r)
        return (sl, m) if m.any() else None


# ---- the router -----------------------------------------------------------------------

class Router:
    def __init__(self, board, cfg):
        self.board, self.cfg = board, cfg
        self.ns = board.GetDesignSettings().m_NetSettings
        self.netp_cache = {}
        self.slack = cfg["slack"]
        self.clear = self.netp("")["clear"]        # for copper with no net
        self.layer_ids = [board.GetLayerID(n) for n in cfg["signal_layers"]]
        if any(lid < 0 for lid in self.layer_ids):
            sys.exit(f"error: signal_layers {cfg['signal_layers']}: not all are copper layers on this board")
        self.L = len(self.layer_ids)
        self.planes = {}
        for net, lname in cfg["planes"].items():
            lid = board.GetLayerID(lname)
            if lid < 0 or lid in self.layer_ids:
                sys.exit(f"error: planes: {net} on {lname}: not a copper layer, or also a signal layer")
            self.planes[net] = lid
        for net, lnames in cfg["pours"].items():
            if isinstance(lnames, str) or not lnames:
                sys.exit(f"error: pours: {net}: give a list of layers, e.g. [\"F.Cu\", \"B.Cu\"]")
            for lname in lnames:
                lid = board.GetLayerID(lname)
                if lid < 0 or not pcbnew.IsCopperLayer(lid) or not board.IsLayerEnabled(lid):
                    sys.exit(f"error: pours: {net} on {lname}: not a copper layer of this board")
                if lid in self.planes.values():
                    sys.exit(f"error: pours: {net} on {lname}: that layer is already a plane layer")
        for net, pitch in cfg["stitch"].items():
            if not isinstance(pitch, (int, float)) or pitch < 1.0:
                sys.exit(f"error: stitch: {net}: pitch must be a number of mm, at least 1.0")
            n_layers = len(set(cfg["pours"].get(net, []))) + (net in self.planes)
            if n_layers < 2:
                sys.exit(f"error: stitch: {net} needs zones on at least 2 layers (pours and/or a plane), "
                         f"has {n_layers}")

        outline = pcbnew.SHAPE_POLY_SET()
        if not board.GetBoardPolygonOutlines(outline, False):
            sys.exit("error: the board outline (Edge.Cuts) is not a closed shape")
        self.outline_poly = outline
        self.outline = rings_of(outline)
        pts = np.vstack(self.outline)
        self.grid = Grid(pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max(), cfg["grid"])
        gr = self.grid
        self.px = (gr.ox + np.arange(gr.nx) * gr.g)[:, None]
        self.py = (gr.oy + np.arange(gr.ny) * gr.g)[None, :]
        inside = rings_mask(self.px, self.py, self.outline, 0)
        edge_d = np.full(inside.shape, np.inf)
        for ring in self.outline:
            for (ax, ay), (bx, by) in zip(ring, np.roll(ring, -1, axis=0)):
                edge_d = np.minimum(edge_d, seg_dist(self.px, self.py, ax, ay, bx, by))
        self.inside, self.edge_d = inside, edge_d

        self.items, self.pads, self.nets = [], {}, set()
        # Reference order, not board order: KiCad saves footprints sorted by UUID, and
        # sync_pcb.py gives a new part a random one, so board order would make the route
        # depend on it. Position only settles repeated or empty references.
        self.footprints = sorted(board.GetFootprints(),
                                 key=lambda fp: (fp.GetReference(), fp.GetPosition().x, fp.GetPosition().y))
        self.footprint_zones = [z for fp in self.footprints for z in fp.Zones()]
        self.load_copper()
        self.load_pours()
        self.load_keepouts()
        self.counts = {}     # (clearance, half width + slack) -> {"fixed": (L, nx, ny), "routed": (L, nx, ny)}
        self.stubs = {}      # (i, j, l) -> pad centre, for off-grid escapes of the net being routed
        self.routed = {}     # net -> [Item]
        self.rips = {}       # net -> times ripped up to make room for another
        self.retries = {}    # net -> times it was blocked and queued again
        self.report = {}

    # ---- rules ----------------------------------------------------------------------
    def netp(self, net):
        """Clearance, track width and via of a net: its netclass, with the config's
        floors and per-net widths applied. NETINFO_ITEM.GetNetClass() is unusable from
        SWIG (it returns an untyped object); the net settings' lookup works."""
        if net in self.netp_cache:
            return self.netp_cache[net]
        cfg = self.cfg
        nc = self.ns.GetEffectiveNetClass(net) if net else self.ns.GetDefaultNetclass()
        clear = T(nc.GetClearance()) + cfg["clearance_margin"]
        if cfg["clearance"] is not None:
            clear = max(clear, cfg["clearance"])
        ncw = T(nc.GetTrackWidth())
        if net in cfg["widths"]:
            width = cfg["widths"][net]
            if width < ncw - 1e-9:
                sys.exit(f"error: widths: {net} {width} mm is below its netclass "
                         f"({nc.GetName()}) track width {ncw} mm")
        else:
            width = max(cfg["track_width"] or 0, ncw)
        via_d, drill = T(nc.GetViaDiameter()), T(nc.GetViaDrill())
        if cfg["via"]:
            via_d, drill = max(via_d, cfg["via"]["diameter"]), max(drill, cfg["via"]["drill"])
        p = {"clear": clear, "width": width, "via_d": via_d, "drill": drill, "netclass": nc.GetName()}
        self.netp_cache[net] = p
        return p

    def tag(self, it):
        it.clear = self.netp(it.net)["clear"] if it.net else self.clear
        return it

    def via_item(self, net, x, y):
        p = self.netp(net)
        return Item(net, list(range(self.L)), ("circle", x, y, p["via_d"]), fixed=False, hole=p["drill"])

    # ---- loading ------------------------------------------------------------------
    def load_copper(self):
        err = MM(0.005)
        for fp in self.footprints:
            for pad in fp.Pads():
                net = pad.GetNetname()
                layers = [k for k, lid in enumerate(self.layer_ids) if pad.IsOnLayer(lid)]
                through = pad.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
                on_plane = [lid for lid in self.planes.values() if pad.IsOnLayer(lid)]
                if not layers and not on_plane:
                    continue
                lid = self.layer_ids[layers[0]] if layers else on_plane[0]
                poly = pcbnew.SHAPE_POLY_SET()
                pad.TransformShapeToPolygon(poly, lid, 0, err, pcbnew.ERROR_INSIDE)
                hole = T(max(pad.GetDrillSize().x, pad.GetDrillSize().y)) if through else 0.0
                it = Item(net, layers, ("rings", rings_of(poly)), fixed=True, smd=not through, hole=hole)
                it.ref, it.pad, it.center = fp.GetReference(), pad.GetNumber(), (T(pad.GetPosition().x), T(pad.GetPosition().y))
                self.items.append(self.tag(it))
                if net:
                    self.pads.setdefault(net, []).append(it)
                    self.nets.add(net)
        for t in self.board.GetTracks():
            net = t.GetNetname()
            if t.GetClass() == "PCB_VIA":
                p = t.GetPosition()
                it = Item(net, list(range(self.L)), ("circle", T(p.x), T(p.y), T(t.GetWidth(pcbnew.F_Cu))),
                          fixed=True, hole=T(t.GetDrillValue()))
            elif t.GetClass() == "PCB_TRACK":
                if t.GetLayer() not in self.layer_ids:
                    continue
                s, e = t.GetStart(), t.GetEnd()
                it = Item(net, [self.layer_ids.index(t.GetLayer())],
                          ("seg", T(s.x), T(s.y), T(e.x), T(e.y), T(t.GetWidth())), fixed=True)
            elif t.GetClass() == "PCB_ARC":
                if t.GetLayer() not in self.layer_ids:
                    continue
                pts = arc_points(t)
                for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                    it = Item(net, [self.layer_ids.index(t.GetLayer())], ("seg", ax, ay, bx, by, T(t.GetWidth())),
                              fixed=True)
                    it.arc = True
                    self.items.append(self.tag(it))
                continue
            else:
                continue
            self.items.append(self.tag(it))

    def load_pours(self):
        """Filled copper of zones on the signal layers (board and footprint zones)."""
        for z in list(self.board.Zones()) + self.footprint_zones:
            if z.GetIsRuleArea():
                continue
            for k, lid in enumerate(self.layer_ids):
                if not z.IsOnLayer(lid):
                    continue
                rings = rings_of(z.GetFilledPolysList(lid))
                if rings:
                    self.items.append(self.tag(Item(z.GetNetname(), [k], ("rings", rings), fixed=True)))

    def load_keepouts(self):
        """Hard: rule areas. Soft: courtyards of footprints matching soft_keepouts."""
        self.ko_tracks = np.zeros((self.L, self.grid.nx, self.grid.ny), dtype=bool)
        self.ko_vias = np.zeros((self.grid.nx, self.grid.ny), dtype=bool)
        self.ko_items = []          # (Item, layers, tracks?, vias?) for rule areas, inflated per query
        for z in list(self.board.Zones()) + self.footprint_zones:
            if not z.GetIsRuleArea():
                continue
            it = Item("", [], ("rings", rings_of(z.Outline())), fixed=True)
            layers = [k for k, lid in enumerate(self.layer_ids) if z.IsOnLayer(lid)]
            self.ko_items.append((it, layers, z.GetDoNotAllowTracks(), z.GetDoNotAllowVias()))
        self.soft_cost = np.ones((self.grid.nx, self.grid.ny), dtype=np.int32)
        for sk in self.cfg["soft_keepouts"]:
            rx = re.compile(sk["refs"])
            for fp in self.footprints:
                if not rx.search(fp.GetReference()):
                    continue
                for side in (pcbnew.F_CrtYd, pcbnew.B_CrtYd):
                    cy = fp.GetCourtyard(side)
                    if cy.OutlineCount() == 0:
                        continue
                    m = Item("", [], ("rings", rings_of(cy)), fixed=True).mask(self.grid, 0)
                    if m:
                        sl, sub = m
                        self.soft_cost[sl] = np.where(sub, np.maximum(self.soft_cost[sl], sk.get("cost", 4)), self.soft_cost[sl])
                        if not sk.get("vias", False):
                            self.ko_vias[sl] |= sub

    # ---- occupancy ----------------------------------------------------------------
    def key(self, net, half):
        """Occupancy key for a net laying copper of half-width `half`."""
        return round(self.netp(net)["clear"], 6), round(half + self.slack, 6)

    @staticmethod
    def r_of(it, key):
        """Inflation of an item for key: the larger of the two nets' clearances."""
        return max(key[0], it.clear) + key[1]

    def ensure(self, key):
        if key in self.counts:
            return
        shape = (self.L, self.grid.nx, self.grid.ny)
        self.counts[key] = {"fixed": np.zeros(shape, np.int16), "routed": np.zeros(shape, np.int16)}
        for it in self.items:
            self.stamp(it, key, +1)
        for items in self.routed.values():
            for it in items:
                self.stamp(it, key, +1)

    def stamp(self, it, key, sign):
        m = it.mask(self.grid, self.r_of(it, key))
        if m is None or not it.layers:
            return
        sl, sub = m
        arr = self.counts[key]["fixed" if it.fixed else "routed"]
        for k in it.layers:
            arr[k][sl] += sign * sub

    def add_routed(self, net, it):
        self.tag(it)
        self.routed.setdefault(net, []).append(it)
        for key in self.counts:
            self.stamp(it, key, +1)

    def rip(self, net):
        for it in self.routed.pop(net, []):
            for key in self.counts:
                self.stamp(it, key, -1)

    def own(self, net, key, fixed):
        """(L, nx, ny) counts of the net's own copper for key."""
        out = np.zeros((self.L, self.grid.nx, self.grid.ny), np.int16)
        items = [it for it in self.items if it.net == net] if fixed else self.routed.get(net, [])
        for it in items:
            m = it.mask(self.grid, self.r_of(it, key))
            if m and it.layers:
                sl, sub = m
                for k in it.layers:
                    out[k][sl] += sub
        return out

    def maps(self, net, width):
        """hard[L] (blocked for this net's tracks), soft[L] (blocked only by copper laid
        this run), via_ok[nx, ny]."""
        p = self.netp(net)
        via_d, drill = p["via_d"], p["drill"]
        r, rv = self.key(net, width / 2), self.key(net, via_d / 2)
        self.ensure(r)
        self.ensure(rv)
        c, cv = self.counts[r], self.counts[rv]
        hard = (c["fixed"] - self.own(net, r, True)) > 0
        soft = (c["routed"] - self.own(net, r, False)) > 0
        edge = (~self.inside) | (self.edge_d < self.cfg["edge_clearance"] + width / 2)
        for k in range(self.L):
            hard[k] |= edge
        for it, layers, no_tracks, _ in self.ko_items:
            if no_tracks:
                m = it.mask(self.grid, width / 2)
                if m:
                    for k in layers:
                        hard[k][m[0]] |= m[1]
        vb = ((cv["fixed"] - self.own(net, rv, True)) > 0).any(axis=0) | \
             ((cv["routed"] - self.own(net, rv, False)) > 0).any(axis=0)
        vb |= (~self.inside) | (self.edge_d < self.cfg["edge_clearance"] + via_d / 2) | self.ko_vias
        for it, layers, _, no_vias in self.ko_items:
            if no_vias and layers:
                m = it.mask(self.grid, via_d / 2)
                if m:
                    vb[m[0]] |= m[1]
        # Same net: no via in or touching an SMD pad (except well inside a large one,
        # see via_in_pad_min), and hole-to-hole spacing to its own vias and plated holes.
        vip = self.cfg["via_in_pad_min"]
        for it in [x for x in self.items if x.net == net] + self.routed.get(net, []):
            if it.smd and it.shape[0] == "rings":
                m = it.mask(self.grid, via_d / 2 + 0.10)
                if m:
                    vb[m[0]] |= m[1]
                x0, y0, x1, y1 = it.bbox
                if vip and min(x1 - x0, y1 - y0) >= vip:
                    d = it.deep(self.grid, via_d / 2 + 0.05)
                    if d:
                        vb[d[0]] &= ~d[1]
                continue
            if it.hole:
                m = Item(net, [], ("circle",) + self.hole_center(it) + (it.hole,), True).mask(
                    self.grid, drill / 2 + self.cfg["hole_clearance"])
                if m:
                    vb[m[0]] |= m[1]
        return hard, soft, ~vb

    @staticmethod
    def hole_center(it):
        if it.shape[0] == "circle":
            return it.shape[1], it.shape[2]
        return it.center

    # ---- search -------------------------------------------------------------------
    def cells_of(self, it, layer_filter=None):
        """Grid cells covered by an item (radius 0), as (i, j, layer index)."""
        if layer_filter is None and it.cells is not None:
            return it.cells
        out = self._cells_of(it, layer_filter)
        if layer_filter is None:
            it.cells = out
        return out

    def _cells_of(self, it, layer_filter):
        m = it.mask(self.grid, 0)
        out = set()
        if m is None:
            if it.shape[0] == "rings":     # a pad smaller than a cell: its nearest grid point
                cx, cy = it.center
                i, j = int(round((cx - self.grid.ox) / self.grid.g)), int(round((cy - self.grid.oy) / self.grid.g))
                out = {(i, j, k) for k in it.layers}
            return out
        sl, sub = m
        ii, jj = np.nonzero(sub)
        for k in it.layers:
            if layer_filter is None or k in layer_filter:
                out.update(zip((ii + sl[0].start).tolist(), (jj + sl[1].start).tolist(), [k] * len(ii)))
        return out

    def search(self, sources, targets, hard, soft, via_ok, allow_soft, goal_via=False, margin=6.0):
        """A* from sources to targets (sets of (i, j, l)); with goal_via, to any via site.
        Searches a window around them first, then the whole board."""
        g = self.grid.g
        pts = list(sources) + ([] if goal_via else list(targets))
        windows = []
        if not goal_via:
            pad = int(margin / g)
            windows.append((max(0, min(p[0] for p in pts) - pad), max(0, min(p[1] for p in pts) - pad),
                            min(self.grid.nx - 1, max(p[0] for p in pts) + pad),
                            min(self.grid.ny - 1, max(p[1] for p in pts) + pad)))
        else:
            pad = int(3.0 / g)
            windows.append((max(0, min(p[0] for p in pts) - pad), max(0, min(p[1] for p in pts) - pad),
                            min(self.grid.nx - 1, max(p[0] for p in pts) + pad),
                            min(self.grid.ny - 1, max(p[1] for p in pts) + pad)))
        full = (0, 0, self.grid.nx - 1, self.grid.ny - 1)
        w0 = windows[0]
        if (w0[2] - w0[0] + 1) * (w0[3] - w0[1] + 1) > 0.4 * self.grid.nx * self.grid.ny:
            windows = []        # not much smaller than the board: a failure there costs as much
        windows.append(full)
        for win in windows:
            t0 = time.time()
            path = self.search_window(win, sources, targets, hard, soft, via_ok, allow_soft, goal_via)
            if os.environ.get("ROUTE_DEBUG"):
                print(f"    search win={win} soft={allow_soft} via={goal_via} -> {'ok' if path else 'none'} "
                      f"{time.time() - t0:.2f}s", file=sys.stderr)
            if path is not None:
                return path
            if win == windows[-1]:
                break
        return None

    def search_window(self, win, sources, targets, hard, soft, via_ok, allow_soft, goal_via):
        """A* inside window win. Cells are flat indices into the window padded by one
        blocked cell on every side (so no bounds checks); a state is
        (layer * N + cell) * 9 + direction, direction 8 meaning "none yet" (start, or
        just after a via)."""
        i0, j0, i1, j1 = win
        W, H = i1 - i0 + 3, j1 - j0 + 3            # padded size
        N = W * H

        def flat(arr2d, fill):
            out = np.full((W, H), fill, dtype=arr2d.dtype)
            out[1:-1, 1:-1] = arr2d[i0:i1 + 1, j0:j1 + 1]
            return out.ravel().tolist()

        if allow_soft:
            bl = [flat(hard[k], True) for k in range(self.L)]
            sf = [flat(soft[k], False) for k in range(self.L)]
        else:
            bl = [flat(hard[k] | soft[k], True) for k in range(self.L)]
            sf = None
        vok = flat(via_ok, False)
        cost = flat(self.soft_cost, 1)
        C = self.cfg["costs"]
        cvia, b45, b90, crip = C["via"], C["bend45"], C["bend90"], C["ripup"]
        greed = self.cfg["greed"]
        L = self.L

        def cell(i, j):
            return (i - i0 + 1) * H + (j - j0 + 1)

        src = [(l, cell(i, j)) for i, j, l in sources if i0 <= i <= i1 and j0 <= j <= j1]
        tgt = {l * N + cell(i, j) for i, j, l in (targets or ()) if i0 <= i <= i1 and j0 <= j <= j1}
        if not src or (not goal_via and not tgt):
            return None
        if goal_via:
            bi0 = bi1 = bj0 = bj1 = 0
        else:
            tc = [t % N for t in tgt]
            ti, tj = [c // H for c in tc], [c % H for c in tc]
            bi0, bi1, bj0, bj1 = min(ti), max(ti), min(tj), max(tj)
        # neighbour offsets, straight/diagonal base cost, and the orthogonal cells a
        # diagonal step squeezes between
        steps = [(dx * H + dy, 14 if dx and dy else 10, dx * H, dy) for dx, dy in DIRS]
        turn_cost = [[0] * 8 for _ in range(9)]
        allowed = [[True] * 8 for _ in range(9)]
        for d in range(8):
            for nd in range(8):
                t = min((nd - d) % 8, (d - nd) % 8)
                allowed[d][nd] = t <= 2
                turn_cost[d][nd] = (0, b45, b90, 0, 0)[t]
        allowed[8] = [True] * 8
        INF = 1 << 60
        best = {}
        prev = {}
        cell_best = {}
        heap = []
        for l, c in src:
            st = (l * N + c) * 9 + 8
            best[st] = 0
            if goal_via:
                hh = 0
            else:
                ci, cj = divmod(c, H)
                dx = max(bi0 - ci, 0, ci - bi1)
                dy = max(bj0 - cj, 0, cj - bj1)
                hh = (10 * max(dx, dy) + 4 * min(dx, dy)) * greed
            heapq.heappush(heap, (hh, 0, st))
        expanded = 0
        push, pop, get = heapq.heappush, heapq.heappop, best.get
        while heap:
            _, gc, st = pop(heap)
            if gc > get(st, INF):
                continue
            expanded += 1
            if expanded > 3_000_000:
                return None
            lc, d = divmod(st, 9)
            # Dominance (approximate): a cell already left more cheaply, by more than a
            # 90-degree bend, from another direction is not worth expanding again.
            cb = cell_best.get(lc)
            if cb is not None and gc > cb + b90:
                continue
            if cb is None or gc < cb:
                cell_best[lc] = gc
            l, c = divmod(lc, N)
            # goal_via: any legal via site, a start cell included (a via inside a
            # large pad); vias are never legal on small pads, so those still get a stub
            if vok[c] if goal_via else lc in tgt:
                path = [st]
                while st in prev:
                    st = prev[st]
                    path.append(st)
                out = []
                for q in reversed(path):
                    ql, qc = divmod(q // 9, N)
                    qi, qj = divmod(qc, H)
                    out.append((qi - 1 + i0, qj - 1 + j0, ql))
                return out
            blk = bl[l]
            base = l * N
            al, tcost = allowed[d], turn_cost[d]
            for nd in range(8):
                if not al[nd]:
                    continue
                off, w, ox, oy = steps[nd]
                nc = c + off
                if blk[nc]:
                    continue
                if w == 14 and blk[c + ox] and blk[c + oy]:
                    continue
                ng = gc + w * cost[nc] + tcost[nd]
                if sf is not None and sf[l][nc]:
                    ng += crip
                ns = (base + nc) * 9 + nd
                if ng < get(ns, INF):
                    best[ns] = ng
                    prev[ns] = st
                    if goal_via:
                        push(heap, (ng, ng, ns))
                    else:
                        ci, cj = divmod(nc, H)
                        dx = bi0 - ci if ci < bi0 else (ci - bi1 if ci > bi1 else 0)
                        dy = bj0 - cj if cj < bj0 else (cj - bj1 if cj > bj1 else 0)
                        push(heap, (ng + (10 * dx + 4 * dy if dx > dy else 10 * dy + 4 * dx) * greed, ng, ns))
            if not goal_via and vok[c]:
                for l2 in range(L):
                    if l2 != l and not bl[l2][c]:
                        ns, ng = (l2 * N + c) * 9 + 8, gc + cvia
                        if ng < get(ns, INF):
                            best[ns] = ng
                            prev[ns] = st
                            ci, cj = divmod(c, H)
                            dx = bi0 - ci if ci < bi0 else (ci - bi1 if ci > bi1 else 0)
                            dy = bj0 - cj if cj < bj0 else (cj - bj1 if cj > bj1 else 0)
                            push(heap, (ng + (10 * dx + 4 * dy if dx > dy else 10 * dy + 4 * dx) * greed, ng, ns))
        return None

    # ---- laying copper ------------------------------------------------------------
    def lay(self, net, path, width):
        """Path cells -> routed Items (track runs merged, a via at each layer change).
        A path end that lands on one of the net's tracks is snapped onto it: to the
        track's endpoint when that is close (so no stub tip is left dangling), else to
        the nearest point of its centre line."""
        runs, vias = [], []
        for (i, j, l) in path:
            if runs and l != runs[-1][0]:
                vias.append(self.grid.xy(i, j))
                runs.append((l, []))
            elif not runs:
                runs.append((l, []))
            runs[-1][1].append(self.grid.xy(i, j))
        if runs:
            first, last = runs[0], runs[-1]
            p = self.stubs.get(path[0]) or self.snap(net, first[0], first[1][0])
            if p:
                first[1].insert(0, p)
            if len(path) > 1 or path[0] not in self.stubs:
                p = self.stubs.get(path[-1]) or self.snap(net, last[0], last[1][-1])
                if p:
                    last[1].append(p)
        items = [self.via_item(net, x, y) for x, y in vias]
        for layer, pts in runs:
            if len(pts) > 1:
                items += self.segments(net, pts, layer, width)
        for it in items:
            self.add_routed(net, it)
        return items

    def snap(self, net, layer, pt):
        """A point on a same-net track under pt (layer index), or None."""
        x, y = pt
        best = None
        for it in [i for i in self.items if i.net == net] + self.routed.get(net, []):
            if it.shape[0] != "seg" or layer not in it.layers:
                continue
            if it.arc:
                it_fixed_end = False
            else:
                it_fixed_end = it.fixed
            _, ax, ay, bx, by, w = it.shape
            if seg_dist(x, y, ax, ay, bx, by) > w / 2 + 1e-6:
                continue
            # endpoints only of tracks that were on the board before this run: the
            # router's own paths already end on their centre lines
            for ex, ey in ((ax, ay), (bx, by)) if it_fixed_end else ():
                d = math.hypot(ex - x, ey - y)
                if d < 0.5 and (best is None or d < best[0]):
                    best = (d, (round(ex, 6), round(ey, 6)))
            if best is None:
                dx, dy = bx - ax, by - ay
                t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / ((dx * dx + dy * dy) or 1)))
                best = (1.0, (round(ax + t * dx, 6), round(ay + t * dy, 6)))
        if best is None or math.hypot(best[1][0] - x, best[1][1] - y) < 1e-6:
            return None
        return best[1]

    def segments(self, net, pts, layer, width):
        out = [pts[0]]
        for p in pts[1:]:
            if len(out) >= 2:
                (ax, ay), (bx, by) = out[-2], out[-1]
                if abs((bx - ax) * (p[1] - by) - (by - ay) * (p[0] - bx)) < 1e-9 and \
                        (bx - ax) * (p[0] - bx) + (by - ay) * (p[1] - by) > 0:
                    out[-1] = p
                    continue
            if p != out[-1]:
                out.append(p)
        return [Item(net, [layer], ("seg", ax, ay, bx, by, width), fixed=False)
                for (ax, ay), (bx, by) in zip(out, out[1:])]

    # ---- nets ---------------------------------------------------------------------
    def clusters(self, net):
        """Pads of the net grouped by the copper already joining them (fixed + routed)."""
        items = [it for it in self.items if it.net == net] + self.routed.get(net, [])
        parent = list(range(len(items)))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        cells = [self.cells_of(it) for it in items]
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                A, B = items[a].bbox, items[b].bbox
                if A[0] > B[2] + 0.2 or B[0] > A[2] + 0.2 or A[1] > B[3] + 0.2 or B[1] > A[3] + 0.2:
                    continue
                if cells[a] & cells[b]:
                    parent[find(a)] = find(b)
        groups = {}
        for k, it in enumerate(items):
            groups.setdefault(find(k), []).append(k)
        out = []
        pads = set(map(id, self.pads.get(net, [])))
        for ks in groups.values():
            members = [items[k] for k in ks if id(items[k]) in pads]
            if members:
                out.append((set().union(*(cells[k] for k in ks)), members))
        return out

    def escapes(self, net, pad, hard, soft, width):
        """{grid cell: pad centre} for a pad whose own cells are all blocked: free grid
        cells near it that a straight stub from the pad centre reaches legally (exact
        geometry against the other nets' copper, rule areas and the edge). At most
        four, in different directions."""
        out = {}
        for k in pad.layers:
            if any(c[2] == k and not (hard[k][c[0], c[1]] or soft[k][c[0], c[1]]) for c in self.cells_of(pad)):
                continue
            cx, cy = pad.center
            x0, y0, x1, y1 = pad.bbox
            R = math.hypot(x1 - x0, y1 - y0) / 2 + 0.8
            win = self.grid.window((cx, cy, cx, cy), R)
            if win is None:
                continue
            sl, px, py = win
            free = ~(hard[k][sl] | soft[k][sl])
            d = np.hypot(px - cx, py - cy)
            ii, jj = np.nonzero(free & (d <= R))
            order = np.argsort(d[ii, jj], kind="stable")
            found = []
            for n in order[:400]:
                i, j = int(ii[n] + sl[0].start), int(jj[n] + sl[1].start)
                x, y = self.grid.xy(i, j)
                ang = math.atan2(y - cy, x - cx)
                if any(abs((ang - a + math.pi) % (2 * math.pi) - math.pi) < math.pi / 4 for a in found):
                    continue
                if self.stub_ok(net, k, (cx, cy), (x, y), width):
                    found.append(ang)
                    out[(i, j, k)] = (cx, cy)
                    if len(found) >= 4:
                        break
        return out

    def stub_ok(self, net, k, a, b, width):
        c = self.netp(net)["clear"]
        x0, x1 = min(a[0], b[0]) - 1.0, max(a[0], b[0]) + 1.0
        y0, y1 = min(a[1], b[1]) - 1.0, max(a[1], b[1]) + 1.0
        for it in self.items + [i for items in self.routed.values() for i in items]:
            if it.net == net or k not in it.layers:
                continue
            bx0, by0, bx1, by1 = it.bbox
            if bx0 > x1 or bx1 < x0 or by0 > y1 or by1 < y0:
                continue
            if item_seg_dist(it, a, b) < max(c, it.clear) + width / 2 - 1e-6:
                return False
        for it, layers, no_tracks, _ in self.ko_items:
            if no_tracks and k in layers and item_seg_dist(it, a, b) < width / 2:
                return False
        return True

    def with_escapes(self, net, group, hard, soft, width):
        cells, pads = group
        cells = set(cells)
        for pad in pads:
            for cell, centre in self.escapes(net, pad, hard, soft, width).items():
                if cell not in self.stubs:      # one pad per escape cell
                    self.stubs[cell] = centre
                    cells.add(cell)
        return cells

    def route_net(self, net):
        """Join all of the net's pad clusters. Returns (ok, nets in the way)."""
        width = self.netp(net)["width"]
        hard, soft, via_ok = self.maps(net, width)
        groups = self.clusters(net)
        if len(groups) <= 1:
            return True, set()
        self.stubs = {}
        groups = [self.with_escapes(net, g, hard, soft, width) for g in groups]
        tree = groups.pop(0)
        while groups:
            tx = np.array([c[:2] for c in tree])
            groups.sort(key=lambda gset: min(np.abs(tx - np.array(next(iter(gset))[:2])).sum(axis=1)))
            src = groups.pop(0)
            path = self.search(src, tree, hard, soft, via_ok, allow_soft=False)
            if path is None:
                path = self.search(src, tree, hard, soft, via_ok, allow_soft=True)
                if path is None:
                    return False, set()
                return False, self.blockers(net, path, width)
            self.lay(net, path, width)
            tree |= src | set(path)
            hard, soft, via_ok = self.maps(net, width)
        return True, set()

    def blockers(self, net, path, width):
        key = self.key(net, width / 2)
        cells = set(path)
        out = set()
        for other, items in self.routed.items():
            if other == net:
                continue
            for it in items:
                m = it.mask(self.grid, self.r_of(it, key))
                if not m:
                    continue
                sl, sub = m
                for (i, j, l) in cells:
                    if l in it.layers and sl[0].start <= i < sl[0].stop and sl[1].start <= j < sl[1].stop \
                            and sub[i - sl[0].start, j - sl[1].start]:
                        out.add(other)
                        break
                if other in out:
                    break
        return out

    def fan_out(self, net):
        """Each SMD pad of a plane net not yet on a via or plated hole: stub + via."""
        width = self.cfg["plane_stub_width"]
        done, failed = 0, []
        for pad in sorted(self.pads.get(net, []), key=lambda p: (p.ref, p.pad)):
            if not pad.smd or not pad.layers:
                continue
            group = next((g for g, members in self.clusters(net) if any(m is pad for m in members)), set())
            joined = [it for it in [x for x in self.items if x.net == net] + self.routed.get(net, [])
                      if (it.shape[0] == "circle" or it.hole) and self.cells_of(it) & group]
            if joined:
                continue
            hard, soft, via_ok = self.maps(net, width)
            self.stubs = {}
            src = self.with_escapes(net, (self.cells_of(pad), [pad]), hard, soft, width)
            path = self.search(src, None, hard, soft, via_ok, allow_soft=False, goal_via=True)
            if path is None:
                failed.append(f"{pad.ref}.{pad.pad}")
                continue
            self.lay(net, path, width)
            i, j, _ = path[-1]
            x, y = self.grid.xy(i, j)
            self.add_routed(net, self.via_item(net, x, y))
            done += 1
        return done, failed

    def run(self):
        cfg = self.cfg
        nets = [n for n in sorted(self.nets) if len(self.pads[n]) > 1 and n not in self.planes and n not in cfg["skip"]]

        def span(n):
            xs = [p.center[0] for p in self.pads[n]]
            ys = [p.center[1] for p in self.pads[n]]
            return max(xs) - min(xs) + max(ys) - min(ys)

        queue = [n for n in cfg["order"] if n in nets] + sorted((n for n in nets if n not in cfg["order"]), key=lambda n: (span(n), n))
        failed, t0, attempts = [], time.time(), 0
        early = {}
        if cfg["fanout_first"]:
            for net in self.planes:
                if net in self.pads:
                    early[net] = self.fan_out(net)[0]
        while queue:
            net = queue.pop(0)
            attempts += 1
            if os.environ.get("ROUTE_DEBUG"):
                print(f"  net {net}", file=sys.stderr)
            if attempts > 20 * max(1, len(nets)):
                failed.append(net)
                continue
            ok, blockers = self.route_net(net)
            if ok:
                continue
            self.rip(net)
            movable = [b for b in sorted(blockers) if self.rips.get(b, 0) < cfg["max_rips"] and b not in self.planes]
            if not movable or self.retries.get(net, 0) >= cfg["max_rips"]:
                failed.append(net)
                continue
            for b in movable:
                self.rip(b)
                self.rips[b] = self.rips.get(b, 0) + 1
            self.retries[net] = self.retries.get(net, 0) + 1
            queue = [net] + [q for q in queue if q not in movable] + movable
        planes = {}
        for net in self.planes:
            if net in self.pads:        # after fanout_first this only retries its failures
                done, bad = self.fan_out(net)
                planes[net] = (done + early.get(net, 0), bad)
        self.report = {"nets": len(nets), "failed": sorted(set(failed)),
                       "rips": {k: v for k, v in sorted(self.rips.items())},
                       "retries": {k: v for k, v in sorted(self.retries.items())},
                       "planes": {k: {"vias": v[0], "failed": v[1]} for k, v in planes.items()},
                       "seconds": round(time.time() - t0, 1)}
        return not failed and not any(v[1] for v in planes.values())

    # ---- writing ------------------------------------------------------------------
    def write(self):
        n_tr = n_via = 0
        length = 0.0
        for net, items in sorted(self.routed.items()):
            ni = self.board.FindNet(net)
            for it in items:
                if it.shape[0] == "seg":
                    _, ax, ay, bx, by, w = it.shape
                    t = pcbnew.PCB_TRACK(self.board)
                    t.SetStart(pcbnew.VECTOR2I(MM(ax), MM(ay)))
                    t.SetEnd(pcbnew.VECTOR2I(MM(bx), MM(by)))
                    t.SetWidth(MM(w))
                    t.SetLayer(self.layer_ids[it.layers[0]])
                    t.SetNet(ni)
                    self.board.Add(t)
                    n_tr += 1
                    length += math.hypot(bx - ax, by - ay)
                else:
                    _, x, y, d = it.shape
                    self.add_via(ni, x, y, d, it.hole)
                    n_via += 1
        zones = 0
        wanted = [(net, lid, "plane") for net, lid in self.planes.items()]
        wanted += [(net, self.board.GetLayerID(lname), "pour")
                   for net, lnames in sorted(self.cfg["pours"].items()) for lname in lnames]
        for net, lid, kind in wanted:
            if any(z.GetNetname() == net and z.IsOnLayer(lid) and not z.GetIsRuleArea() for z in self.board.Zones()):
                continue
            z = pcbnew.ZONE(self.board)
            z.SetLayer(lid)
            z.SetNet(self.board.FindNet(net))
            z.SetZoneName(f"{net} plane" if kind == "plane" else POUR_NAME.format(net=net))
            ring = self.outline[0]
            for x, y in ring:
                z.AppendCorner(pcbnew.VECTOR2I(MM(float(x)), MM(float(y))), -1)
            z.SetLocalClearance(MM(0.2))
            z.SetMinThickness(MM(0.2))
            z.SetThermalReliefGap(MM(0.25))
            z.SetThermalReliefSpokeWidth(MM(0.4))
            z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
            z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
            self.board.Add(z)
            zones += 1
        self.board.BuildConnectivity()
        pcbnew.ZONE_FILLER(self.board).Fill(self.board.Zones())
        stitched = {}
        for net, pitch in sorted(self.cfg["stitch"].items()):
            sites = self.stitch_sites(net, pitch)
            p = self.netp(net)
            for x, y in sites:
                self.add_via(self.board.FindNet(net), x, y, p["via_d"], p["drill"])
            stitched[net] = len(sites)
        if any(stitched.values()):
            self.board.BuildConnectivity()
            pcbnew.ZONE_FILLER(self.board).Fill(self.board.Zones())
        self.report.update({"tracks": n_tr, "vias": n_via, "length_mm": round(length, 2), "zones_added": zones,
                            "stitch_vias": stitched})

    def add_via(self, netinfo, x, y, d, drill):
        v = pcbnew.PCB_VIA(self.board)
        v.SetViaType(pcbnew.VIATYPE_THROUGH)
        v.SetPosition(pcbnew.VECTOR2I(MM(x), MM(y)))
        v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        v.SetDrill(MM(drill))
        v.SetWidth(pcbnew.F_Cu, MM(d))
        v.SetNet(netinfo)
        self.board.Add(v)

    def stitch_sites(self, net, pitch):
        """Via sites on a `pitch` mm lattice that are legal for the net (the same check
        as plane fan-out: clearance to every other copper on the signal layers, board
        edge, keep-outs, hole spacing, not in or touching an SMD pad) and lie wholly
        inside the net's filled zone copper on every layer the net has a zone on, so
        each via joins at least two pours. Zones must be filled."""
        p = self.netp(net)
        r = p["via_d"] / 2 + 0.05
        fills = []
        for z in self.board.Zones():
            if z.GetIsRuleArea() or z.GetNetname() != net:
                continue
            for lid in z.GetLayerSet().CuStack():
                fills.append(z.GetFilledPolysList(lid))
        if len(fills) < 2:
            return []
        _, _, via_ok = self.maps(net, p["width"])
        step = max(1, int(round(pitch / self.grid.g)))
        ring = [(r * math.cos(a), r * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 12, endpoint=False)]
        sites = []
        for i in range(step // 2, self.grid.nx, step):
            for j in range(step // 2, self.grid.ny, step):
                if not via_ok[i, j]:
                    continue
                x, y = self.grid.xy(i, j)
                pts = [pcbnew.VECTOR2I(MM(x + dx), MM(y + dy)) for dx, dy in [(0, 0)] + ring]
                if all(all(f.Contains(pt) for pt in pts) for f in fills):
                    sites.append((x, y))
        return sites


def load_config(pcb, path):
    cfg = json.loads(json.dumps(DEFAULTS))
    path = path or os.path.splitext(pcb)[0] + ".route.json"
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            sys.exit(f"error: {path}: unknown key(s) {', '.join(sorted(unknown))}")
        costs = dict(cfg["costs"], **user.get("costs", {}))
        cfg.update(user)
        cfg["costs"] = costs
    elif path != os.path.splitext(pcb)[0] + ".route.json":
        sys.exit(f"error: {path} not found")
    if cfg["slack"] < cfg["grid"] / 2 - 1e-9:
        sys.exit(f"error: slack {cfg['slack']} must be at least grid/2 = {cfg['grid'] / 2}")
    return cfg


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("--config")
    ap.add_argument("--clear", action="store_true", help="delete all tracks and vias first")
    ap.add_argument("--report", help="write a JSON summary here")
    args = ap.parse_args()
    pcb = os.path.abspath(args.board)
    cfg = load_config(pcb, args.config)
    # Repeatable UUIDs: the same board and config give the same file.
    pcbnew.KIID.SeedGenerator(zlib.crc32(f"route:{os.path.basename(pcb)}".encode()))
    board = pcbnew.LoadBoard(pcb)
    if args.clear:
        for item in list(board.GetTracks()):
            board.Delete(item)    # Delete(), never Remove(): see README.md
        for z in list(board.Zones()):   # the pours a previous run added (see "pours")
            if not z.GetIsRuleArea() and z.GetZoneName() == POUR_NAME.format(net=z.GetNetname()):
                board.Delete(z)
    if any(not z.GetIsRuleArea() for z in board.Zones()):
        board.BuildConnectivity()
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())   # the router reads the current fill
    r = Router(board, cfg)
    named = set(cfg["order"]) | set(cfg["widths"]) | set(cfg["planes"]) | set(cfg["pours"]) | set(cfg["stitch"]) | set(cfg["skip"])
    unknown = sorted(n for n in named if n not in r.nets)
    if unknown:
        sys.exit(f"error: nets named in the router config are not on the board: {', '.join(unknown)} "
                 f"(have: {', '.join(sorted(r.nets))})")
    ok = r.run()
    r.write()
    pcbnew.SaveBoard(pcb, board)
    rep = r.report
    print(f"{pcb}: {rep['nets']} nets, {rep['tracks']} tracks ({rep['length_mm']} mm), {rep['vias']} vias, "
          f"{rep['zones_added']} zone(s) added, {rep['seconds']} s")
    if rep["rips"]:
        print("  ripped up:", ", ".join(f"{k} x{v}" for k, v in rep["rips"].items()),
              "| blocked, retried:", ", ".join(f"{k} x{v}" for k, v in rep["retries"].items()))
    for net, p in rep["planes"].items():
        print(f"  plane {net}: {p['vias']} fan-out via(s)" + (f", FAILED {', '.join(p['failed'])}" if p["failed"] else ""))
    for net, n in rep.get("stitch_vias", {}).items():
        print(f"  stitch {net}: {n} via(s)")
    if rep["failed"]:
        print("  FAILED:", ", ".join(rep["failed"]))
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
    if not ok:
        sys.exit("error: routing incomplete")


if __name__ == "__main__":
    main()

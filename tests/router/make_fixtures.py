"""Build the router test boards in tests/router/<name>/ (KiCad's Python).

    "C:/Program Files/KiCad/10.0/bin/python.exe" tests/router/make_fixtures.py [out_dir]

The boards have nets but no schematic: footprints come from KiCad's stock library and
the nets are assigned to pads directly. UUIDs are seeded per fixture and reference, so
the output is the same every run, whatever else the stock libraries hold and whatever
order the fixtures are built in. Each fixture's router config is tests/router/<name>/<name>.route.json
(committed); the boards are generated and gitignored.

  crossing  4 layers, 30 x 20 mm. Two columns of eight 0603 resistors; net Sk joins
            the inner pad of left resistor k to the inner pad of right resistor 9-k,
            so every net crosses every other and the router needs vias and rip-up.
            Outer pads go to GND / +3V3 planes (fan-out). S1 has a third pad
            (R17, below the columns), so it is routed as a tree.
  outline   4 layers, L-shaped 40 x 30 mm board with the top-right 20 x 14 mm
            removed and a 3.2 mm mounting-hole cut-out. An SOIC-8 in the bottom
            arm talks to resistors in the top arm, around a no-tracks/no-vias rule
            area. Net /A already has a fixed track stub from U1 pin 1 that must be
            kept and joined. J1 (a pin header) is a soft keep-out.
  channel   30 x 20 mm, routed on F.Cu only (no vias). Rule-area walls leave three
            openings: gap 1 (left) and the pocket door (bottom left) take one track
            each, gap 2 (right) is free. /A is routed first and its shortest path
            uses gap 1 and the door, which walls /B (inside the pocket) in. /B can
            only be routed by ripping /A up and sending it through gap 2.
  module    60 x 48 mm. KiCad's stock ESP32-S3-WROOM-1, whose antenna keep-out is a
            rule area inside the footprint (48 x 21 mm, no tracks/vias/fills). /RF_L
            joins two test points on either side of it: the straight line crosses
            the keep-out, so the router has to go below it.
  rules     30 x 20 mm, F.Cu/B.Cu. Netclass "Power" (+5V: 0.5 mm track, 0.3 mm
            clearance) in the project file. A fixed arc track (/X) bulges across
            the straight +5V path. A filled GND zone on F.Cu is the only copper
            joining TP7 and TP8 (so GND needs no track) and lies across the
            straight /S path.
  finepitch 30 x 20 mm. A QFN-16 (0.5 mm pitch, 0.25 mm pads) placed off the
            0.1 mm grid, every pin to its own test point, exposed pad to a GND
            plane: the router must get out of pads it cannot centre a grid track on.
  pour2l    2 layers, 30 x 20 mm. Four crossing nets between two resistor columns
            whose outer pads are GND, routed on F.Cu/B.Cu with GND as tracks; then
            the "pours" option pours GND on both layers and "stitch" ties them.
"""
import json
import math
import os
import sys
import zlib

import pcbnew

TOOL = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, TOOL)
import apply_jlc_rules  # noqa: E402
from kicad_env import STOCK_FOOTPRINTS  # noqa: E402

MM = pcbnew.FromMM


def P(x, y):
    return pcbnew.VECTOR2I(MM(x), MM(y))


class Fixture:
    def __init__(self, out, name, layers=4):
        self.name = name
        pcbnew.KIID.SeedGenerator(zlib.crc32(f"fixture:{name}".encode()))
        os.makedirs(os.path.join(out, name), exist_ok=True)
        self.path = os.path.join(out, name, name + ".kicad_pcb")
        for ext in (".kicad_pcb", ".kicad_pro"):
            if os.path.exists(self.path[:-10] + ext):
                os.remove(self.path[:-10] + ext)
        self.board = pcbnew.NewBoard(self.path)
        self.board.SetCopperLayerCount(layers)
        # Again: NewBoard draws a different number of UUIDs when an earlier fixture
        # already made a board in this process, which shifted this fixture's outline.
        pcbnew.KIID.SeedGenerator(zlib.crc32(f"fixture:{self.name}:board".encode()))
        self.nets = {}

    def net(self, name):
        if name not in self.nets:
            ni = pcbnew.NETINFO_ITEM(self.board, name)
            self.board.Add(ni)
            self.nets[name] = ni
        return self.nets[name]

    def edge(self, pts):
        for a, b in zip(pts, pts[1:] + pts[:1]):
            s = pcbnew.PCB_SHAPE(self.board)
            s.SetShape(pcbnew.SHAPE_T_SEGMENT)
            s.SetStart(P(*a))
            s.SetEnd(P(*b))
            s.SetLayer(pcbnew.Edge_Cuts)
            s.SetWidth(MM(0.05))
            self.board.Add(s)

    def hole(self, x, y, d):
        s = pcbnew.PCB_SHAPE(self.board)
        s.SetShape(pcbnew.SHAPE_T_CIRCLE)
        s.SetCenter(P(x, y))
        s.SetEnd(P(x + d / 2, y))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(MM(0.05))
        self.board.Add(s)

    def part(self, ref, lib, name, x, y, rot=0, nets=None):
        fp = pcbnew.FootprintLoad(os.path.join(STOCK_FOOTPRINTS, lib + ".pretty"), name)
        if fp is None:
            sys.exit(f"error: footprint {lib}:{name} not found")
        # The first load from a library parses every footprint in its folder, each
        # taking UUIDs from the generator, so the loaded copy's UUIDs depended on what
        # else the stock library held (a KiCad update reshuffled them) and on which
        # libraries earlier fixtures had loaded. KiCad saves footprints sorted by UUID
        # and the router reads them in that order, so routes moved with them. Re-seed
        # per fixture and reference and duplicate (fresh UUIDs for the footprint and
        # its children): they now depend on fixture and ref only.
        pcbnew.KIID.SeedGenerator(zlib.crc32(f"fixture:{self.name}:{ref}".encode()))
        fp = fp.Duplicate(False).Cast()
        fp.SetReference(ref)
        fp.SetPosition(P(x, y))
        fp.SetOrientationDegrees(rot)
        fp.Reference().SetVisible(False)   # stock text placement overlaps neighbours
        fp.Value().SetVisible(False)
        self.board.Add(fp)
        for pad in fp.Pads():
            n = (nets or {}).get(pad.GetNumber())
            if n:
                pad.SetNet(self.net(n))
        return fp

    def track(self, net, pts, width=0.2, layer=pcbnew.F_Cu):
        for a, b in zip(pts, pts[1:]):
            t = pcbnew.PCB_TRACK(self.board)
            t.SetStart(P(*a))
            t.SetEnd(P(*b))
            t.SetWidth(MM(width))
            t.SetLayer(layer)
            t.SetNet(self.net(net))
            self.board.Add(t)

    def rule_area(self, pts, name):
        z = pcbnew.ZONE(self.board)
        z.SetIsRuleArea(True)
        z.SetZoneName(name)
        z.SetLayerSet(pcbnew.LSET.AllCuMask())
        z.SetDoNotAllowTracks(True)
        z.SetDoNotAllowVias(True)
        z.SetDoNotAllowPads(False)
        z.SetDoNotAllowFootprints(False)
        z.SetDoNotAllowZoneFills(False)
        for x, y in pts:
            z.AppendCorner(P(x, y), -1)
        self.board.Add(z)

    def arc(self, net, start, mid, end, width=0.2, layer=pcbnew.F_Cu):
        a = pcbnew.PCB_ARC(self.board)
        a.SetStart(P(*start))
        a.SetMid(P(*mid))
        a.SetEnd(P(*end))
        a.SetWidth(MM(width))
        a.SetLayer(layer)
        a.SetNet(self.net(net))
        self.board.Add(a)

    def pour(self, net, layer, pts):
        z = pcbnew.ZONE(self.board)
        z.SetLayer(layer)
        z.SetNet(self.net(net))
        z.SetZoneName(f"{net} pour")
        for x, y in pts:
            z.AppendCorner(P(x, y), -1)
        z.SetLocalClearance(MM(0.2))
        z.SetMinThickness(MM(0.2))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        self.board.Add(z)

    def save(self, netclasses=None):
        """netclasses: [(name, pattern, track_width, clearance)], written to the
        project file, where KiCad keeps them."""
        apply_jlc_rules.apply(self.board)
        if any(z.IsFilled() or not z.GetIsRuleArea() for z in self.board.Zones()):
            self.board.BuildConnectivity()
            pcbnew.ZONE_FILLER(self.board).Fill(self.board.Zones())
        self.board.Save(self.path)
        apply_jlc_rules.write_stackup(self.path)
        if netclasses:
            pro = self.path[:-10] + ".kicad_pro"
            with open(pro, encoding="utf-8") as fh:
                d = json.load(fh)
            ns = d.setdefault("net_settings", {})
            default = next(c for c in ns["classes"] if c["name"] == "Default")
            for k, (name, pattern, width, clearance) in enumerate(netclasses):
                ns["classes"].append(dict(default, name=name, track_width=width, clearance=clearance, priority=k))
                ns.setdefault("netclass_patterns", []).append({"netclass": name, "pattern": pattern})
            with open(pro, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(d, fh, indent=2)
        print(f"{self.path}: {len(self.board.GetFootprints())} footprints, {len(self.nets)} nets")


def crossing(out):
    f = Fixture(out, "crossing")
    f.edge([(100, 100), (130, 100), (130, 120), (100, 120)])
    for k in range(1, 9):
        y = 102.5 + (k - 1) * 1.6
        f.part(f"R{k}", "Resistor_SMD", "R_0603_1608Metric", 106, y, nets={"1": "GND", "2": f"/S{k}"})
        f.part(f"R{8 + k}", "Resistor_SMD", "R_0603_1608Metric", 124, 102.5 + (8 - k) * 1.6,
               nets={"1": f"/S{k}", "2": "+3V3"})
    f.part("R17", "Resistor_SMD", "R_0603_1608Metric", 115, 117.5, nets={"1": "/S1", "2": "GND"})
    f.save()


def outline(out):
    f = Fixture(out, "outline")
    # L shape: 40 x 30 with the top-right 20 x 14 removed.
    f.edge([(100, 100), (120, 100), (120, 114), (140, 114), (140, 130), (100, 130)])
    f.hole(110, 118, 3.2)
    # SOIC-8 in the bottom arm (pins 1-4 on the left, 5-8 on the right, rotated so
    # pin 1 points down-left).
    f.part("U1", "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm", 130, 122,
           nets={"1": "/A", "2": "/B", "3": "/C", "4": "GND", "5": "/D", "6": "/E", "7": "/F", "8": "+3V3"})
    # Resistors at the top of the vertical arm.
    for k, n in enumerate(["/A", "/B", "/C", "/D", "/E", "/F"]):
        f.part(f"R{k + 1}", "Resistor_SMD", "R_0603_1608Metric", 102.5 + k * 2.4, 104, rot=90,
               nets={"1": n, "2": "+3V3" if k % 2 else "GND"})
    # Pin header: a soft keep-out (cost only) the router should avoid crossing.
    f.part("J1", "Connector_PinHeader_2.54mm", "PinHeader_1x03_P2.54mm_Vertical", 118, 102,
           nets={"1": "GND", "2": "/E", "3": "+3V3"})
    # No tracks or vias in a band across the vertical arm, leaving a gap on the left.
    f.rule_area([(104, 110), (120, 110), (120, 112), (104, 112)], "no-route band")
    # Fixed pre-route: /A stub from U1 pin 1 heading left.
    p1 = next(p for p in f.board.FindFootprintByReference("U1").Pads() if p.GetNumber() == "1")
    x, y = pcbnew.ToMM(p1.GetPosition().x), pcbnew.ToMM(p1.GetPosition().y)
    f.track("/A", [(x, y), (x - 1.5, y), (x - 4.0, y + 2.5)])
    f.save()


def channel(out):
    f = Fixture(out, "channel")
    f.edge([(100, 100), (130, 100), (130, 120), (100, 120)])
    for ref, net, x, y in [("TP1", "/A", 112, 103), ("TP2", "/A", 112, 117),
                           ("TP3", "/B", 102, 103), ("TP4", "/B", 102, 117)]:
        f.part(ref, "TestPoint", "TestPoint_Pad_1.0x1.0mm", x, y, nets={"1": net})
    # Horizontal wall at y = 110 with gap 1 (104.0-104.5, one track) and gap 2 (126-127).
    for x0, x1 in [(100, 104.0), (104.5, 126.0), (127.0, 130)]:
        f.rule_area([(x0, 109.5), (x1, 109.5), (x1, 110.5), (x0, 110.5)], "wall")
    # Pocket wall at x = 108, open only at the bottom edge (one track).
    f.rule_area([(107.5, 110.5), (108.5, 110.5), (108.5, 119.2), (107.5, 119.2)], "pocket wall")
    f.save()


def module(out):
    f = Fixture(out, "module")
    f.edge([(100, 92), (160, 92), (160, 140), (100, 140)])
    f.part("U1", "RF_Module", "ESP32-S3-WROOM-1", 130, 120)     # keep-out 106..154 x 92.25..113.25
    f.part("TP1", "TestPoint", "TestPoint_Pad_1.0x1.0mm", 103, 100, nets={"1": "/RF_L"})
    f.part("TP2", "TestPoint", "TestPoint_Pad_1.0x1.0mm", 157, 100, nets={"1": "/RF_L"})
    f.save()


def rules(out):
    f = Fixture(out, "rules")
    f.edge([(100, 100), (130, 100), (130, 120), (100, 120)])
    tp, big = ("TestPoint", "TestPoint_Pad_1.0x1.0mm"), ("TestPoint", "TestPoint_Pad_2.0x2.0mm")
    f.part("TP1", *big, 104, 104, nets={"1": "+5V"})
    f.part("TP2", *big, 126, 104, nets={"1": "+5V"})
    f.part("TP3", *tp, 104, 116, nets={"1": "/S"})
    f.part("TP4", *tp, 126, 116, nets={"1": "/S"})
    f.part("TP5", *tp, 112, 110, nets={"1": "/X"})
    f.part("TP6", *tp, 118, 110, nets={"1": "/X"})
    f.part("TP7", *tp, 110, 117, nets={"1": "GND"})
    f.part("TP8", *tp, 120, 117, nets={"1": "GND"})
    f.arc("/X", (112, 110), (115, 103.0), (118, 110))
    f.pour("GND", pcbnew.F_Cu, [(108, 113), (122, 113), (122, 119), (108, 119)])
    f.save(netclasses=[("Power", "+5V", 0.5, 0.3)])


def finepitch(out):
    f = Fixture(out, "finepitch")
    f.edge([(100, 100), (130, 100), (130, 120), (100, 120)])
    cx, cy = 115.1, 110.1            # every pin centre is 0.05 mm off the 0.1 mm grid (worst case)
    u = f.part("U1", "Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm", cx, cy,
               nets=dict({str(k): f"/P{k}" for k in range(1, 17)}, **{"17": "GND"}))
    # Paste-only aperture pads of the exposed pad carry no net in the stock footprint.
    for pad in u.Pads():
        if pad.GetNumber() == "" and pad.IsOnCopperLayer():
            pad.SetNet(f.net("GND"))
    for pad in u.Pads():
        n = pad.GetNumber()
        if not n.isdigit() or int(n) > 16:
            continue
        a = math.atan2(pcbnew.ToMM(pad.GetPosition().y) - cy, pcbnew.ToMM(pad.GetPosition().x) - cx)
        f.part(f"TP{n}", "TestPoint", "TestPoint_Pad_1.0x1.0mm",
               round(cx + 11 * math.cos(a), 2), round(cy + 7 * math.sin(a), 2), nets={"1": f"/P{n}"})
    f.save()


def pour2l(out):
    f = Fixture(out, "pour2l", layers=2)
    f.edge([(100, 100), (130, 100), (130, 120), (100, 120)])
    for k in range(1, 5):
        f.part(f"R{k}", "Resistor_SMD", "R_0603_1608Metric", 106, 104 + (k - 1) * 3.2,
               nets={"1": "GND", "2": f"/S{k}"})
        f.part(f"R{4 + k}", "Resistor_SMD", "R_0603_1608Metric", 124, 104 + (4 - k) * 3.2,
               nets={"1": f"/S{k}", "2": "GND"})
    f.save()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    crossing(out)
    outline(out)
    channel(out)
    module(out)
    rules(out)
    finepitch(out)
    pour2l(out)

"""Generate a KiCad schematic from a design file (schematics are never edited by hand).

    python scripts/gen_schematic.py <project_dir>/design.py

There is no CLI or offline API for editing schematics, so the schematic is
*generated*. The design file is plain Python that defines:

    NAME   = "sensor"                       # project/file base name
    TITLE  = "Sensor board"                 # optional, also REV = "0"
    RAILS  = {"GND": ("GND", "down"), "+3V3": ("+3V3", "up")}
             # net -> (symbol in KiCad's stock `power` library, direction its graphic
             # points). Rails are global: the same name is the same net on every sheet,
             # and keeps its plain name. Every other net is local to its sheet.
    PARTS  = [("R1", "0402WGF5101TCE", (60.96, 93.98), "5.1k", {"1": "CC1", "2": "GND"}), ...]
             # ref, symbol, position, value, {pin number: net} [, {field: value}]
             # symbol is "name" (first library in the project's sym-lib-table) or "lib:name".
             # position is (x, y) mm on a 1.27 grid, or for a multi-unit symbol
             # {unit: (x, y)} with every unit placed. Every pin must be listed; use None
             # for a pin that gets a no-connect flag. Pins common to all units (unit 0)
             # are drawn on every unit. The optional field dict sets or adds fields
             # (e.g. Footprint and LCSC on a stock KiCad symbol).
    FLAGS  = [("VBUS", (60.96, 139.7)), ...]   # optional PWR_FLAG positions, for rails
                                               # that enter through passive pins, or for a
                                               # local net of the sheet that feeds power
                                               # pins through a passive part (bead, shunt)
    NOTES  = [(x, y, "text"), ...]             # optional; put datasheet citations here
    SHEETS = {                                 # optional sub-sheet definitions
        "ldo": {"title": "3V3 LDO",
                "ports": {"VIN": "passive", "VOUT": "passive"},
                         # net -> hierarchical label shape (input, output, bidirectional,
                         # tri_state, passive); the nets this sheet shares with its parent
                "parts": [...], "flags": [...], "notes": [...],   # as PARTS/FLAGS/NOTES
                "sheets": [...],               # sub-sheet instances inside this one
                "renamed": {...}},             # as RENAMED, for this sheet's own refs
    }
    SHEET_INSTANCES = [                        # optional; sub-sheets placed on the root
        # instance name, sheet key, (x, y) of the sheet's top-left corner,
        # {port: net in the parent}, reference offset
        ("ldo_a", "ldo", (152.4, 50.8), {"VIN": "VBUS", "VOUT": "3V3_A"}, 100),
    ]
             # One file per sheet definition, <NAME>_<key>.kicad_sch, however many times
             # it is placed. The offset renumbers that instance's refs (R1 -> R101) and
             # adds up through nesting. A local net N in instance path a/b is "/a/b/N";
             # a port takes the name of the parent net it is wired to.
    VARIANTS = {                               # optional; one entry per SKU (KiCad 10 variant)
        "LITE": {"description": "no status LED",
                 "dnp": ["D1", "R3"],          # not fitted (stays in the BOM, flagged DNP)
                 "no_bom": [],                 # left out of the BOM altogether
                 "no_pos": [],                 # left out of the placement (CPL) file
                 "values": {"R5": "10k"},      # Value override
                 "fields": {"R5": {"LCSC": "C25744"}}},   # any other field the symbol has
    }
             # Refs here are final refs (after sheet offsets). Variant names go in the
             # project file (schematic.variants); the overrides go into each symbol
             # instance. The default variant is the design as drawn.
    RENAMED = {"R7": "R4"}                     # optional; new ref -> ref it had when
             # first generated. Symbol UUIDs come from refs, so without this a renamed
             # part is a new symbol and sync_pcb.py replaces its placed footprint with a
             # fresh one below the board. Keep entries for good (chains map to the
             # first name: R4 -> R7 -> R9 is {"R9": "R4"}). In a sub-sheet it is the
             # sheet's "renamed" and uses the sheet's own refs (before the offset).

It writes <NAME>.kicad_sch (and one file per sub-sheet) next to the design file, and a
minimal .kicad_pro if there is none, normalises them with `kicad-cli sch upgrade`,
exports the netlist and compares every pin's net and every variant override with
the design, so a generator bug cannot silently change connectivity. Symbols are
copied verbatim from the libraries, each pin gets a 2.54 mm wire stub ending in a
label, hierarchical label or power symbol, and UUIDs are derived from reference
designators, so regenerating keeps every symbol's identity and its PCB footprint link.

Limits (extend before the real design needs them): no symbol rotation or mirroring,
no derived (extends) library symbols, De Morgan style 1 only, sheet pins on the
left edge only.
"""
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sexpr import block_end, child, children, parse, val  # noqa: E402

STOCK_SYMBOLS = r"C:\Program Files\KiCad\10.0\share\kicad\symbols"
NS = uuid.UUID("6f1d3c52-8a57-4b53-9c57-a1e5c0de0001")
G = 2.54
SHAPES = {"input", "output", "bidirectional", "tri_state", "passive"}

# Stub direction (schematic coords, y down) for each library pin angle: away from the body.
STUB = {0: (-1, 0), 180: (1, 0), 90: (0, 1), 270: (0, -1)}
LABEL_ANGLE = {(1, 0): (0, "left"), (-1, 0): (180, "right"), (0, -1): (90, "left"), (0, 1): (270, "right")}
ROT = {"down": {(0, 1): 0, (1, 0): 90, (0, -1): 180, (-1, 0): 270},
       "up": {(0, -1): 0, (-1, 0): 90, (0, 1): 180, (1, 0): 270}}


def kicad_cli():
    return shutil.which("kicad-cli") or r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"


def n(v):
    """Format a coordinate without float noise."""
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def esc(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def project_libs(project_dir):
    """Library nickname -> .kicad_sym path, from the project's sym-lib-table."""
    libs = {}
    table = os.path.join(project_dir, "sym-lib-table")
    if os.path.exists(table):
        with open(table, encoding="utf-8") as f:
            for lib in children(parse(f.read()), "lib"):
                uri = val(lib, "uri").replace("${KIPRJMOD}", project_dir)
                libs[val(lib, "name")] = os.path.normpath(uri)
    return libs


class LibSymbol:
    def __init__(self, path, lib, name):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        m = re.search(r'^\t\(symbol "%s"' % re.escape(name), text, re.M)
        if not m:
            sys.exit(f"error: symbol {lib}:{name} not found in {path}")
        block = text[m.start() + 1: block_end(text, m.start() + 1)]
        if "(extends " in block:
            sys.exit(f"error: {lib}:{name} is a derived symbol; flatten it first")
        self.lib_id = f"{lib}:{name}"
        self.embedded = block.replace(f'(symbol "{name}"', f'(symbol "{self.lib_id}"', 1)
        self.props = re.findall(r'\(property\s+"([^"]+)"\s+"((?:[^"\\]|\\.)*)"', block)
        # Pins live in the unit sub-symbols "<name>_<unit>_<style>": unit 0 is common to
        # every unit, style 0 is common to both De Morgan styles, style 2 is skipped.
        self.pins = {}  # number -> (x, y, angle, unit)
        for sm in re.finditer(r'\(symbol "%s_(\d+)_(\d+)"' % re.escape(name), block):
            unit, style = int(sm.group(1)), int(sm.group(2))
            if style == 2:
                continue
            sub = block[sm.start(): block_end(block, sm.start())]
            for p in re.finditer(r'\(pin \w+ \w+\s+\(at ([-\d.]+) ([-\d.]+) (\d+)\)\s+\(length [\d.]+\)'
                                 r'.*?\(number "([^"]*)"', sub, re.S):
                self.pins[p.group(4)] = (float(p.group(1)), float(p.group(2)), int(p.group(3)), unit)
        self.units = sorted({u for *_, u in self.pins.values() if u > 0}) or [1]

    def unit_pins(self, unit):
        """Pins drawn on one unit: its own plus the common (unit 0) ones."""
        return {num: (x, y, a) for num, (x, y, a, u) in self.pins.items() if u in (0, unit)}


def prop(name, value, x, y, hide=False, angle=0, raw=False):
    value = value if raw else esc(value)      # raw: text copied from a library, already escaped
    h = "\n\t\t\t(hide yes)" if hide else ""
    return (f'\t\t(property "{name}" "{value}"\n\t\t\t(at {n(x)} {n(y)} {angle}){h}\n'
            f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n')


def offset_ref(ref, offset):
    """R1 + 100 -> R101. Refs in a sheet placed with an offset must end in a number."""
    if not offset:
        return ref
    m = re.fullmatch(r"(.*?)(\d+)", ref)
    if not m:
        sys.exit(f"error: {ref}: a sheet placed with a reference offset needs numbered refs")
    return f"{m.group(1)}{int(m.group(2)) + offset}"


class Sheet:
    """One sheet definition: the root (key None) or an entry of SHEETS. One file."""

    def __init__(self, design, key, spec):
        self.design, self.key = design, key
        self.title = spec.get("title", design.title if key is None else key)
        self.parts = spec.get("parts", [])
        self.flags, self.notes = spec.get("flags", []), spec.get("notes", [])
        self.ports = spec.get("ports", {})
        self.instances = spec.get("sheets", [])
        self.renamed = spec.get("renamed", {})
        self.file = design.name + ("" if key is None else "_" + key) + ".kicad_sch"
        where = "root" if key is None else f"SHEETS[{key}]"
        refs = [p[0] for p in self.parts]
        dup = sorted({r for r in refs if refs.count(r) > 1})
        if dup:
            sys.exit(f"error: {where}: duplicate refs {', '.join(dup)}")
        unknown = sorted(set(self.renamed) - set(refs))
        if unknown:
            sys.exit(f"error: {where} RENAMED: {', '.join(unknown)} not in its parts")
        identities = [self.renamed.get(r, r) for r in refs]
        clash = sorted({i for i in identities if identities.count(i) > 1})
        if clash:
            sys.exit(f"error: {where} RENAMED: identity {', '.join(clash)} used by two parts "
                     "(a ref freed by a rename cannot be reused while the rename is listed)")
        for net, shape in self.ports.items():
            if shape not in SHAPES:
                sys.exit(f"error: {where}: port {net}: shape must be one of {', '.join(sorted(SHAPES))}")
            if net in design.rails:
                sys.exit(f"error: {where}: port {net} is a rail; rails are global and need no port")
        for p in self.parts:
            if len(p) not in (5, 6):
                sys.exit(f"error: {where}: {p[0]}: a part is (ref, symbol, position, value, nets[, fields])")

    def uid(self, *key):
        """Stable UUIDs, namespaced per sheet file. The root keeps the unprefixed keys
        it has always used, so a flat design's UUIDs never change."""
        if self.key is not None:
            key = ("sheet:" + self.key,) + key
        return str(uuid.uuid5(self.design.ns, "/".join(key)))

    def used_nets(self):
        nets = {net for p in self.parts for net in p[4].values() if net is not None}
        return nets | {net for inst in self.instances for net in inst[3].values()}


class Node:
    """One placed instance of a sheet: the root, or a sub-sheet at some path."""

    def __init__(self, sheet, uuids, names, offset, port_map, parent, page):
        self.sheet, self.uuids, self.names = sheet, uuids, names
        self.offset, self.port_map, self.parent, self.page = offset, port_map, parent, page
        self.path = "/" + "/".join(uuids)
        self.npwr = self.nflg = 0      # first #PWR / #FLG number used by this node

    def ref(self, local):
        return offset_ref(local, self.offset)

    def net_name(self, net):
        """The name KiCad gives a net used on this sheet instance."""
        rails = self.sheet.design.rails
        if net in rails:
            return net
        if net in self.sheet.ports:
            return self.parent.net_name(self.port_map[net])
        return "/" + "".join(nm + "/" for nm in self.names) + net


class Design:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        d = runpy.run_path(self.path)
        if "NAME" not in d or "PARTS" not in d:
            sys.exit(f"error: {path} must define NAME and PARTS")
        self.name = d["NAME"]
        self.title, self.rev = d.get("TITLE", self.name), str(d.get("REV", "0"))
        self.rails = d.get("RAILS", {"GND": ("GND", "down")})
        self.ns = uuid.uuid5(NS, self.name)
        self.libs = project_libs(self.dir)
        self.default_lib = next(iter(self.libs), None)
        self.syms = {}
        self.root = Sheet(self, None, {"parts": d["PARTS"], "flags": d.get("FLAGS", []), "notes": d.get("NOTES", []),
                                       "sheets": d.get("SHEET_INSTANCES", []), "renamed": d.get("RENAMED", {})})
        self.sheets = {None: self.root}
        for key, spec in d.get("SHEETS", {}).items():
            if not re.fullmatch(r"[A-Za-z0-9_]+", key):
                sys.exit(f"error: SHEETS: key {key!r} must be letters, digits or _ (it names a file)")
            self.sheets[key] = Sheet(self, key, spec)
        self.nodes = self.walk()
        for s in self.sheets.values():
            if s.key is not None and not any(nd.sheet is s for nd in self.nodes):
                sys.exit(f"error: SHEETS[{s.key}] is never placed")
            unused = sorted(set(s.ports) - s.used_nets())
            if unused:
                sys.exit(f"error: SHEETS[{s.key}]: port(s) {', '.join(unused)} not used by any part on the sheet")
        self.refs = {}                  # final ref -> (node, part)
        for nd in self.nodes:
            for p in nd.sheet.parts:
                r = nd.ref(p[0])
                if r in self.refs:
                    sys.exit(f"error: ref {r} appears twice after sheet offsets")
                self.refs[r] = (nd, p)
        self.variants = self.read_variants(d.get("VARIANTS", {}), self.refs)

    def walk(self):
        """Instance tree, depth first; page numbers in that order (root is page 1)."""
        ordered = []

        def visit(nd):
            ordered.append(nd)
            nd.page = len(ordered)
            names = [inst[0] for inst in nd.sheet.instances if inst]
            dup = sorted({x for x in names if names.count(x) > 1})
            if dup:
                sys.exit(f"error: sheet instance name(s) {', '.join(dup)} used twice on one sheet")
            for inst in nd.sheet.instances:
                if len(inst) != 5:
                    sys.exit(f"error: sheet instance {inst!r}: want (name, sheet, (x, y), {{port: net}}, ref offset)")
                name, key, _, port_map, offset = inst
                if not re.fullmatch(r"[A-Za-z0-9_]+", str(name)):
                    sys.exit(f"error: sheet instance name {name!r} must be letters, digits or _")
                if key is None or key not in self.sheets:
                    sys.exit(f"error: sheet instance {name}: no sheet {key!r} in SHEETS")
                sub = self.sheets[key]
                if set(port_map) != set(sub.ports):
                    sys.exit(f"error: sheet instance {name}: ports {sorted(port_map)} != sheet {key} ports {sorted(sub.ports)}")
                anc, a = [], nd
                while a is not None:
                    anc.append(a.sheet)
                    a = a.parent
                if sub in anc:
                    sys.exit(f"error: sheet instance {name}: sheet {key} contains itself")
                visit(Node(sub, nd.uuids + [nd.sheet.uid("sheet", name)], nd.names + [name],
                           nd.offset + offset, port_map, nd, 0))

        visit(Node(self.root, [self.root.uid("root")], [], 0, {}, None, 1))
        return ordered

    VARIANT_KEYS = {"description", "dnp", "no_bom", "no_pos", "values", "fields"}

    @staticmethod
    def read_variants(spec, refs):
        """VARIANTS -> {name: {"description", "dnp": set, "no_bom": set, "no_pos": set,
        "fields": {ref: {field: value}}}}, validated: kicad-cli silently treats an unknown
        variant name as the default, so a typo here must not get through."""
        out, refs = {}, set(refs)
        for name, v in spec.items():
            if not name or re.search(r'["\\\s]', name) or name.lower() == "default":
                sys.exit(f"error: VARIANTS: bad variant name {name!r} (no spaces or quotes; 'default' is reserved)")
            bad = set(v) - Design.VARIANT_KEYS
            if bad:
                sys.exit(f"error: VARIANTS[{name}]: unknown key(s) {', '.join(sorted(bad))}")
            fields = {}
            for ref, value in v.get("values", {}).items():
                fields.setdefault(ref, {})["Value"] = value
            for ref, f in v.get("fields", {}).items():
                for fname, value in f.items():
                    if fname in ("Reference", "Value"):
                        sys.exit(f"error: VARIANTS[{name}]: {ref}: set {fname} with 'values', not 'fields'"
                                 if fname == "Value" else f"error: VARIANTS[{name}]: the reference cannot vary")
                    fields.setdefault(ref, {})[fname] = value
            sets = {k: set(v.get(k, [])) for k in ("dnp", "no_bom", "no_pos")}
            unknown = sorted((set().union(*sets.values()) | set(fields)) - refs)
            if unknown:
                sys.exit(f"error: VARIANTS[{name}]: not in PARTS: {', '.join(unknown)}")
            if not (any(sets.values()) or fields):
                sys.exit(f"error: VARIANTS[{name}]: changes nothing")
            out[name] = {"description": v.get("description", ""), **sets, "fields": fields}
        return out

    def variant_blocks(self, ref, field_names):
        """The (variant ...) entries for one symbol instance, in KiCad's own order."""
        text = ""
        for name, v in self.variants.items():
            fields = v["fields"].get(ref, {})
            missing = sorted(set(fields) - set(field_names) - {"Value"})
            if missing:
                sys.exit(f"error: VARIANTS[{name}]: {ref} has no field(s) {', '.join(missing)}")
            lines = ([f'(dnp yes)'] if ref in v["dnp"] else []) + ([f'(in_bom no)'] if ref in v["no_bom"] else []) \
                + ([f'(in_pos_files no)'] if ref in v["no_pos"] else []) \
                + [f'(field\n(name "{esc(k)}")\n(value "{esc(val_)}")\n)' for k, val_ in fields.items()]
            if lines:
                text += f'\t\t\t\t\t(variant\n(name "{esc(name)}")\n' + "\n".join(lines) + '\n)\n'
        return text

    def lib(self, spec):
        libname, _, name = spec.rpartition(":")
        libname = libname or self.default_lib
        key = f"{libname}:{name}"
        if key not in self.syms:
            path = self.libs.get(libname) or os.path.join(STOCK_SYMBOLS, f"{libname}.kicad_sym")
            if not os.path.exists(path):
                sys.exit(f"error: library '{libname}' is not in sym-lib-table and not a stock KiCad library")
            self.syms[key] = LibSymbol(path, libname, name)
        return self.syms[key]

    # ---- writing ---------------------------------------------------------------

    def build_all(self):
        """{file name: text} for every sheet. Power and flag symbols are numbered
        across the whole design in page order, so their refs never repeat."""
        npwr = nflg = 0
        for nd in self.nodes:
            nd.npwr, nd.nflg = npwr, nflg
            c = SheetWriter(self, nd.sheet, [nd]).count()
            npwr, nflg = npwr + c[0], nflg + c[1]
        return {s.file: SheetWriter(self, s, [nd for nd in self.nodes if nd.sheet is s]).text()
                for s in self.sheets.values()}

    # ---- checking --------------------------------------------------------------

    def check_netlist(self):
        """Export the netlist with kicad-cli and compare it with the design."""
        sch = os.path.join(self.dir, self.root.file)
        out = os.path.join(self.dir, "build", self.name + ".net")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        res = subprocess.run([kicad_cli(), "sch", "export", "netlist", "--format", "kicadsexpr", "-o", out, sch],
                             capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(f"error: netlist export failed:\n{res.stdout}{res.stderr}")
        with open(out, encoding="utf-8") as f:
            tree = parse(f.read())
        got = {}
        for net in children(next(c for c in tree if isinstance(c, list) and c[0] == "nets"), "net"):
            for node in children(net, "node"):
                got[(val(node, "ref"), val(node, "pin"))] = val(net, "name")
        want, nc = {}, set()
        for ref, (nd, p) in self.refs.items():
            for pin, net in p[4].items():
                if net is None:
                    nc.add((ref, pin))
                else:
                    want[(ref, pin)] = nd.net_name(net)
        bad = [f"{r}.{p}: want {want.get((r, p))}, got {got.get((r, p))}"
               for r, p in sorted((set(want) | set(got)) - nc) if want.get((r, p)) != got.get((r, p))]
        if bad:
            sys.exit("error: netlist differs from the design file:\n  " + "\n  ".join(bad))
        bad = self.check_variants(tree)
        if bad:
            sys.exit("error: netlist variants differ from the design file:\n  " + "\n  ".join(bad))
        sheets = f" on {len(self.nodes)} sheet instances" if len(self.nodes) > 1 else ""
        print(f"netlist ok: {len(want)} pins on {len(set(want.values()))} nets{sheets} match the design file"
              + (f"; {len(self.variants)} variant(s) match" if self.variants else ""))

    def check_variants(self, tree):
        """The netlist lists every variant's overrides per component (see netlist_variants)."""
        got = netlist_variants(tree)
        names = [val(v, "name") for v in children(child(tree, "variants") or [], "variant")]
        # (the netlist sorts them by name)
        bad = [] if sorted(names) == sorted(self.variants) else [f"project variants {names} != design {list(self.variants)}"]
        for vname, v in self.variants.items():
            for ref in self.refs:
                want = {"dnp": ref in v["dnp"], "exclude_from_bom": ref in v["no_bom"],
                        "exclude_from_pos_files": ref in v["no_pos"], "fields": v["fields"].get(ref, {})}
                have = got.get(ref, {}).get(vname, {"dnp": False, "exclude_from_bom": False,
                                                     "exclude_from_pos_files": False, "fields": {}})
                if have != want:
                    bad.append(f"{vname} {ref}: want {want}, got {have}")
        return bad


class SheetWriter:
    """Writes one sheet file. `nodes` are the places the sheet is used; every symbol
    gets one instance entry (path, reference, unit, variants) per node."""

    def __init__(self, design, sheet, nodes):
        self.d, self.s, self.nodes = design, sheet, nodes
        self.body, self.ipwr, self.iflg = [], 0, 0

    def count(self):
        self.text()
        return self.ipwr, self.iflg

    def instances(self, refs, unit, variants):
        """refs: one final ref per node (same order)."""
        out = ""
        for nd, ref in zip(self.nodes, refs):
            out += (f'\t\t\t\t(path "{nd.path}"\n'
                    f'\t\t\t\t\t(reference "{ref}")\n\t\t\t\t\t(unit {unit})\n{variants(nd, ref)}\t\t\t\t)\n')
        return f'\t\t(instances\n\t\t\t(project "{self.d.name}"\n{out}\t\t\t)\n\t\t)\n'

    def symbol(self, sym, key, refs, x, y, rot, props_text, unit=1, variants=lambda nd, ref: ""):
        uid = self.s.uid
        pins = "".join(f'\t\t(pin "{num}"\n\t\t\t(uuid "{uid(key, "pin", num)}")\n\t\t)\n' for num in sym.pins)
        return (f'\t(symbol\n\t\t(lib_id "{sym.lib_id}")\n\t\t(at {n(x)} {n(y)} {rot})\n\t\t(unit {unit})\n'
                f'\t\t(exclude_from_sim no)\n\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(dnp no)\n'
                f'\t\t(uuid "{uid(key)}")\n{props_text}{pins}'
                + self.instances(refs, unit, variants) + '\t)\n')

    def wire(self, x1, y1, x2, y2, key):
        return (f'\t(wire\n\t\t(pts\n\t\t\t(xy {n(x1)} {n(y1)}) (xy {n(x2)} {n(y2)})\n\t\t)\n'
                f'\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type default)\n\t\t)\n\t\t(uuid "{self.s.uid("wire", key)}")\n\t)\n')

    def rail(self, net, x, y, d, key):
        self.ipwr += 1
        symname, points = self.d.rails[net]
        s = self.d.lib(f"power:{symname}")
        refs = [f"#PWR{nd.npwr + self.ipwr:02d}" for nd in self.nodes]
        # Text runs along the stub (file angle 90 reads vertical on an unrotated symbol
        # and horizontal on one rotated 90/270), so rails on neighbouring pins don't overlap.
        p = (prop("Reference", refs[0], x, y, hide=True)
             + prop("Value", net, x + d[0] * 6.35, y + d[1] * 6.35, angle=90)
             + prop("Footprint", "", x, y, hide=True) + prop("Datasheet", "", x, y, hide=True)
             + prop("Description", "", x, y, hide=True))
        self.body.append(self.symbol(s, f"#PWR/{key}", refs, x, y, ROT[points][d], p))

    def terminal(self, net, ex, ey, d, key, label_key):
        """End of a wire stub: power symbol, hierarchical label or local label."""
        if net in self.d.rails:
            self.rail(net, ex, ey, d, key)
            return
        angle, just = LABEL_ANGLE[d]
        effects = (f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n'
                   f'\t\t\t(justify {just}{"" if net in self.s.ports else " bottom"})\n\t\t)\n')
        if net in self.s.ports:
            self.body.append(f'\t(hierarchical_label "{esc(net)}"\n\t\t(shape {self.s.ports[net]})\n'
                             f'\t\t(at {n(ex)} {n(ey)} {angle})\n{effects}'
                             f'\t\t(uuid "{self.s.uid("hlabel", *label_key)}")\n\t)\n')
        else:
            self.body.append(f'\t(label "{esc(net)}"\n\t\t(at {n(ex)} {n(ey)} {angle})\n{effects}'
                             f'\t\t(uuid "{self.s.uid("label", *label_key)}")\n\t)\n')

    def part(self, p):
        ref, spec, pos, value, nets = p[:5]
        extra = p[5] if len(p) > 5 else {}
        s = self.d.lib(spec)
        where = f"{ref}" if self.s.key is None else f"SHEETS[{self.s.key}] {ref}"
        if set(nets) != set(s.pins):
            sys.exit(f"error: {where}: symbol pins {sorted(s.pins)} != pins given {sorted(nets)}")
        multi = len(s.units) > 1
        if multi:
            if not isinstance(pos, dict) or set(pos) != set(s.units):
                sys.exit(f"error: {where}: {s.lib_id} has units {s.units}; give a position for each: {{unit: (x, y)}}")
            placements = sorted(pos.items())
        else:
            if isinstance(pos, dict):
                sys.exit(f"error: {where}: {s.lib_id} has one unit; give its position as (x, y)")
            placements = [(s.units[0], pos)]
        identity = self.s.renamed.get(ref, ref)
        refs = [nd.ref(ref) for nd in self.nodes]
        field_names = [k for k, _ in s.props] + list(extra)
        unknown_extra = sorted(set(extra) & {"Reference", "Value"})
        if unknown_extra:
            sys.exit(f"error: {where}: set {', '.join(unknown_extra)} in the part tuple, not its field dict")
        for unit, (x, y) in placements:
            pins = s.unit_pins(unit)
            ys = [py for _, py, _ in pins.values()] or [0]
            top, bottom = y - max(ys) - 3.81, y - min(ys) + 3.81
            if any(a == 270 for _, _, a in pins.values()):   # stubs go up: put the text below
                top = y + 10.16
            props, seen = "", set()
            for pname, pval in s.props:
                if pname == "Reference":
                    props += prop(pname, refs[0], x, top - 1.905)
                elif pname == "Value":
                    props += prop(pname, value, x, top)
                elif pname in extra:
                    props += prop(pname, extra[pname], x, bottom, hide=True)
                elif not pname.startswith("ki_"):
                    props += prop(pname, pval, x, bottom, hide=True, raw=True)
                seen.add(pname)
            for pname, pval in extra.items():
                if pname not in seen:
                    props += prop(pname, pval, x, bottom, hide=True)
            key = identity if unit == s.units[0] else f"{identity}/unit{unit}"
            self.body.append(self.symbol(s, key, refs, x, y, 0, props, unit,
                                         lambda nd, r: self.d.variant_blocks(r, field_names)))
            for num, (px, py, ang) in pins.items():
                d = STUB[ang]
                ax, ay = x + px, y - py
                net = nets[num]
                # The first unit keeps the keys a single-unit part has always used; a
                # common pin repeated on a later unit gets "@unit" so its UUIDs differ.
                pin_key = num if unit == s.units[0] else f"{num}@{unit}"
                if net is None:
                    self.body.append(f'\t(no_connect\n\t\t(at {n(ax)} {n(ay)})\n'
                                     f'\t\t(uuid "{self.s.uid("nc", ref, pin_key)}")\n\t)\n')
                    continue
                ex, ey = ax + d[0] * G, ay + d[1] * G
                tag = f"{ref}.{pin_key}"
                self.body.append(self.wire(ax, ay, ex, ey, tag))
                self.terminal(net, ex, ey, d, tag, (ref, pin_key))

    def sheet_symbol(self, inst):
        """A placed sub-sheet: the box, a pin per port on its left edge, and a stub from
        each pin to the parent net (label, hierarchical label or power symbol)."""
        name, key, (x, y), port_map, _ = inst
        sub = self.d.sheets[key]
        ports = sorted(sub.ports)
        w, h = 25.4, max(10.16, G * (len(ports) + 1))
        uuid_ = self.s.uid("sheet", name)
        pins = ""
        for i, net in enumerate(ports):
            py = y + G * (i + 1)
            pins += (f'\t\t(pin "{esc(net)}" {sub.ports[net]}\n\t\t\t(at {n(x)} {n(py)} 180)\n'
                     f'\t\t\t(uuid "{self.s.uid("sheetpin", name, net)}")\n'
                     f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t)\n'
                     f'\t\t\t\t(justify left)\n\t\t\t)\n\t\t)\n')
            tag = f"sheet.{name}.{net}"
            self.body.append(self.wire(x, py, x - G, py, tag))
            self.terminal(port_map[net], x - G, py, (-1, 0), tag, ("sheet", name, net))
        inst_paths = "".join(f'\t\t\t\t(path "{nd.path}"\n\t\t\t\t\t(page "{self.child_page(nd, name)}")\n\t\t\t\t)\n'
                             for nd in self.nodes)
        self.body.append(
            f'\t(sheet\n\t\t(at {n(x)} {n(y)})\n\t\t(size {n(w)} {n(h)})\n\t\t(exclude_from_sim no)\n'
            f'\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(dnp no)\n'
            f'\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type solid)\n\t\t)\n\t\t(fill\n\t\t\t(color 0 0 0 0.0000)\n\t\t)\n'
            f'\t\t(uuid "{uuid_}")\n'
            + prop("Sheetname", name, x, y - 0.7).replace("(size 1.27 1.27)\n\t\t\t\t)", "(size 1.27 1.27)\n\t\t\t\t)\n\t\t\t\t(justify left bottom)")
            + prop("Sheetfile", sub.file, x, y + h + 0.6).replace("(size 1.27 1.27)\n\t\t\t\t)", "(size 1.27 1.27)\n\t\t\t\t)\n\t\t\t\t(justify left top)")
            + pins + f'\t\t(instances\n\t\t\t(project "{self.d.name}"\n{inst_paths}\t\t\t)\n\t\t)\n\t)\n')

    def child_page(self, parent_node, name):
        uid = parent_node.sheet.uid("sheet", name)
        return next(nd.page for nd in self.d.nodes if nd.parent is parent_node and nd.uuids[-1] == uid)

    def text(self):
        self.body, self.ipwr, self.iflg = [], 0, 0
        for p in self.s.parts:
            self.part(p)
        for inst in self.s.instances:
            self.sheet_symbol(inst)
        for i, (net, (x, y)) in enumerate(self.s.flags, 1):
            local = net not in self.d.rails
            if local:
                used = ({v for part in self.s.parts for v in part[4].values()}
                        | {v for inst in self.s.instances for v in inst[3].values()})
                if net not in used:
                    sys.exit(f"error: FLAGS: {net} is neither in RAILS nor a net on this sheet")
            self.iflg += 1
            f = self.d.lib("power:PWR_FLAG")
            refs = [f"#FLG{nd.nflg + self.iflg:02d}" for nd in self.nodes]
            p = (prop("Reference", refs[0], x, y - 5.08, hide=True) + prop("Value", "PWR_FLAG", x, y - 3.81)
                 + prop("Footprint", "", x, y, hide=True) + prop("Datasheet", "", x, y, hide=True)
                 + prop("Description", "", x, y, hide=True))
            self.body.append(self.symbol(f, f"#FLG{i:02d}", refs, x, y, 0, p))
            self.body.append(self.wire(x, y, x + 2 * G, y, f"flag.{net}"))
            if local:      # a local net behind a passive part (bead, shunt, RC resistor)
                self.terminal(net, x + 2 * G, y, (1, 0), f"flag.{net}", ("flag", net))
            else:
                self.rail(net, x + 2 * G, y, (0, 1) if self.d.rails[net][1] == "down" else (0, -1), f"flag.{net}")
        for i, (x, y, text) in enumerate(self.s.notes):
            self.body.append(f'\t(text "{esc(text)}"\n\t\t(exclude_from_sim no)\n\t\t(at {n(x)} {n(y)} 0)\n\t\t(effects\n'
                             f'\t\t\t(font\n\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n\t\t\t(justify left top)\n\t\t)\n'
                             f'\t\t(uuid "{self.s.uid("note", str(i))}")\n\t)\n')
        used = []
        for blk in self.body:
            m = re.match(r'\t\(symbol\n\t\t\(lib_id "([^"]+)"', blk)
            if m and m.group(1) not in used:
                used.append(m.group(1))
        embedded = "".join("\t\t" + self.d.syms[k].embedded.replace("\n", "\n\t") + "\n"
                           for k in self.d.syms if k in used)
        root = self.s.key is None
        file_uuid = self.s.uid("root") if root else self.s.uid("file")
        title = self.d.title if root else self.s.title
        return (f'(kicad_sch\n\t(version 20260306)\n\t(generator "eeschema")\n\t(generator_version "10.0")\n'
                f'\t(uuid "{file_uuid}")\n\t(paper "A4")\n'
                f'\t(title_block\n\t\t(title "{esc(title)}")\n\t\t(rev "{esc(self.d.rev)}")\n'
                f'\t\t(comment 1 "Generated by scripts/gen_schematic.py from {os.path.basename(self.d.path)}'
                f' - do not edit by hand")\n\t)\n'
                f'\t(lib_symbols\n{embedded}\t)\n' + "".join(self.body)
                + ('\t(sheet_instances\n\t\t(path "/"\n\t\t\t(page "1")\n\t\t)\n\t)\n' if root else '')
                + '\t(embedded_fonts no)\n)\n')


def netlist_variants(tree):
    """{ref: {variant: {"dnp", "exclude_from_bom", "exclude_from_pos_files": bool,
    "fields": {name: value}}}} from a kicadsexpr netlist. KiCad writes, per component:
        (variants (variant (name "LITE") (property (name "dnp") (value "1"))
                           (fields (field (name "Value") "DNP"))))
    Shared with scripts/sync_pcb.py, which copies these onto the board."""
    out = {}
    for c in children(child(tree, "components"), "comp"):
        for v in children(child(c, "variants") or [], "variant"):
            props = {val(p, "name"): val(p, "value") == "1" for p in children(v, "property")}
            fields = {val(f, "name"): (f[2] if len(f) > 2 else "") for f in children(child(v, "fields") or [], "field")}
            out.setdefault(val(c, "ref"), {})[val(v, "name")] = {
                "dnp": props.get("dnp", False), "exclude_from_bom": props.get("exclude_from_bom", False),
                "exclude_from_pos_files": props.get("exclude_from_pos_files", False), "fields": fields}
    return out


def write_project(d):
    """Create the .kicad_pro if missing (pcbnew fills in the rest when the board is first
    saved) and set schematic.variants, where KiCad 10 keeps the variant names."""
    pro = os.path.join(d.dir, d.name + ".kicad_pro")
    data = {"meta": {"filename": d.name + ".kicad_pro", "version": 1}}
    if os.path.exists(pro):
        with open(pro, encoding="utf-8") as f:
            data = json.load(f)
    want = [{"name": k, "description": v["description"]} for k, v in d.variants.items()]
    if os.path.exists(pro) and data.get("schematic", {}).get("variants", []) == want:
        return
    data.setdefault("schematic", {})["variants"] = want
    with open(pro, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def main(path):
    d = Design(path)
    write_project(d)
    files = d.build_all()
    for name, text in files.items():
        with open(os.path.join(d.dir, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    for name in files:   # upgrade each file on its own: KiCad normalises the one it is given
        res = subprocess.run([kicad_cli(), "sch", "upgrade", "--force", os.path.join(d.dir, name)],
                             capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(f"error: generated schematic {name} does not load:\n{res.stdout}{res.stderr}")
    print(f"wrote {', '.join(os.path.join(d.dir, f) for f in files)}")
    d.check_netlist()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    main(sys.argv[1])

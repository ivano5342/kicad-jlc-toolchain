"""Scripted "Update PCB from Schematic" (kicad-cli has no such command).

    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/sync_pcb.py <board.kicad_pcb> [--size 60x40] [--layers 2|4]

The schematic is the .kicad_sch with the same name next to the board.

1. kicad-cli exports the schematic netlist (kicadsexpr) to <project>/build/.
2. The board is loaded, or created if missing: --layers copper layers (default: "layers"
   in hwproject.json, else 4), JLC rules and stackup from scripts/apply_jlc_rules.py, and a rectangular outline of --size mm with its
   top-left corner at ORIGIN (replace the outline later; the sync never touches it).
3. Footprints are matched to symbols by symbol UUID (the footprint's path), like
   KiCad does: missing ones are loaded from the libraries in the project's
   fp-lib-table and parked below the board, existing ones keep their position, ones
   with no symbol are deleted. Reference, value, fields, DNP/BOM flags and every
   pad's net, pin name and pin type are then set from the netlist, and so are the
   variants (SKUs): the board's variant list and each footprint's per-variant DNP,
   BOM, position-file and field overrides, with stale ones deleted.
4. `scripts/drc.sh` (schematic parity) is the independent check of the result.

Run it with the board closed in KiCad (SWIG pcbnew, offline). What it does not do:
  * replace a footprint whose library footprint or footprint name changed (reported
    as "changed"; delete it from the board and re-run);
  * touch tracks or zones (after a net rename, re-route that net).
"""
import argparse
import os
import re
import subprocess
import sys
import zlib

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply_jlc_rules  # noqa: E402
import project  # noqa: E402
from drc_variants import variant_names  # noqa: E402
from gen_schematic import netlist_variants  # noqa: E402
from sexpr import child, children, parse, val  # noqa: E402

ORIGIN = (100.0, 100.0)   # board top-left corner on the page, mm
STOCK_FOOTPRINTS = r"C:\Program Files\KiCad\10.0\share\kicad\footprints"
MM = pcbnew.FromMM


def seed_uuids(tool, pcb, key=None):
    """Make the UUIDs this process creates repeatable. Each tool that adds items to a
    board in its own process passes its own name, so the sequences never overlap;
    key (a reference, say) starts a separate sequence for one item.
    Use only on a board this run created (or for items on a board rebuilt from
    nothing every time), never to add items to a board that is edited by hand."""
    tag = f"{tool}:{os.path.basename(pcb)}" + (f":{key}" if key is not None else "")
    pcbnew.KIID.SeedGenerator(zlib.crc32(tag.encode()))


def footprint_libs(project_dir):
    """Library nickname -> .pretty folder, from the project's fp-lib-table."""
    table = os.path.join(project_dir, "fp-lib-table")
    if not os.path.exists(table):
        sys.exit(f"error: {table} not found (run scripts/link_lib.py on the project folder)")
    with open(table, encoding="utf-8") as f:
        tree = parse(f.read())
    # ${KIPRJMOD} and KiCad's stock-library variable; anything else must be set in
    # the environment, and an unresolved one is an error rather than a missing part.
    env = {"KIPRJMOD": project_dir,
           "KICAD10_FOOTPRINT_DIR": os.environ.get("KICAD10_FOOTPRINT_DIR", STOCK_FOOTPRINTS)}
    out = {}
    for lib in children(tree, "lib"):
        uri = re.sub(r"\$\{(\w+)\}", lambda m: env.get(m.group(1)) or os.environ.get(m.group(1), m.group(0)),
                     val(lib, "uri"))
        if "${" in uri:
            sys.exit(f"error: {table}: cannot resolve {val(lib, 'uri')}")
        out[val(lib, "name")] = os.path.normpath(uri)
    return out


def read_netlist(sch, net_path):
    os.makedirs(os.path.dirname(net_path), exist_ok=True)
    res = subprocess.run([apply_jlc_rules.kicad_cli(), "sch", "export", "netlist", "--format", "kicadsexpr",
                          "-o", net_path, sch], capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"error: netlist export failed:\n{res.stdout}{res.stderr}")
    with open(net_path, encoding="utf-8") as f:
        tree = parse(f.read())
    comps = {}
    for c in children(child(tree, "components"), "comp"):
        fields = {val(f, "name"): (f[2] if len(f) > 2 else "") for f in children(child(c, "fields") or [], "field")}
        props = {val(p, "name"): val(p, "value") for p in children(c, "property")}
        path = val(child(c, "sheetpath"), "tstamps", "/").rstrip("/") + "/" + val(c, "tstamps")
        comps[val(c, "ref")] = {
            "value": val(c, "value"), "footprint": val(c, "footprint"), "path": path,
            "datasheet": val(c, "datasheet"), "description": val(c, "description"),
            "fields": fields, "dnp": "dnp" in props, "no_bom": "exclude_from_bom" in props,
            "sheetname": props.get("Sheetname", ""), "sheetfile": props.get("Sheetfile", ""),
        }
    pads = {}  # (ref, pad number) -> (net name, pin function, pin type)
    for net in children(child(tree, "nets"), "net"):
        for node in children(net, "node"):
            pads[(val(node, "ref"), val(node, "pin"))] = (val(net, "name"), val(node, "pinfunction"), val(node, "pintype"))
    variants = {val(v, "name"): val(v, "description") or "" for v in children(child(tree, "variants") or [], "variant")}
    per_ref = netlist_variants(tree)
    for ref, vs in per_ref.items():
        unknown = sorted(set(vs) - set(variants))
        if unknown:   # kicad-cli would treat these as the default variant without a word
            sys.exit(f"error: {ref} has overrides for variant(s) not in the project: {', '.join(unknown)}")
    return comps, pads, variants, per_ref


def sync_variants(board, pcb, variants, per_ref, fps, created):
    """Board variant list = the schematic's; every footprint gets exactly the overrides
    the netlist gives it (stale ones are deleted). Returns change lines."""
    changes = []
    old = [] if created else variant_names(pcb)   # GetVariantNames() is unusable from SWIG
    for name in old:
        if name not in variants:
            board.DeleteVariant(name)
            changes.append(f"variant {name}: removed")
    for name, desc in variants.items():
        if not board.HasVariant(name):
            board.AddVariant(name)
            changes.append(f"variant {name}: added")
        board.SetVariantDescription(name, desc)
    for ref, fp in fps.items():
        want = per_ref.get(ref, {})
        for name in set(old) | set(variants):
            if name not in want:
                if fp.HasVariant(name):
                    fp.DeleteVariant(name)
                    changes.append(f"{ref}: {name} overrides removed")
                continue
            w = want[name]
            v = pcbnew.FOOTPRINT_VARIANT(name)
            v.SetDNP(w["dnp"])
            v.SetExcludedFromBOM(w["exclude_from_bom"])
            v.SetExcludedFromPosFiles(w["exclude_from_pos_files"])
            for fname, text in w["fields"].items():
                v.SetFieldValue(fname, text)
            if not fp.HasVariant(name):
                changes.append(f"{ref}: {name} overrides added")
            fp.SetVariant(v)
    return changes


def new_board(path, size, layers):
    apply_jlc_rules.profile(layers)
    board = pcbnew.NewBoard(path)
    board.SetCopperLayerCount(layers)
    board.SetEnabledLayers(board.GetEnabledLayers())
    board.GetDesignSettings().SetBoardThickness(MM(1.6))
    applied, skipped = apply_jlc_rules.apply(board)
    print(f"new board: {layers} layers, {size[0]:g} x {size[1]:g} mm, {len(applied)} JLC constraints"
          + (f", NOT set: {skipped}" if skipped else ""))
    rect = pcbnew.PCB_SHAPE(board)
    rect.SetShape(pcbnew.SHAPE_T_RECT)
    rect.SetStart(pcbnew.VECTOR2I(MM(ORIGIN[0]), MM(ORIGIN[1])))
    rect.SetEnd(pcbnew.VECTOR2I(MM(ORIGIN[0] + size[0]), MM(ORIGIN[1] + size[1])))
    rect.SetLayer(pcbnew.Edge_Cuts)
    rect.SetWidth(MM(0.05))
    board.Add(rect)
    return board


def set_field(fp, name, text):
    if not fp.HasField(name):
        fp.SetField(name, text)
        f = fp.GetField(name)
        f.SetVisible(False)
        f.SetLayer(pcbnew.F_Fab)
        f.SetPosition(fp.GetPosition())
    else:
        fp.GetField(name).SetText(text)


def sync(pcb, size, layers=None):
    """Sync, and leave no file behind if a board this run created is not finished:
    pcbnew.NewBoard() writes an empty 2-layer stub at once, and a re-run would load
    that stub as an existing board (no outline, no JLC rules, no stackup)."""
    pcb = os.path.abspath(pcb)
    existed = os.path.exists(pcb)
    try:
        _sync(pcb, size, layers)
    except BaseException:
        if not existed and os.path.exists(pcb):
            os.remove(pcb)
        raise


def _sync(pcb, size, layers):
    project_dir, name = os.path.dirname(pcb), os.path.basename(pcb)[:-len(".kicad_pcb")]
    sch = os.path.join(project_dir, name + ".kicad_sch")
    if not os.path.exists(sch):
        sys.exit(f"error: {sch} not found")
    libs = footprint_libs(project_dir)
    comps, pad_nets, variants, per_ref = read_netlist(sch, os.path.join(project_dir, "build", name + ".net"))

    created = not os.path.exists(pcb)
    if created and size is None:
        sys.exit(f"error: {pcb} does not exist; pass --size WxH (mm) to create it")
    if created:
        # A board built from nothing gets repeatable UUIDs, so rebuilding it (as
        # a project build script does) gives a byte-identical file instead of a reshuffled
        # one: KiCad saves footprints sorted by UUID. Only on create: on an existing
        # board a replayed sequence could collide with items already there.
        seed_uuids("sync_pcb", pcb)
    board = new_board(pcb, size, layers or project.config()["layers"]) if created else pcbnew.LoadBoard(pcb)

    nets = {}
    for netname in sorted({n for n, _, _ in pad_nets.values()}):
        net = board.FindNet(netname)
        if net is None:
            net = pcbnew.NETINFO_ITEM(board, netname)
            board.Add(net)
        nets[netname] = net

    by_path = {fp.GetPath().AsString(): fp for fp in board.GetFootprints()}
    wanted = {c["path"] for c in comps.values()}
    added, removed, changed = [], [], []

    for path, fp in by_path.items():
        if path not in wanted:
            removed.append(fp.GetReference())
            # Delete(), never Remove(): once an item taken out with Remove() is
            # garbage-collected, later pcbnew calls return untyped SwigPyObject.
            board.Delete(fp)

    bb = board.GetBoardEdgesBoundingBox()
    park_x, park_y = pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetBottom()) + 8
    for ref in sorted(comps):
        c = comps[ref]
        lib, _, fpname = c["footprint"].partition(":")
        fp = by_path.get(c["path"])
        if fp is not None and fp.GetFPIDAsString() != c["footprint"]:
            changed.append(f"{ref}: footprint {fp.GetFPIDAsString()} -> {c['footprint']} (delete it and re-run)")
        if fp is None:
            if lib not in libs:
                sys.exit(f"error: {ref}: footprint library '{lib}' is not in the project's fp-lib-table")
            fp = pcbnew.FootprintLoad(libs[lib], fpname)
            if fp is None:
                sys.exit(f"error: {ref}: footprint {c['footprint']} not found")
            if created:
                # The first load from a library parses every footprint in its folder,
                # each taking UUIDs from the generator, so the loaded copy's UUIDs
                # depended on what else the library held: adding a part to lib/ then
                # reordered every board's footprints (saved sorted by UUID) and so its
                # routing. Re-seed per reference and duplicate (fresh UUIDs for the
                # footprint and all its children): they now depend on board and ref only.
                seed_uuids("sync_pcb", pcb, ref)
                fp = fp.Duplicate(False).Cast()
            fp.SetFPID(pcbnew.LIB_ID(lib, fpname))
            fp.SetPath(pcbnew.KIID_PATH(c["path"]))
            # Park in a row below the board, each part clear of the last: spacing by
            # its own extent (a fixed pitch let a USB-C courtyard overlap its neighbour).
            bb = fp.GetBoundingBox(False)
            left, width = pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetWidth())
            fp.SetPosition(pcbnew.VECTOR2I(MM(park_x - left), MM(park_y - pcbnew.ToMM(bb.GetTop()))))
            park_x += width + 2
            board.Add(fp)
            added.append(ref)
        if ref not in added and fp.GetReference() != ref:
            changed.append(f"{ref}: reference {fp.GetReference()} -> {ref}")
        fp.SetReference(ref)
        fp.SetValue(c["value"])
        fp.SetSheetname(c["sheetname"])
        fp.SetSheetfile(c["sheetfile"])
        fp.SetDNP(c["dnp"])
        fp.SetExcludedFromBOM(c["no_bom"])
        set_field(fp, "Datasheet", c["datasheet"])
        set_field(fp, "Description", c["description"])
        for fname, text in c["fields"].items():
            if fname not in ("Footprint", "Datasheet", "Description", "Reference", "Value"):
                set_field(fp, fname, text)
        for pad in fp.Pads():
            hit = pad_nets.get((ref, pad.GetNumber()))
            if hit is None:
                pad.SetNetCode(0)
                continue
            netname, func, ptype = hit
            if pad.GetNetname() != netname:
                if ref not in added:
                    changed.append(f"{ref}.{pad.GetNumber()}: net {pad.GetNetname() or '-'} -> {netname}")
                pad.SetNet(nets[netname])
            pad.SetPinFunction(func)
            pad.SetPinType(ptype)

    fps = {fp.GetReference(): fp for fp in board.GetFootprints()}
    variant_changes = sync_variants(board, pcb, variants, per_ref, fps, created)
    changed += [] if created else variant_changes

    pcbnew.SaveBoard(pcb, board)
    if created:
        apply_jlc_rules.write_stackup(pcb)
    print(f"{pcb}: {len(comps)} footprints, {len(nets)} nets, {len(variants)} variant(s); "
          f"added {len(added)}, removed {len(removed)}, changed {len(changed)}")
    for line in changed:
        print("  changed:", line)
    if removed:
        print("  removed:", ", ".join(removed))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("--size", help="WxH in mm; required only when the board does not exist yet")
    ap.add_argument("--layers", type=int, choices=(2, 4),
                    help="copper layers for a new board (default: hwproject.json, else 4)")
    args = ap.parse_args()
    size = tuple(float(v) for v in args.size.lower().split("x")) if args.size else None
    sync(args.board, size, args.layers)

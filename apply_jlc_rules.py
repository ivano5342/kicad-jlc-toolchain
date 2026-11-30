"""Apply JLCPCB minimums and a JLC stackup to a 2- or 4-layer board.

Run with KiCad's bundled Python (it provides pcbnew), with KiCad closed or the
board not open:
    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/apply_jlc_rules.py <board.kicad_pcb>

The profile follows the board's copper layer count (PROFILES below):
  4 layers  JLC multilayer minimums, JLC04161H-7628 stackup (capabilities and impedance
            pages, checked 2026-11-10)
  2 layers  JLC 1-2 layer minimums, 1.6 mm FR-4, 1 oz outer (capabilities page, checked
            2026-11-29). The dielectric Dk is a nominal FR-4 value, not from JLC: the
            2-layer service has no controlled-impedance stackup.
Keep in sync with "Fab constraints" in README.md. The constraints are the
fab's absolute minimums; the netclass defaults below are deliberately looser for
normal routing.

Two parts, because the SWIG bindings cannot do both:
  apply(board)          constraints + default netclass, on a loaded pcbnew board
                        (SaveBoard then writes them into the .kicad_pro)
  write_stackup(path)   the physical stackup. pcbnew returns BOARD_STACKUP as an
                        opaque object, so the (stackup ...) block is inserted into
                        the saved file as text and the file is round-tripped through
                        `kicad-cli pcb upgrade`, which validates and normalises it.
                        Idempotent: an existing stackup block is replaced.
"""
import os
import re
import shutil
import subprocess
import sys

MM = None  # set on first use, so write_stackup() also works without pcbnew

# Board-wide minimum constraints (Board Setup > Design Rules > Constraints), mm.
CONSTRAINTS = {
    "m_MinClearance": 0.09,
    "m_TrackMinWidth": 0.09,
    "m_ViasMinSize": 0.25,           # via pad diameter
    "m_MinThroughDrill": 0.15,
    "m_ViasMinAnnularWidth": 0.05,   # (0.25 - 0.15) / 2
    "m_HoleToHoleMin": 0.20,
    "m_HoleClearance": 0.20,
    "m_CopperEdgeClearance": 0.30,   # JLC min 0.2; 0.3 leaves margin for V-score/routing
    "m_SolderMaskMinWidth": 0.10,    # mask sliver/dam, green
    "m_MinSilkTextHeight": 1.0,
    "m_MinSilkTextThickness": 0.15,
}

# Default netclass: comfortable values well above the minimums, mm.
DEFAULT_NETCLASS = {
    "Clearance": 0.15,
    "TrackWidth": 0.20,
    "ViaDiameter": 0.45,
    "ViaDrill": 0.25,
}

# JLC04161H-7628, 1.6 mm (README.md "Fab constraints").
CU_OUTER, CU_INNER = 0.035, 0.0152
PREPREG, PREPREG_DK = 0.2104, 4.4      # 7628
CORE, CORE_DK = 1.065, 4.6
MASK = 0.01

# JLC 1-2 layer, 1 oz: track/space 0.10/0.10 (multilayer 0.09); via 0.15/0.25 and
# hole-to-hole 0.20 as multilayer. PTH annular ring 0.18 min (0.25 recommended): the
# via annular constraint below does not cover it (vias stay at (0.25 - 0.15) / 2).
CONSTRAINTS_2L = dict(CONSTRAINTS, m_MinClearance=0.10, m_TrackMinWidth=0.10)
CORE_2L, CORE_2L_DK = round(1.6 - 2 * CU_OUTER - 2 * MASK, 4), 4.5   # Dk nominal

PROFILES = {
    4: {"name": "JLC04161H-7628", "constraints": CONSTRAINTS},
    2: {"name": "JLC 2-layer 1.6 mm FR-4", "constraints": CONSTRAINTS_2L},
}


def profile(layers):
    if layers not in PROFILES:
        sys.exit(f"error: {layers} copper layers: no JLC profile (have {sorted(PROFILES)})")
    return PROFILES[layers]


def apply(board):
    import pcbnew
    ds = board.GetDesignSettings()
    applied, skipped = [], []
    for attr, mm in profile(board.GetCopperLayerCount())["constraints"].items():
        if hasattr(ds, attr):
            setattr(ds, attr, pcbnew.FromMM(mm))
            applied.append(attr)
        else:
            skipped.append(attr)

    nc = ds.m_NetSettings.GetDefaultNetclass()
    for prop, mm in DEFAULT_NETCLASS.items():
        getattr(nc, "Set" + prop)(pcbnew.FromMM(mm))

    return applied, skipped


def _dielectric(i, kind, thickness, material, dk):
    return (f'\t\t\t(layer "dielectric {i}"\n\t\t\t\t(type "{kind}")\n\t\t\t\t(thickness {thickness})\n'
            f'\t\t\t\t(material "{material}")\n\t\t\t\t(epsilon_r {dk})\n\t\t\t\t(loss_tangent 0.02)\n\t\t\t)\n')


def _copper(name, thickness):
    return f'\t\t\t(layer "{name}"\n\t\t\t\t(type "copper")\n\t\t\t\t(thickness {thickness})\n\t\t\t)\n'


def _copper_stack(layers):
    """The copper and dielectric layers, top to bottom, and the board thickness."""
    if layers == 2:
        return (_copper("F.Cu", CU_OUTER)
                + _dielectric(1, "core", CORE_2L, "FR4", CORE_2L_DK)
                + _copper("B.Cu", CU_OUTER)), 2 * CU_OUTER + CORE_2L + 2 * MASK
    return (_copper("F.Cu", CU_OUTER)
            + _dielectric(1, "prepreg", PREPREG, "7628", PREPREG_DK)
            + _copper("In1.Cu", CU_INNER)
            + _dielectric(2, "core", CORE, "FR4", CORE_DK)
            + _copper("In2.Cu", CU_INNER)
            + _dielectric(3, "prepreg", PREPREG, "7628", PREPREG_DK)
            + _copper("B.Cu", CU_OUTER)), 2 * CU_OUTER + 2 * CU_INNER + 2 * PREPREG + CORE + 2 * MASK


def stackup_block(layers=4):
    return (
        '\t\t(stackup\n'
        '\t\t\t(layer "F.SilkS"\n\t\t\t\t(type "Top Silk Screen")\n\t\t\t)\n'
        '\t\t\t(layer "F.Paste"\n\t\t\t\t(type "Top Solder Paste")\n\t\t\t)\n'
        f'\t\t\t(layer "F.Mask"\n\t\t\t\t(type "Top Solder Mask")\n\t\t\t\t(thickness {MASK})\n\t\t\t)\n'
        + _copper_stack(layers)[0]
        + f'\t\t\t(layer "B.Mask"\n\t\t\t\t(type "Bottom Solder Mask")\n\t\t\t\t(thickness {MASK})\n\t\t\t)\n'
        '\t\t\t(layer "B.Paste"\n\t\t\t\t(type "Bottom Solder Paste")\n\t\t\t)\n'
        '\t\t\t(layer "B.SilkS"\n\t\t\t\t(type "Bottom Silk Screen")\n\t\t\t)\n'
        '\t\t\t(copper_finish "HAL lead-free")\n'
        '\t\t\t(dielectric_constraints yes)\n'
        '\t\t)\n'
    )


def kicad_cli():
    found = shutil.which("kicad-cli")
    if found:
        return found
    for cand in (os.path.join(os.path.dirname(sys.executable), "kicad-cli.exe"),
                 r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"):
        if os.path.exists(cand):
            return cand
    sys.exit("error: kicad-cli not found")


def copper_layers(text):
    """Copper layer count of a saved board file, from its (layers ...) table."""
    table = text.split("(setup", 1)[0]
    return 2 + len(set(re.findall(r'"In(\d+)\.Cu"', table)))


def write_stackup(path):
    """Insert/replace the stackup in a saved 2- or 4-layer board file. Board must be closed."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    layers = copper_layers(text)
    profile(layers)
    m = re.search(r"^\t\t\(stackup\b", text, re.M)
    if m:  # drop the old block (parenthesis matching; stackup has no strings with parens)
        depth, i = 0, m.start()
        while True:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
            if depth == 0:
                break
        text = text[:m.start()] + text[i:].lstrip("\n")
    m = re.search(r"^\t\(setup\n", text, re.M)
    if not m:
        sys.exit(f"error: no (setup ...) section in {path}")
    text = text[:m.end()] + stackup_block(layers) + text[m.end():]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    res = subprocess.run([kicad_cli(), "pcb", "upgrade", "--force", path], capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"error: {path} no longer loads after writing the stackup:\n{res.stdout}{res.stderr}")
    return _copper_stack(layers)[1]


def main(path):
    import pcbnew
    board = pcbnew.LoadBoard(path)
    name = profile(board.GetCopperLayerCount())["name"]
    applied, skipped = apply(board)
    pcbnew.SaveBoard(path, board)  # also writes the rules into the .kicad_pro
    thickness = write_stackup(path)
    print(f"applied {len(applied)} constraints and the {name} stackup ({thickness:.3f} mm) to {path}")
    if skipped:
        print("not found in this KiCad version (set by hand):", ", ".join(skipped))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    main(sys.argv[1])

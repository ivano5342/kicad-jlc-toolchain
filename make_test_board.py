"""Create tests/build/empty/ (gitignored): an empty 4-layer 50 x 30 mm board with JLC rules, plus an
empty schematic and project, for dry-running the scripts.

    "C:/Program Files/KiCad/10.0/bin/python.exe" scripts/make_test_board.py
"""
import json
import os
import sys
import uuid

import pcbnew

sys.path.insert(0, os.path.dirname(__file__))
import apply_jlc_rules  # noqa: E402

TOOL = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(TOOL, "tests", "build", "empty")
NAME = "empty"
W, H = 50.0, 30.0


def make_board(path):
    board = pcbnew.NewBoard(path)
    board.SetCopperLayerCount(4)
    board.SetEnabledLayers(board.GetEnabledLayers())  # keep defaults + inner layers

    rect = pcbnew.PCB_SHAPE(board)
    rect.SetShape(pcbnew.SHAPE_T_RECT)
    rect.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(100), pcbnew.FromMM(100)))
    rect.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(100 + W), pcbnew.FromMM(100 + H)))
    rect.SetLayer(pcbnew.Edge_Cuts)
    rect.SetWidth(pcbnew.FromMM(0.05))
    board.Add(rect)

    ds = board.GetDesignSettings()
    ds.SetBoardThickness(pcbnew.FromMM(1.6))
    applied, skipped = apply_jlc_rules.apply(board)
    board.Save(path)
    thickness = apply_jlc_rules.write_stackup(path)
    print(f"board: {path} (4 layers, {len(applied)} JLC constraints, stackup {thickness:.3f} mm)")
    if skipped:
        print("  not set:", ", ".join(skipped))


def make_schematic(path):
    # Bare empty schematic, generated once for the test fixture only.
    text = (
        '(kicad_sch (version 20231120) (generator "eeschema") (generator_version "8.0")\n'
        f'  (uuid "{uuid.uuid4()}")\n'
        '  (paper "A4")\n'
        '  (lib_symbols)\n'
        '  (sheet_instances (path "/" (page "1")))\n'
        ')\n'
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"schematic: {path}")


def make_project(path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"meta": {"filename": os.path.basename(path), "version": 1}}, f, indent=2)
    print(f"project: {path}")


if __name__ == "__main__":
    os.makedirs(DIR, exist_ok=True)
    make_project(os.path.join(DIR, NAME + ".kicad_pro"))
    make_schematic(os.path.join(DIR, NAME + ".kicad_sch"))
    make_board(os.path.join(DIR, NAME + ".kicad_pcb"))

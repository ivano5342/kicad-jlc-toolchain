"""Golden-test fixture: hierarchy, a reused sheet, nesting, a multi-unit symbol and
a variant that reaches into one sheet instance. Not a real circuit."""
NAME = "hier"
TITLE = "Generator test: hierarchy and multi-unit symbols"
REV = "0"

RAILS = {"GND": ("GND", "down"), "+3V3": ("+3V3", "up"), "VBUS": ("VBUS", "up")}

PARTS = [
    ("J1", "TYPE-C6P", (63.5, 63.5), "USB-C 6P",
     {"A9": "VBUS", "B9": "VBUS", "A12": "GND", "B12": "GND", "7": "GND", "A5": "CC1", "B5": "CC2"}),
    ("R1", "0402WGF5101TCE", (60.96, 93.98), "5.1k", {"1": "CC1", "2": "GND"}),
    ("R2", "0402WGF5101TCE", (60.96, 104.14), "5.1k", {"1": "CC2", "2": "GND"}),
    ("R3", "0402WGF1001TCE", (203.2, 93.98), "1k", {"1": "VOUT_BUF", "2": "GND"}),
]
FLAGS = [("VBUS", (60.96, 139.7)), ("GND", (60.96, 154.94))]

SHEETS = {
    "ldo": {
        "title": "3V3 LDO (placed twice)",
        "ports": {"VIN": "passive", "VOUT": "passive"},
        "parts": [
            ("U1", "XC6206P332MR", (101.6, 63.5), "XC6206P332MR-G", {"3": "VIN_F", "1": "GND", "2": "VOUT"}),
            ("R1", "0402WGF1001TCE", (76.2, 81.28), "1k", {"1": "VIN", "2": "VIN_F"}),
            ("C1", "CL05A105KA5NQNC", (76.2, 93.98), "1uF", {"1": "VIN_F", "2": "GND"}),
            ("C2", "CL05A105KA5NQNC", (127.0, 93.98), "1uF", {"1": "VOUT", "2": "GND"}),
        ],
        # A local net that feeds a power pin through a passive part: ERC needs a flag.
        "flags": [("VIN_F", (152.4, 63.5))],
    },
    "amp": {
        "title": "Buffer: LM2904, three units, with a nested bias divider",
        "ports": {"IN": "input", "OUT": "output"},
        "parts": [
            ("U1", "Amplifier_Operational:LM2904", {1: (76.2, 63.5), 2: (152.4, 63.5), 3: (114.3, 114.3)},
             "LM2904", {"3": "IN", "2": "FOLLOW", "1": "FOLLOW", "5": "MID", "6": "OUT", "7": "OUT",
                        "8": "+3V3", "4": "GND"},
             {"Footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "LCSC": "C18229"}),
        ],
        "sheets": [("bias", "divider", (177.8, 101.6), {"MID": "MID"}, 10)],
    },
    "divider": {
        "title": "Bias divider (nested two levels down)",
        "ports": {"MID": "passive"},
        "parts": [
            ("R1", "0402WGF4701TCE", (76.2, 63.5), "4.7k", {"1": "+3V3", "2": "MID"}),
            ("R2", "0402WGF4701TCE", (76.2, 88.9), "4.7k", {"1": "MID", "2": "GND"}),
        ],
    },
}

SHEET_INSTANCES = [
    ("ldo_a", "ldo", (127.0, 50.8), {"VIN": "VBUS", "VOUT": "+3V3"}, 100),
    ("ldo_b", "ldo", (127.0, 76.2), {"VIN": "VBUS", "VOUT": "3V3_B"}, 200),
    ("amp", "amp", (127.0, 101.6), {"IN": "3V3_B", "OUT": "VOUT_BUF"}, 300),
]

VARIANTS = {
    "ONE_LDO": {"description": "second LDO not fitted", "dnp": ["U201", "R201", "C201", "C202"]},
}

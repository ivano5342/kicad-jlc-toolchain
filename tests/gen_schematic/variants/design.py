"""Golden-test fixture: the smoke-test schematic with two SKU variants.

    python scripts/gen_schematic.py scripts/tests/gen_schematic/variants/design.py

Format: see scripts/gen_schematic.py.
"""
NAME = "variants"
TITLE = "Tooling smoke test: USB-C 5V -> 3V3 LDO, LED, Qwiic"
REV = "0"

# Nets drawn as power symbols (stock `power` library); they keep their plain names.
RAILS = {"GND": ("GND", "down"), "+3V3": ("+3V3", "up"), "VBUS": ("VBUS", "up")}

# ref, symbol, (x, y) in mm on a 1.27 grid, value, {pin number: net}
PARTS = [
    ("J1", "TYPE-C6P", (63.5, 63.5), "USB-C 6P",
     {"A9": "VBUS", "B9": "VBUS", "A12": "GND", "B12": "GND", "7": "GND", "A5": "CC1", "B5": "CC2"}),
    ("R1", "0402WGF5101TCE", (60.96, 93.98), "5.1k", {"1": "CC1", "2": "GND"}),
    ("R2", "0402WGF5101TCE", (60.96, 104.14), "5.1k", {"1": "CC2", "2": "GND"}),
    ("C1", "CL05A105KA5NQNC", (111.76, 93.98), "1uF", {"1": "VBUS", "2": "GND"}),
    ("U1", "XC6206P332MR", (127.0, 63.5), "XC6206P332MR-G", {"3": "VBUS", "1": "GND", "2": "+3V3"}),
    ("C2", "CL05A105KA5NQNC", (152.4, 93.98), "1uF", {"1": "+3V3", "2": "GND"}),
    ("D1", "KT-0603R", (185.42, 60.96), "RED", {"1": "+3V3", "2": "LED_K"}),
    ("R3", "0402WGF1001TCE", (185.42, 76.2), "1k", {"1": "LED_K", "2": "GND"}),
    ("J2", "SM04B-SRSS-TB", (236.22, 68.58), "SM04B-SRSS-TB",
     {"1": "GND", "2": "+3V3", "3": "SDA", "4": "SCL", "5": "GND", "6": "GND"}),
    ("R4", "0402WGF4701TCE", (231.14, 93.98), "4.7k", {"1": "+3V3", "2": "SDA"}),
    ("R5", "0402WGF4701TCE", (231.14, 104.14), "4.7k", {"1": "+3V3", "2": "SCL"}),
]

# PWR_FLAG positions: the rails that enter through passive connector pins.
FLAGS = [("VBUS", (60.96, 139.7)), ("GND", (60.96, 154.94))]

NOTES = [
    (99.06, 127.0,
     "Smoke-test circuit only (toolchain test fixture).\n"
     "J1: 6-pin power-only USB-C. R1/R2 5.1k Rd on CC1/CC2 so a C-to-C source enables VBUS\n"
     "    (USB Type-C spec, sink termination).\n"
     "U1: XC6206P332 3.3 V / 200 mA LDO, VIN max 6.0 V. C1/C2 1 uF ceramic per the Torex\n"
     "    datasheet typical application circuit (CIN = CL = 1 uF).\n"
     "D1/R3: (3.3 V - ~2.0 V) / 1k = ~1.3 mA.\n"
     "J2: Qwiic/STEMMA QT pinout 1 GND, 2 3V3, 3 SDA, 4 SCL. R4/R5 4.7k I2C pull-ups."),
]

VARIANTS = {
    "LITE": {"description": "no status LED", "dnp": ["D1", "R3"]},
    "ALT": {"description": "10k I2C pull-ups; J2 fitted by hand",
            "values": {"R4": "10k", "R5": "10k"},
            "fields": {"R4": {"LCSC": "C25744"}, "R5": {"LCSC": "C25744"}},
            "no_bom": ["J2"], "no_pos": ["J2"]},
}

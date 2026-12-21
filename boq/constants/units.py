"""
Measurement units recognised by the BoQ validation engine.

Additional standards (NRM, CESMM, SMM7, etc.)
can extend or replace these values later.
"""

VALID_UNITS = {
    # Normalize common model spellings and BESMM measurement units to lower case.
    "m",
    "m2",
    "m²",
    "m3",
    "m³",
    "kg",
    "t",
    "ton",
    "nr",
    "no",
    "nos",
    "each",
    "item",
    "set",
    "point",
    "lot",
    "ls",
    "l.s",
}

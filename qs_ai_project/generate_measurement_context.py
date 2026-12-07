#!/usr/bin/env python3
"""
Parse BoQ_Model.csv and generate an improved measurement_context.yaml
that includes work section headings and preambles.

CSV structure: code,description,,,,,,
- Description may contain commas; trailing fields are always empty.
"""
import csv
import re
import yaml
from pathlib import Path

CSV_PATH = Path("/home/ubuntu/projects/qs_ai_saas/qs_ai_project/BoQ_Model.csv")
YAML_PATH = Path("/home/ubuntu/projects/qs_ai_saas/qs_ai_project/measurement_context.yaml")

# Known main section codes and display names
MAIN_SECTIONS = [
    ("A", "Preliminaries"),
    ("D", "Ground Work (Provisional)"),
    ("E", "In Situ Concrete / Precast Concrete"),
    ("F", "Masonry: External and Internal Walls"),
    ("G", "Structural / Carcassing Metal / Timber"),
    ("H", "Cladding / Covering"),
    ("K", "Linings / Sheeting / Dry Partitioning"),
    ("L", "Windows / Doors / Stairs"),
    ("M", "Surface Finishes"),
    ("N", "Furniture / Equipment"),
    ("S", "Piped Supply Systems"),
    ("U", "Ventilation / Air Conditioning Systems"),
    ("W", "Communications / Security / Control Systems"),
    ("V", "Electrical / Supply / Power / Light Systems"),
]

# Work section pattern: section code like D20, E10, G20.9, W51:, V20:, Y60:, etc.
WORK_SECTION_RE = re.compile(r"^([A-Z]\d+(?:\.\d+)?(?::\s*[A-Za-z ]+)?)\s+(.+)$")

# Item code: one or two uppercase letters
ITEM_CODE_RE = re.compile(r"^[A-Z]{1,2}$")

SKIP_RE = re.compile(r"carried to (summary|Summary)", re.IGNORECASE)
SECTION_REPEAT_RE = re.compile(r"Carried to Summary", re.IGNORECASE)

# Work section headings that appear without a section code (all-caps dividers)
KNOWN_WORK_SECTIONS = {
    "DISPOSAL",
    "SELECTED EXCAVATED MATERIAL",
    "HARDCORE: ROCK LATERITE AS SPECIFIED",
    "SURFACE TREATMENT",
    "DAMP PROOFING MEMBRANES",
    "METAL WINDOWS",
    "Fire fighting installations",
}


def parse_raw_csv(filepath: Path):
    """Read CSV manually to handle commas inside description fields.

    Each row: code,description,,,,,,
    We take field[0] as code, and join fields[1:last_non_empty] as description.
    """
    rows = []
    with open(filepath, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        for fields in reader:
            if not fields:
                continue
            # Pad to at least 2
            while len(fields) < 2:
                fields.append("")
            code = fields[0].strip()
            # Find last non-empty field index
            last_non_empty = 1
            for i in range(1, len(fields)):
                if fields[i].strip():
                    last_non_empty = i
            desc = ",".join(fields[1:last_non_empty + 1]).strip()
            rows.append((code, desc))
    return rows


def get_main_section_name(desc: str):
    desc_upper = desc.strip().upper()
    for sec_code, sec_name in MAIN_SECTIONS:
        if desc_upper.startswith(sec_code + " ") or desc_upper == sec_code:
            name_part = desc.strip()[len(sec_code):].strip()
            return sec_code, name_part
    return None


def is_work_section_code(desc: str):
    """Check if description is a work section heading (with or without a section code)."""
    stripped = desc.strip()
    # Check for section code pattern (D20, E10, G20.9, W51:, V20:, Y60:, etc.)
    if WORK_SECTION_RE.match(stripped):
        return True
    # Check for known work section headings without codes
    if stripped in KNOWN_WORK_SECTIONS:
        return True
    return False


def parse_csv(filepath: Path):
    rows = parse_raw_csv(filepath)

    result = []
    current_main = None
    current_work = None
    current_preamble = None
    current_sub_preamble = None
    seen_main_sections = set()

    for code_col, desc_col in rows:
        if not code_col and not desc_col:
            continue
        if code_col.lower() == "item" and desc_col.lower() == "description":
            continue
        if SKIP_RE.search(desc_col):
            continue
        if SECTION_REPEAT_RE.search(desc_col):
            continue
        if code_col and code_col.isdigit():
            continue

        # --- Detect Main Section ---
        main_info = get_main_section_name(desc_col)
        if main_info and not code_col:
            sec_code, sec_name = main_info
            if sec_code in seen_main_sections:
                continue  # skip duplicate section heading
            seen_main_sections.add(sec_code)
            current_main = {
                "section": f"{sec_code}. {sec_name}",
                "work_sections": [],
                "_direct_items": [],
                "_direct_preambles": [],
            }
            result.append(current_main)
            current_work = None
            current_preamble = None
            current_sub_preamble = None
            continue

        if current_main is None:
            continue

        # --- Detect Work Section ---
        if not code_col and desc_col and is_work_section_code(desc_col):
            stripped = desc_col.strip()
            m = WORK_SECTION_RE.match(stripped)
            if m:
                work_code = m.group(1).rstrip(":").strip()
                work_name = m.group(2).strip()
                work_section_name = f"{work_code} {work_name}"
            else:
                # Known work section without a section code
                work_section_name = stripped
            current_work = {
                "name": work_section_name,
                "preambles": [],
                "_direct_items": [],
            }
            current_main["work_sections"].append(current_work)
            current_preamble = None
            current_sub_preamble = None
            continue

        # --- Detect Item Line ---
        if code_col and ITEM_CODE_RE.match(code_col):
            item = {
                "item_no": code_col,
                "description": desc_col,
                "unit": "Item",
                "quantity": 0,
                "rate": 0.0,
            }
            if current_sub_preamble is not None:
                current_sub_preamble["items"].append(item)
            elif current_preamble is not None:
                current_preamble["items"].append(item)
            elif current_work is not None:
                current_work["_direct_items"].append(item)
            elif current_main is not None:
                current_main["_direct_items"].append(item)
            continue

        # --- Detect Preamble Line ---
        if not code_col and desc_col:
            preamble_text = desc_col
            # If we already have a preamble and no sub-preamble yet, make this a sub-preamble
            if current_preamble is not None and current_sub_preamble is None:
                current_sub_preamble = {
                    "text": preamble_text,
                    "items": [],
                }
                current_preamble.setdefault("sub_preambles", []).append(current_sub_preamble)
            elif current_work is not None:
                current_preamble = {
                    "text": preamble_text,
                    "items": [],
                }
                current_work["preambles"].append(current_preamble)
                current_sub_preamble = None
            elif current_main is not None:
                current_preamble = {
                    "text": preamble_text,
                    "items": [],
                }
                current_main["_direct_preambles"].append(current_preamble)
                current_sub_preamble = None
            continue

    return result


def build_yaml_structure(parsed: list) -> dict:
    boq_items = []
    for main in parsed:
        section_entry = {"section": main["section"]}
        if main.get("_direct_preambles"):
            section_entry["preambles"] = main["_direct_preambles"]
        if main.get("_direct_items"):
            section_entry["items"] = main["_direct_items"]
        if main.get("work_sections"):
            work_sections_out = []
            for ws in main["work_sections"]:
                ws_entry = {"name": ws["name"]}
                if ws.get("_direct_items"):
                    ws_entry["items"] = ws["_direct_items"]
                if ws.get("preambles"):
                    ws_entry["preambles"] = ws["preambles"]
                work_sections_out.append(ws_entry)
            section_entry["work_sections"] = work_sections_out
        boq_items.append(section_entry)
    return {"boq_items": boq_items}


def main():
    parsed = parse_csv(CSV_PATH)
    structure = build_yaml_structure(parsed)

    existing_settings = {
        "scale": 0.01,
        "storey_height": 3.0,
        "wall_thickness": 0.225,
        "slab_thickness": 0.15,
        "foundation": {
            "excavation_depth": 1.0,
            "excavation_width": 0.69,
            "footing_thickness": 0.225,
            "footing_width": 0.45,
            "concrete_grade": "C25",
            "mix_ratio": "1:2:4",
        },
        "currency": "NGN",
        "currency_symbol": "\u20a6",
        "default_locations": [
            "Kaduna", "Abuja", "Kano", "Lagos", "Port-Harcourt",
        ],
        "default_location": "Kaduna",
    }

    full_yaml = {**existing_settings, **structure}
    full_yaml["default_confidence"] = 0.5
    full_yaml["default_rate"] = 0.0
    full_yaml["confirmed"] = True

    with open(YAML_PATH, "w", encoding="utf-8") as f:
        yaml.dump(full_yaml, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

    print(f"Generated {YAML_PATH}")
    print(f"  Main sections: {len(structure['boq_items'])}")
    total_items = 0
    total_work_sections = 0
    total_preambles = 0
    for main in structure["boq_items"]:
        total_preambles += len(main.get("preambles", []))
        total_items += len(main.get("items", []))
        for ws in main.get("work_sections", []):
            total_work_sections += 1
            total_preambles += len(ws.get("preambles", []))
            total_items += len(ws.get("items", []))
            for p in ws.get("preambles", []):
                total_items += len(p.get("items", []))
                for sp in p.get("sub_preambles", []):
                    total_items += len(sp.get("items", []))
    print(f"  Work sections: {total_work_sections}")
    print(f"  Preambles: {total_preambles}")
    print(f"  Items: {total_items}")


if __name__ == "__main__":
    main()

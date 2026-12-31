
def normalize_section_name(name: str) -> str:
    """
    Groups equivalent section names into standard BESMM4R categories.
    """
    name = name.strip()
    lowered = name.lower()
    
    # Define mapping dictionary
    mapping = {
        "sanitary": "Sanitary Fixtures and Installation",
        "toilet": "Sanitary Fixtures and Installation",
        "wash basin": "Sanitary Fixtures and Installation",
        "sink fixture": "Sanitary Fixtures and Installation",
        "plumbing": "Plumbing and Water Services",
        "water services": "Plumbing and Water Services",
        "water supply": "Plumbing and Water Services",
        "electrical": "Electrical Installation - Lighting and Accessories",
        "lighting point": "Electrical Installation - Lighting and Accessories",
        "electrical symbol": "Electrical Installation - Lighting and Accessories",
        "concrete": "Concrete Works",
        "slab": "Concrete Works",
        "door": "Doors and Windows",
        "window": "Doors and Windows",
    }
    
    for term, target in mapping.items():
        if term in lowered:
            return target
            
    return name

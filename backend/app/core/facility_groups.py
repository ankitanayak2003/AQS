import re
from typing import Any, Dict, Optional

_SHARED_LAB_PATTERNS = (
    (
        re.compile(r"(?<![A-Z0-9])F[-_\s]?(?:103|104)(?![A-Z0-9])", re.IGNORECASE),
        "SHARED_LAB_F103_F104",
    ),
    (
        re.compile(r"(?<![A-Z0-9])F[-_\s]?(?:107|108)(?![A-Z0-9])", re.IGNORECASE),
        "SHARED_LAB_F107_F108",
    ),
)


def resolve_shared_physical_lab_key(
    *identifiers_or_names: Optional[str],
) -> Optional[str]:
    """
    Maps institutional shared physical laboratories to a canonical occupancy key:
    - F103 and F104 -> SHARED_LAB_F103_F104
    - F107 and F108 -> SHARED_LAB_F107_F108
    Returns None for independent laboratories or classrooms.
    """
    for raw in identifiers_or_names:
        if not raw:
            continue
        text = str(raw).strip()
        if not text:
            continue
        for pattern, shared_key in _SHARED_LAB_PATTERNS:
            if pattern.search(text):
                return shared_key
    return None


def get_physical_facility_key(
    facility_id: Optional[str],
    labs_by_id: Optional[Dict[str, Any]] = None,
    rooms_by_id: Optional[Dict[str, Any]] = None,
    fallback_name: Optional[str] = None,
) -> str:
    """
    Returns the canonical physical occupancy key for a room/lab ID.
    Shared laboratories (F103/F104 and F107/F108) resolve to their shared group key;
    all other facilities return their original stripped facility_id.
    """
    fid = str(facility_id or "").strip()
    candidates = [fid, fallback_name]
    if fid and labs_by_id and fid in labs_by_id:
        lab_obj = labs_by_id[fid]
        if isinstance(lab_obj, dict):
            candidates.extend([lab_obj.get("name"), lab_obj.get("lab_code"), lab_obj.get("room_number")])
        else:
            candidates.extend([getattr(lab_obj, "name", None), getattr(lab_obj, "lab_code", None)])
    if fid and rooms_by_id and fid in rooms_by_id:
        room_obj = rooms_by_id[fid]
        if isinstance(room_obj, dict):
            candidates.extend([room_obj.get("name"), room_obj.get("room_number"), room_obj.get("room_no")])
        else:
            candidates.extend([getattr(room_obj, "name", None), getattr(room_obj, "room_number", None)])
    shared = resolve_shared_physical_lab_key(*candidates)
    return shared or fid

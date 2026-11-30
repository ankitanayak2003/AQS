"""
Classroom and Laboratory Excel Importer Service for AQS.
Imports and synchronizes official institutional classrooms and labs from Excel into Firestore.
"""

import glob
import os
import logging
from typing import Dict, Any, List, Optional
import openpyxl

from app.models.entities import Room, RoomType, OwnershipType, Lab, LabType, utc_now_iso
from app.repositories import room_repository, lab_repository
from app.core.cache import cache_manager
from app.core.realtime import realtime_broadcaster

logger = logging.getLogger("faculty_timetable.classroom_importer")

DEPARTMENT_CATEGORY_MAP = {
    "AI & DS": ("dept_aids", OwnershipType.DEPARTMENT.value, []),
    "AI & ML": ("dept_aiml", OwnershipType.DEPARTMENT.value, []),
    "BASIC SCIENCE": ("dept_basic_science", OwnershipType.DEPARTMENT.value, []),
    "CSE": ("dept_cse", OwnershipType.DEPARTMENT.value, []),
    "ECE": ("dept_ece", OwnershipType.DEPARTMENT.value, []),
    "MECH/CIVIL": ("dept_mech", OwnershipType.SHARED.value, ["dept_mech", "dept_civil"]),
}


def find_classrooms_excel_file() -> str:
    """Finds the Classrooms Excel file regardless of exact whitespace before extension."""
    candidates = [
        "backend/data/Classrooms.xlsx",
        "backend/data/Classrooms .xlsx",
        "data/Classrooms.xlsx",
        "data/Classrooms .xlsx",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    
    matches = glob.glob("backend/data/Classroom*.xlsx") or glob.glob("data/Classroom*.xlsx")
    if matches:
        return matches[0]
    
    raise FileNotFoundError("Could not find Classrooms.xlsx in backend/data or data directory.")


def parse_classrooms_excel(file_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Parses the Classrooms Excel workbook and extracts all classroom and lab records.
    Returns normalized dictionary records ready for Firestore persistence.
    """
    path = file_path or find_classrooms_excel_file()
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active

    items: List[Dict[str, Any]] = []
    current_category: Optional[str] = None

    for row_idx in range(1, ws.max_row + 1):
        cell_val = ws.cell(row=row_idx, column=1).value
        if not cell_val:
            continue
        val_str = str(cell_val).strip()
        norm_val = val_str.upper()

        # Check section headers
        matched_cat = None
        if "BASIC SCIENCE" in norm_val:
            matched_cat = "BASIC SCIENCE"
        elif norm_val in DEPARTMENT_CATEGORY_MAP:
            matched_cat = norm_val
        elif norm_val == "LAB":
            matched_cat = "LAB"

        if matched_cat:
            current_category = matched_cat
            continue

        if not current_category:
            continue

        # Process room / lab entry
        clean_num = val_str.replace(" ", "")
        now = utc_now_iso()

        if current_category == "LAB":
            lab_id = f"lab_{clean_num.lower()}"
            items.append({
                "id": lab_id,
                "name": f"Laboratory {clean_num}",
                "room_number": clean_num,
                "room_no": clean_num,
                "room_type": RoomType.LAB.value,
                "department_id": None,
                "ownership_type": OwnershipType.SHARED.value,
                "shared_departments": [],
                "capacity": 30,
                "is_active": True,
                "is_available": True,
                "availability_status": "AVAILABLE",
                "notes": f"Institutional Shared Laboratory {clean_num}",
                "created_at": now,
                "updated_at": now,
                "created_by": "system_excel_importer",
                "updated_by": "system_excel_importer",
            })
        elif current_category in DEPARTMENT_CATEGORY_MAP:
            dept_id, own_type, shared_depts = DEPARTMENT_CATEGORY_MAP[current_category]
            room_id = f"room_{clean_num.lower()}"
            items.append({
                "id": room_id,
                "name": clean_num,
                "room_number": clean_num,
                "room_type": RoomType.CLASSROOM.value,
                "department_id": dept_id,
                "ownership_type": own_type,
                "shared_departments": shared_depts,
                "capacity": 60,
                "is_active": True,
                "is_available": True,
                "availability_status": "AVAILABLE",
                "notes": f"{current_category} Classroom {clean_num}",
                "created_at": now,
                "updated_at": now,
                "created_by": "system_excel_importer",
                "updated_by": "system_excel_importer",
            })

    return items


async def import_classrooms_and_labs(
    file_path: Optional[str] = None,
    operator_id: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Imports all classrooms and laboratories from Excel into Firestore idempotently.
    - Prevents duplicates by deterministic IDs (room_a303, lab_f101).
    - Preserves existing custom modifications (e.g. customized capacities or notes).
    - Invalidates facility caches upon completion.
    """
    parsed_items = parse_classrooms_excel(file_path)
    created_count = 0
    updated_count = 0
    records: List[Dict[str, Any]] = []

    for item in parsed_items:
        doc_id = item["id"]
        is_lab = item.get("room_type") == RoomType.LAB.value

        if not dry_run:
            # Check existing record in rooms collection
            existing_room = await room_repository.get_by_id(doc_id)
            if existing_room:
                # Merge: preserve custom modifications while updating standard fields
                merged = {
                    **item,
                    "capacity": existing_room.get("capacity", item["capacity"]),
                    "notes": existing_room.get("notes") or item.get("notes"),
                    "is_active": existing_room.get("is_active", item["is_active"]),
                    "is_available": existing_room.get("is_available", item["is_available"]),
                    "availability_status": existing_room.get("availability_status", item["availability_status"]),
                    "ownership_type": existing_room.get("ownership_type", item["ownership_type"]),
                    "shared_departments": existing_room.get("shared_departments", item.get("shared_departments", [])),
                    "updated_at": utc_now_iso(),
                    "updated_by": operator_id or "system_excel_importer",
                }
                await room_repository.update(doc_id, merged)
                updated_count += 1
                records.append(merged)
            else:
                data = {
                    **item,
                    "created_by": operator_id or item["created_by"],
                    "updated_by": operator_id or item["updated_by"],
                }
                await room_repository.create(doc_id, data)
                created_count += 1
                records.append(data)

            # Also ensure labs collection has the record for solver and legacy lab compatibility
            if is_lab:
                existing_lab = await lab_repository.get_by_id(doc_id)
                lab_payload = {
                    "id": doc_id,
                    "name": item["name"],
                    "room_no": item["room_number"],
                    "room_number": item["room_number"],
                    "room_type": "LAB",
                    "ownership_type": item["ownership_type"],
                    "shared_departments": item.get("shared_departments", []),
                    "lab_type": LabType.GENERAL_LAB.value,
                    "capacity": item["capacity"],
                    "workstations_count": item["capacity"],
                    "department_id": item.get("department_id") or "dept_general",
                    "is_active": item.get("is_active", True),
                    "is_available": item.get("is_available", True),
                    "availability_status": item.get("availability_status", "AVAILABLE"),
                    "notes": item.get("notes"),
                    "created_at": item.get("created_at", utc_now_iso()),
                    "updated_at": utc_now_iso(),
                    "created_by": operator_id or "system_excel_importer",
                    "updated_by": operator_id or "system_excel_importer",
                }
                if existing_lab:
                    await lab_repository.update(doc_id, lab_payload)
                else:
                    await lab_repository.create(doc_id, lab_payload)
        else:
            records.append(item)

    if not dry_run:
        await cache_manager.invalidate_facilities()
        realtime_broadcaster.broadcast("FACILITIES_REFRESHED", "all", {"count": len(records)})

    classrooms = [r for r in parsed_items if r["room_type"] == RoomType.CLASSROOM.value]
    labs = [r for r in parsed_items if r["room_type"] == RoomType.LAB.value]

    return {
        "status": "success",
        "dry_run": dry_run,
        "total_parsed": len(parsed_items),
        "classrooms_count": len(classrooms),
        "labs_count": len(labs),
        "created_count": created_count,
        "updated_count": updated_count,
        "classrooms": [c["room_number"] for c in classrooms],
        "labs": [l["room_number"] for l in labs],
    }

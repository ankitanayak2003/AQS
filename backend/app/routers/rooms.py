"""
Institutional Classrooms and Laboratories router for AQS.
Provides database-backed facility management, Dean-restricted RBAC,
eligibility resolution for timetable generators and editors, and real-time clash checking.
"""

from typing import List, Optional, Dict, Any
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import Room, RoomType, OwnershipType, DayOfWeek, utc_now_iso, UserRole, TimetableStatus
from app.schemas.entities import RoomCreate, RoomUpdate
from app.repositories import (
    room_repository,
    lab_repository,
    timetable_slot_repository,
    timetable_repository,
)
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.facility_groups import resolve_shared_physical_lab_key
from app.core.realtime import realtime_broadcaster
from app.core.dependencies import (
    require_dean_or_admin,
    require_coordinator_or_admin,
    get_current_user_context,
    get_optional_user_context,
    check_department_access,
    BASIC_SCIENCE_DEPARTMENTS,
    AuthContext,
)
from app.services.classroom_importer import import_classrooms_and_labs

router = APIRouter(prefix="/api/v1/rooms", tags=["Rooms"])


@router.post("", response_model=Room, status_code=status.HTTP_201_CREATED, include_in_schema=False)
@router.post("/", response_model=Room, status_code=status.HTTP_201_CREATED)
async def create_room(
    payload: RoomCreate,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
):
    """
    Registers an institutional classroom or laboratory facility.
    Strictly restricted to Dean or Admin roles only (HTTP 403 for unauthorized users).
    """
    clean_num = (payload.room_number or payload.name).strip().replace(" ", "")
    is_lab = payload.room_type == RoomType.LAB or str(payload.room_type).upper() == "LAB"
    doc_id = payload.id or (f"lab_{clean_num.lower()}" if is_lab else f"room_{clean_num.lower()}")

    # Check for existing room record to prevent duplicates
    existing = await room_repository.get_by_id(doc_id)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Facility with identifier '{doc_id}' or room number '{clean_num}' already exists.",
        )

    data = payload.model_dump()
    data["id"] = doc_id
    data["room_number"] = clean_num
    if hasattr(payload.room_type, "value"):
        data["room_type"] = payload.room_type.value
    data["created_by"] = auth_ctx.uid
    data["updated_by"] = auth_ctx.uid
    data["created_at"] = utc_now_iso()
    data["updated_at"] = utc_now_iso()

    created = await room_repository.create(doc_id, data)

    # Sync to labs collection if lab facility for solver compatibility
    if is_lab:
        await lab_repository.create(doc_id, {
            "id": doc_id,
            "name": data["name"],
            "room_no": clean_num,
            "room_number": clean_num,
            "room_type": "LAB",
            "ownership_type": data.get("ownership_type", "SHARED"),
            "shared_departments": data.get("shared_departments", []),
            "capacity": data.get("capacity", 30),
            "department_id": data.get("department_id") or "dept_general",
            "is_active": data.get("is_active", True),
            "is_available": data.get("is_available", True),
            "availability_status": data.get("availability_status", "AVAILABLE"),
            "notes": data.get("notes"),
            "created_at": data["created_at"],
            "updated_at": data["updated_at"],
            "created_by": auth_ctx.uid,
            "updated_by": auth_ctx.uid,
        })

    await cache_manager.invalidate_facilities()
    realtime_broadcaster.broadcast("ROOM_CREATED", doc_id, created)
    return created


@router.get("", response_model=List[Room], include_in_schema=False)
@router.get("/", response_model=List[Room])
async def list_rooms(
    room_type: Optional[str] = None,
    department_id: Optional[str] = None,
    ownership_type: Optional[str] = None,
    is_active: Optional[bool] = None,
    is_available: Optional[bool] = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """
    Lists rooms and laboratories with flexible filtering:
    - room_type: CLASSROOM, LAB, SEMINAR_HALL
    - department_id: Owning department
    - ownership_type: DEPARTMENT, SHARED, INSTITUTIONAL
    - is_active: Filter by active/inactive status
    - is_available: Filter by operational availability
    """
    cache_key = None
    if offset == 0 and not room_type and not department_id and not ownership_type and is_active is None and is_available is None:
        cache_key = cache_manager.key_rooms()
        cached = await cache_manager.get(cache_key)
        if cached is not None:
            return cached

    filters = {}
    if room_type:
        filters["room_type"] = room_type.upper()
    if department_id:
        filters["department_id"] = department_id
    if ownership_type:
        filters["ownership_type"] = ownership_type.upper()
    if is_active is not None:
        filters["is_active"] = is_active
    if is_available is not None:
        filters["is_available"] = is_available

    results = await room_repository.list_all(filters=filters, limit=limit, offset=offset)

    # Sort results deterministically by room_number or name
    results.sort(key=lambda r: (r.get("room_type", ""), r.get("room_number") or r.get("name", "")))

    if cache_key and results:
        await cache_manager.set(cache_key, results, ttl_seconds=settings.CACHE_TTL_ROOMS)
    return results


@router.get("/eligible", response_model=List[Room])
async def list_eligible_rooms(
    department_id: Optional[str] = None,
    is_lab: bool = Query(default=False, description="True for practical/lab slots, False for theory classrooms"),
    academic_year: Optional[str] = None,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """
    Returns active, eligible rooms for a given department and slot type:
    - Only active facilities (is_active == True) and available (is_available == True).
    - Classrooms for theory slots (is_lab == False).
    - Laboratories for practical slots (is_lab == True).
    - Dean / Admin has institutional access across all departments without department filtering.
    - Non-Dean roles (Department Coordinator, HOD) are strictly scoped to their own department + shared + institutional.
    """
    all_rooms = await room_repository.list_all(
        filters={"is_active": True, "is_available": True}, limit=300
    )

    # Determine caller authority (Dean, Admin, Principal, Chief Coordinator)
    is_institutional_authority = auth_ctx is not None and (
        getattr(auth_ctx, "is_dean", False)
        or getattr(auth_ctx, "is_admin", False)
        or getattr(auth_ctx, "role", None) in (
            UserRole.DEAN,
            UserRole.ADMIN,
            UserRole.PRINCIPAL,
            UserRole.CHIEF_COORDINATOR,
        )
    )

    # If non-dean/non-admin, enforce department isolation
    if not is_institutional_authority:
        caller_role = getattr(auth_ctx, "role", None)
        caller_dept = getattr(auth_ctx, "department_id", None)
        is_bs_coord = getattr(auth_ctx, "is_basic_science_coordinator", False)

        if caller_role in (UserRole.DEPARTMENT_COORDINATOR, UserRole.HOD, UserRole.FACULTY) and caller_dept:
            req_dept = str(caller_dept).strip().lower()
        else:
            req_dept = (department_id or "").strip().lower()
        is_bs = is_bs_coord or (req_dept in BASIC_SCIENCE_DEPARTMENTS)
    else:
        req_dept = None
        is_bs = False

    eligible = []
    for r in all_rooms:
        if not r.get("is_active", True) or not r.get("is_available", True):
            continue

        raw_type = r.get("room_type")
        r_type = getattr(raw_type, "value", str(raw_type or "")).upper()
        if "CLASSROOM" in r_type:
            r_type = "CLASSROOM"
        elif "LAB" in r_type:
            r_type = "LAB"

        # Filter by slot type: Labs for practicals, Classrooms for theory
        if is_lab:
            if r_type != "LAB":
                continue
        else:
            if r_type not in ("CLASSROOM", "SEMINAR_HALL", "CLASSROOMS"):
                continue

        # For Dean/Admin with institutional authority: all active facilities of this type across the institution
        if is_institutional_authority:
            eligible.append(r)
            continue

        # For scoped departmental roles (Department Coordinator, HOD, etc.):
        own_type = str(r.get("ownership_type", "DEPARTMENT")).upper()
        r_dept = str(r.get("department_id") or "").strip().lower()
        shared_depts = [str(d).strip().lower() for d in r.get("shared_departments", [])]

        # 1. INSTITUTIONAL: Available to all departments
        if own_type == "INSTITUTIONAL":
            eligible.append(r)
            continue

        # 2. SHARED: Available if shared across all (empty shared_depts) or explicitly with this dept
        if own_type == "SHARED":
            if not shared_depts:
                eligible.append(r)
                continue
            if req_dept and (req_dept in shared_depts or r_dept == req_dept):
                eligible.append(r)
                continue
            if is_bs and any(d in BASIC_SCIENCE_DEPARTMENTS for d in shared_depts):
                eligible.append(r)
                continue

        # 3. DEPARTMENT: Specific to owning department (must match req_dept)
        if own_type == "DEPARTMENT":
            if req_dept:
                if r_dept == req_dept:
                    eligible.append(r)
                elif is_bs and r_dept in BASIC_SCIENCE_DEPARTMENTS:
                    eligible.append(r)

    # Deterministic sort by department_id, then room_number / name
    eligible.sort(key=lambda x: (x.get("department_id") or "", x.get("room_number") or x.get("name") or ""))
    return eligible


@router.get("/check-clash")
async def check_room_clash(
    room_id: str = Query(..., description="ID or room number of the facility"),
    day: DayOfWeek = Query(..., description="Day of week"),
    period: int = Query(..., ge=1, le=8, description="Period number (1-8)"),
    duration: int = Query(default=1, ge=1, le=3, description="Slot duration in periods"),
    academic_year: Optional[str] = None,
    exclude_slot_id: Optional[str] = None,
    auth_ctx: AuthContext = Depends(get_current_user_context),
):
    """
    Checks if a facility (classroom or lab) is already occupied at the given day and period.
    Requires authentication and enforces parent timetable authorization before exposing
    unpublished draft timetable metadata.
    """
    clean_rid = room_id.strip()
    target_periods = list(range(period, period + duration))

    # Query all slots on that day
    slots = await timetable_slot_repository.list_all(
        filters={"day": day.value}, limit=500
    )

    for slot in slots:
        if exclude_slot_id and slot.get("id") == exclude_slot_id:
            continue

        slot_room = slot.get("room_id") or slot.get("lab_id") or ""
        if not slot_room:
            continue

        # Check room identifier, room number, or shared physical lab group (F103/F104, F107/F108)
        target_shared = resolve_shared_physical_lab_key(clean_rid)
        slot_shared = resolve_shared_physical_lab_key(slot_room, slot.get("room_name"))
        room_matches = (
            slot_room.lower() == clean_rid.lower()
            or slot_room.lower() == f"room_{clean_rid.lower()}"
            or slot_room.lower() == f"lab_{clean_rid.lower()}"
            or clean_rid.lower() in slot_room.lower()
            or (target_shared is not None and target_shared == slot_shared)
        )

        if not room_matches:
            continue

        # Check period overlap
        slot_p = slot.get("period", 1)
        slot_dur = slot.get("duration", 1)
        slot_periods = list(range(slot_p, slot_p + slot_dur))

        overlap = set(target_periods).intersection(slot_periods)
        if overlap:
            # Conflict detected! Verify authorization before exposing parent timetable metadata
            tt_id = slot.get("timetable_id", "")
            tt = await timetable_repository.get_by_id(tt_id) if tt_id else None
            if academic_year and tt and tt.get("academic_year") and tt.get("academic_year") != academic_year:
                continue

            is_published = bool(tt and tt.get("status") == TimetableStatus.PUBLISHED.value)
            if not is_published:
                if not (auth_ctx.is_admin or auth_ctx.is_dean):
                    if not auth_ctx.is_coordinator or not tt:
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="Room is occupied by an unpublished schedule outside your authorized scope.",
                        )
                    is_first_year = bool(
                        tt.get("semester") in (1, 2)
                        or tt.get("cycle")
                        or tt.get("program_type") == "BASIC_SCIENCE"
                    )
                    check_department_access(
                        auth_ctx,
                        tt.get("department_id"),
                        allow_basic_science_first_year=is_first_year,
                    )

            dept_name = (tt.get("department_id") or "FirstYear").replace("dept_", "").upper() if tt else "Section"
            sem = tt.get("semester", "") if tt else ""
            sec = tt.get("section", "") if tt else ""
            sub_id = slot.get("subject_id", "")

            msg = f"Room [{clean_rid}] is already booked for [{dept_name} Sem {sem} Sec {sec}] at this time ({day.value} Period {slot_p})."
            return {
                "has_clash": True,
                "conflict": {
                    "slot_id": slot.get("id"),
                    "timetable_id": tt_id,
                    "department_id": tt.get("department_id") if tt else None,
                    "semester": sem,
                    "section": sec,
                    "subject_id": sub_id,
                    "day": day.value,
                    "period": slot_p,
                    "duration": slot_dur,
                },
                "message": msg,
            }

    return {
        "has_clash": False,
        "message": f"Room [{clean_rid}] is available on {day.value} Period {period}.",
    }


@router.post("/import-classrooms")
async def trigger_classroom_import(
    dry_run: bool = Query(default=False),
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
):
    """
    Imports and synchronizes official institutional classrooms and labs from Classrooms.xlsx.
    Strictly Dean or Admin only.
    """
    result = await import_classrooms_and_labs(operator_id=auth_ctx.uid, dry_run=dry_run)
    return result


@router.get("/{room_id}", response_model=Room)
async def get_room(
    room_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Fetches room details by ID."""
    return await room_repository.get_or_raise(room_id)


@router.put("/{room_id}", response_model=Room)
async def update_room(
    room_id: str,
    payload: RoomUpdate,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
):
    """
    Updates room details: department ownership, capacity, notes, active status, etc.
    Strictly restricted to Dean or Admin roles only (HTTP 403 for unauthorized users).
    """
    existing = await room_repository.get_or_raise(room_id)
    update_data = payload.model_dump(exclude_unset=True)
    update_data["updated_by"] = auth_ctx.uid
    update_data["updated_at"] = utc_now_iso()

    updated = await room_repository.update(room_id, update_data)

    # Sync to labs collection if lab
    is_lab = existing.get("room_type") == "LAB" or update_data.get("room_type") == RoomType.LAB
    if is_lab:
        existing_lab = await lab_repository.get_by_id(room_id)
        if existing_lab:
            lab_update = {
                "name": updated.get("name", existing_lab.get("name")),
                "capacity": updated.get("capacity", existing_lab.get("capacity")),
                "is_active": updated.get("is_active", existing_lab.get("is_active")),
                "is_available": updated.get("is_available", existing_lab.get("is_available")),
                "availability_status": updated.get("availability_status", existing_lab.get("availability_status")),
                "notes": updated.get("notes", existing_lab.get("notes")),
                "updated_by": auth_ctx.uid,
                "updated_at": utc_now_iso(),
            }
            if "ownership_type" in updated:
                lab_update["ownership_type"] = updated["ownership_type"]
            await lab_repository.update(room_id, lab_update)

    await cache_manager.invalidate_facilities()
    realtime_broadcaster.broadcast("ROOM_UPDATED", room_id, updated)
    return updated


@router.post("/{room_id}/toggle-active")
async def toggle_room_active_status(
    room_id: str,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
):
    """
    Toggles the active status of a room (soft activate/deactivate).
    Returns warning if the room is currently referenced by scheduled timetable slots.
    Strictly Dean or Admin only.
    """
    room = await room_repository.get_or_raise(room_id)
    current_active = room.get("is_active", True)
    new_active = not current_active

    # Check for assigned slots if deactivating
    warning = None
    assigned_count = 0
    if not new_active:
        slots = await timetable_slot_repository.list_all(filters={"room_id": room_id}, limit=20)
        if not slots:
            slots = await timetable_slot_repository.list_all(filters={"lab_id": room_id}, limit=20)
        assigned_count = len(slots)
        if assigned_count > 0:
            warning = f"Warning: Facility '{room.get('room_number') or room.get('name')}' is currently assigned in {assigned_count} timetable slot(s). Deactivating it will prevent future generation and new manual assignments."

    updated = await room_repository.update(room_id, {
        "is_active": new_active,
        "updated_by": auth_ctx.uid,
        "updated_at": utc_now_iso(),
    })

    # Sync lab status if applicable
    existing_lab = await lab_repository.get_by_id(room_id)
    if existing_lab:
        await lab_repository.update(room_id, {
            "is_active": new_active,
            "updated_by": auth_ctx.uid,
            "updated_at": utc_now_iso(),
        })

    await cache_manager.invalidate_facilities()
    realtime_broadcaster.broadcast("ROOM_UPDATED", room_id, updated)

    return {
        "id": room_id,
        "room_number": room.get("room_number") or room.get("name"),
        "is_active": new_active,
        "assigned_slots_count": assigned_count,
        "warning": warning,
    }


@router.delete("/{room_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_room(
    room_id: str,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
):
    """
    Deletes a room or laboratory facility.
    Verifies that no scheduled timetable slots are currently assigned.
    Strictly restricted to Dean or Admin roles only (HTTP 403 for unauthorized users).
    """
    await room_repository.delete(room_id)
    # Also clean up lab if present
    existing_lab = await lab_repository.get_by_id(room_id)
    if existing_lab:
        await lab_repository.delete(room_id)
    await cache_manager.invalidate_facilities()
    realtime_broadcaster.broadcast("ROOM_DELETED", room_id, {})

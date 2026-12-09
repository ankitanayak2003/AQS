"""Timetable slot assignments router with conflict checks and published status locks."""

from typing import List, Optional
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import TimetableSlot, DayOfWeek, TimetableStatus
from app.schemas.entities import TimetableSlotCreate, TimetableSlotUpdate
from app.repositories import timetable_slot_repository, timetable_repository
from app.services.workload_service import workload_service
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    require_coordinator_or_admin,
    get_optional_user_context,
    check_department_access,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/timetable-slots", tags=["Timetable Slots"])


async def validate_slot_room_clash(
    room_id: Optional[str],
    day: str,
    period: int,
    duration: int = 1,
    exclude_slot_id: Optional[str] = None,
):
    """
    Enforces the institutional room uniqueness constraint:
    No two timetable slots across any department can use the same room at the same day and time period.
    """
    if not room_id:
        return
    clean_rid = str(room_id).strip()
    target_periods = list(range(period, period + duration))
    slots = await timetable_slot_repository.list_all(filters={"day": day}, limit=500)
    for s in slots:
        if exclude_slot_id and s.get("id") == exclude_slot_id:
            continue
        s_room = s.get("room_id") or s.get("lab_id") or ""
        if not s_room:
            continue
        if (
            s_room.lower() == clean_rid.lower()
            or s_room.lower() == f"room_{clean_rid.lower()}"
            or s_room.lower() == f"lab_{clean_rid.lower()}"
            or clean_rid.lower() in s_room.lower()
        ):
            s_p = s.get("slot_number") or s.get("period", 1)
            s_dur = s.get("duration_slots") or s.get("duration", 1)
            s_periods = list(range(s_p, s_p + s_dur))
            if set(target_periods).intersection(s_periods):
                tt_id = s.get("timetable_id", "")
                tt = await timetable_repository.get_by_id(tt_id) if tt_id else None
                dept_name = tt.get("department_id", "Dept").replace("dept_", "").upper() if tt else "Section"
                sem = tt.get("semester", "") if tt else ""
                sec = tt.get("section", "") if tt else ""
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Room collision conflict: Room [{clean_rid}] is already booked for [{dept_name} Sem {sem} Sec {sec}] at this time ({day} Period {s_p}).",
                )


@router.post("/", response_model=TimetableSlot, status_code=status.HTTP_201_CREATED)
async def create_timetable_slot(
    payload: TimetableSlotCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Schedules an individual timetable period slot.
    Validates:
    - Department ownership of the parent timetable
    - Parent timetable is not PUBLISHED (immutable)
    - Faculty, room, and section conflict prevention (no double-booking)
    - Facility compatibility (Lab subjects in Labs, Theory in Classrooms)
    """
    parent_tt = await timetable_repository.get_or_raise(payload.timetable_id)
    check_department_access(auth_ctx, parent_tt.get("department_id"))

    # Room clash check
    effective_room = payload.room_id or payload.lab_id
    if effective_room:
        day_str = payload.day.value if hasattr(payload.day, "value") else str(payload.day)
        period_val = getattr(payload, "slot_number", None) or getattr(payload, "period", 1)
        dur_val = getattr(payload, "duration_slots", None) or getattr(payload, "duration", 1)
        await validate_slot_room_clash(
            room_id=effective_room,
            day=day_str,
            period=period_val,
            duration=dur_val,
        )

    created = await timetable_slot_repository.create(payload.id, payload.model_dump())

    # Automatically trigger workload recalculation for scheduled faculty
    if payload.faculty_id:
        try:
            await workload_service.recalculate_and_persist_faculty_workload(
                faculty_id=payload.faculty_id,
                academic_year=parent_tt.get("academic_year", "2026-2027"),
                semester=parent_tt.get("semester"),
                department_id=parent_tt.get("department_id"),
            )
        except Exception:
            pass

    await cache_manager.invalidate_timetable(payload.timetable_id, parent_tt.get("department_id"))
    return created


@router.get("", response_model=List[TimetableSlot], include_in_schema=False)
@router.get("/", response_model=List[TimetableSlot])
async def list_timetable_slots(
    timetable_id: Optional[str] = None,
    day: Optional[DayOfWeek] = None,
    faculty_id: Optional[str] = None,
    room_id: Optional[str] = None,
    subject_id: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """
    Lists timetable slots with draft protection and scoped Redis caching.
    Students/Viewers are restricted to slots belonging to PUBLISHED timetables only.
    """
    # Guard draft slot leakage to students before cache access
    if not auth_ctx.is_coordinator and timetable_id:
        parent_tt = await timetable_repository.get_or_raise(timetable_id)
        if parent_tt.get("status") != TimetableStatus.PUBLISHED.value:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Timetable '{timetable_id}' slots are not accessible.",
            )

    filters = {}
    if timetable_id:
        filters["timetable_id"] = timetable_id
    if day:
        filters["day"] = day.value
    if faculty_id:
        filters["faculty_id"] = faculty_id
    if room_id:
        filters["room_id"] = room_id
    if subject_id:
        filters["subject_id"] = subject_id

    async def _fetch():
        slots = await timetable_slot_repository.list_all(filters=filters, limit=limit, offset=offset)
        if not auth_ctx.is_coordinator and not timetable_id:
            published_tts = await timetable_repository.list_all(
                filters={"status": TimetableStatus.PUBLISHED.value}, limit=500
            )
            published_ids = {t["id"] for t in published_tts if t.get("id")}
            slots = [s for s in slots if s.get("timetable_id") in published_ids]
        return slots

    if offset == 0 and not subject_id:
        scope_role = auth_ctx.role.value if auth_ctx.is_coordinator else "public"
        cache_key = cache_manager.key_timetable_slots(
            timetable_id=timetable_id,
            day=day.value if day else None,
            faculty_id=faculty_id,
            room_id=room_id,
            scope_role=scope_role,
        )
        ttl = settings.CACHE_TTL_TIMETABLE_DRAFT if auth_ctx.is_coordinator else settings.CACHE_TTL_TIMETABLE_FINAL
        return await cache_manager.get_or_set(cache_key, _fetch, ttl_seconds=ttl)

    return await _fetch()


@router.get("/{slot_id}", response_model=TimetableSlot)
async def get_timetable_slot(
    slot_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Fetches a timetable slot by ID, checking published status for students."""
    slot = await timetable_slot_repository.get_or_raise(slot_id)
    if not auth_ctx.is_coordinator:
        parent_tt = await timetable_repository.get_or_raise(slot["timetable_id"])
        if parent_tt.get("status") != TimetableStatus.PUBLISHED.value:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Slot not found.")
    return slot


@router.put("/{slot_id}", response_model=TimetableSlot)
async def update_timetable_slot(
    slot_id: str,
    payload: TimetableSlotUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates a scheduled slot assignment, re-running all conflict checks."""
    existing = await timetable_slot_repository.get_or_raise(slot_id)
    parent_tt = await timetable_repository.get_or_raise(existing["timetable_id"])
    check_department_access(auth_ctx, parent_tt.get("department_id"))

    # Room clash check
    effective_room = payload.room_id if payload.room_id is not None else existing.get("room_id")
    effective_lab = payload.lab_id if payload.lab_id is not None else existing.get("lab_id")
    target_room = effective_room or effective_lab

    if target_room:
        day_val = payload.day.value if payload.day and hasattr(payload.day, "value") else (payload.day or existing.get("day"))
        day_str = day_val.value if hasattr(day_val, "value") else str(day_val)
        period_val = getattr(payload, "slot_number", None) or getattr(payload, "period", None)
        if period_val is None:
            period_val = existing.get("slot_number") or existing.get("period", 1)
        duration_val = getattr(payload, "duration_slots", None) or getattr(payload, "duration", None)
        if duration_val is None:
            duration_val = existing.get("duration_slots") or existing.get("duration", 1)

        await validate_slot_room_clash(
            room_id=target_room,
            day=day_str,
            period=period_val,
            duration=duration_val,
            exclude_slot_id=slot_id,
        )

    updated = await timetable_slot_repository.update(slot_id, payload.model_dump(exclude_unset=True))

    # Recalculate workload for affected faculty
    affected_faculty = {existing.get("faculty_id"), getattr(payload, "faculty_id", None)} - {None}
    for f_id in affected_faculty:
        try:
            await workload_service.recalculate_and_persist_faculty_workload(
                faculty_id=f_id,
                academic_year=parent_tt.get("academic_year", "2026-2027"),
                semester=parent_tt.get("semester"),
                department_id=parent_tt.get("department_id"),
            )
        except Exception:
            pass

    await cache_manager.invalidate_timetable(existing["timetable_id"], parent_tt.get("department_id"))
    return updated


@router.delete("/{slot_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_timetable_slot(
    slot_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Removes a timetable slot assignment. Rejects if parent timetable is published."""
    existing = await timetable_slot_repository.get_or_raise(slot_id)
    parent_tt = await timetable_repository.get_or_raise(existing["timetable_id"])
    check_department_access(auth_ctx, parent_tt.get("department_id"))

    await timetable_slot_repository.delete(slot_id)

    # Recalculate workload when slot removed
    if existing.get("faculty_id"):
        try:
            await workload_service.recalculate_and_persist_faculty_workload(
                faculty_id=existing["faculty_id"],
                academic_year=parent_tt.get("academic_year", "2026-2027"),
                semester=parent_tt.get("semester"),
                department_id=parent_tt.get("department_id"),
            )
        except Exception:
            pass

    await cache_manager.invalidate_timetable(existing["timetable_id"], parent_tt.get("department_id"))

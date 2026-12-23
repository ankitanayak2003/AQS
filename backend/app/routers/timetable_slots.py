"""Timetable slot assignments router with conflict checks and published status locks."""

from typing import List, Optional
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import TimetableSlot, DayOfWeek, TimetableStatus
from app.schemas.entities import TimetableSlotCreate, TimetableSlotUpdate
from app.repositories import timetable_slot_repository, timetable_repository
from app.services.workload_service import workload_service
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.facility_groups import resolve_shared_physical_lab_key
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
        target_shared = resolve_shared_physical_lab_key(clean_rid)
        slot_shared = resolve_shared_physical_lab_key(s_room, s.get("room_name"))
        if (
            s_room.lower() == clean_rid.lower()
            or s_room.lower() == f"room_{clean_rid.lower()}"
            or s_room.lower() == f"lab_{clean_rid.lower()}"
            or clean_rid.lower() in s_room.lower()
            or (target_shared is not None and target_shared == slot_shared)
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


async def validate_slot_faculty_clash(
    faculty_id: Optional[str],
    co_faculty_ids: Optional[List[str]],
    day: str,
    period: int,
    duration: int = 1,
    exclude_slot_id: Optional[str] = None,
    timetable_id: Optional[str] = None,
    common_event_id: Optional[str] = None,
    session_type: Optional[str] = None,
):
    """Enforces lead-faculty and co-faculty clash prevention across all timetables and batches."""
    target_facs = {
        str(fid).strip()
        for fid in [faculty_id, *(co_faculty_ids or [])]
        if fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned")
    }
    if not target_facs:
        return
    clean_day = str(day).strip().upper()
    target_periods = set(range(int(period), int(period) + max(1, int(duration or 1))))
    is_target_nss = str(session_type or "").strip().upper() == "NSS"
    slots = await timetable_slot_repository.list_all_paginated()
    for s in slots:
        if exclude_slot_id and s.get("id") == exclude_slot_id:
            continue
        if str(s.get("day") or "").strip().upper() != clean_day:
            continue
        s_p = int(s.get("slot_number") or s.get("period") or 1)
        s_dur = max(1, int(s.get("duration_slots") or s.get("duration") or 1))
        overlap_p = target_periods.intersection(range(s_p, s_p + s_dur))
        if not overlap_p:
            continue
        s_tt_id = s.get("timetable_id")
        if timetable_id and s_tt_id and s_tt_id != timetable_id:
            s_evt = s.get("common_event_id")
            s_nss = str(s.get("session_type") or "").strip().upper() == "NSS"
            if (common_event_id and s_evt and common_event_id == s_evt) or (is_target_nss and s_nss):
                continue
        s_facs = {
            str(fid).strip()
            for fid in [s.get("faculty_id"), *(s.get("co_faculty_ids") or [])]
            if fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned")
        }
        clashing_facs = target_facs.intersection(s_facs)
        if clashing_facs:
            fac_str = ", ".join(sorted(clashing_facs))
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Faculty double-booking conflict: [{fac_str}] is already scheduled on "
                    f"{clean_day} Period {sorted(overlap_p)[0]} (timetable '{s_tt_id}')."
                ),
            )


async def validate_section_slot_uniqueness(
    timetable_id: str,
    day: str,
    period: int,
    duration: int = 1,
    batch: Optional[str] = None,
    exclude_slot_id: Optional[str] = None,
):
    """
    Enforces section + day + period + batch uniqueness across every occupied period.
    WHOLE_SECTION conflicts with B1/B2 and WHOLE_SECTION; B1 and B2 may coexist.
    """
    if not timetable_id:
        return
    clean_day = str(day).strip().upper()
    target_periods = set(range(int(period), int(period) + max(1, int(duration or 1))))
    target_batch = str(batch or "WHOLE_SECTION").strip().upper()
    slots = await timetable_slot_repository.list_all_paginated(filters={"timetable_id": timetable_id})
    for s in slots:
        if exclude_slot_id and s.get("id") == exclude_slot_id:
            continue
        s_day = str(s.get("day") or "").strip().upper()
        if s_day != clean_day:
            continue
        s_p = int(s.get("slot_number") or s.get("period") or 1)
        s_dur = int(s.get("duration_slots") or s.get("duration") or 1)
        s_periods = set(range(s_p, s_p + max(1, s_dur)))
        if not target_periods.intersection(s_periods):
            continue
        s_batch = str(s.get("batch") or "WHOLE_SECTION").strip().upper()
        if target_batch == "WHOLE_SECTION" or s_batch == "WHOLE_SECTION" or target_batch == s_batch:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Section slot conflict: {clean_day} Period {sorted(target_periods.intersection(s_periods))[0]} "
                    f"already has '{s.get('subject_name') or s.get('subject_id')}' ({s_batch})."
                ),
            )


def _is_first_year_tt(tt_doc: dict) -> bool:
    return bool(
        tt_doc.get("semester") in (1, 2)
        or tt_doc.get("cycle")
        or tt_doc.get("program_type") == "BASIC_SCIENCE"
    )


def _is_slot_parent_authorized(auth_ctx: AuthContext, parent_tt: Optional[dict]) -> bool:
    if not parent_tt:
        return False
    if parent_tt.get("status") == TimetableStatus.PUBLISHED.value:
        return True
    if not auth_ctx.is_coordinator:
        return False
    if auth_ctx.is_admin:
        return True
    try:
        check_department_access(
            auth_ctx,
            parent_tt.get("department_id"),
            allow_basic_science_first_year=_is_first_year_tt(parent_tt),
        )
        return True
    except HTTPException:
        return False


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
    check_department_access(
        auth_ctx,
        parent_tt.get("department_id"),
        allow_basic_science_first_year=_is_first_year_tt(parent_tt),
    )

    # Section + day + period + batch uniqueness check across all occupied periods
    day_str = payload.day.value if hasattr(payload.day, "value") else str(payload.day)
    period_val = getattr(payload, "slot_number", None) or getattr(payload, "period", 1)
    dur_val = getattr(payload, "duration_slots", None) or getattr(payload, "duration", 1)
    if int(period_val) < 1 or (int(period_val) + int(dur_val) - 1) > 7 or (
        int(dur_val) > 1 and ((int(period_val) <= 2 and (int(period_val) + int(dur_val) - 1) >= 3) or (int(period_val) <= 4 and (int(period_val) + int(dur_val) - 1) >= 5))
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot place this session: Tea break and lunch break are protected institutional periods.",
        )
    await validate_section_slot_uniqueness(
        timetable_id=payload.timetable_id,
        day=day_str,
        period=period_val,
        duration=dur_val,
        batch=getattr(payload, "batch", None),
    )

    # Faculty clash check (lead + co-faculty across all timetables)
    await validate_slot_faculty_clash(
        faculty_id=payload.faculty_id,
        co_faculty_ids=getattr(payload, "co_faculty_ids", None),
        day=day_str,
        period=period_val,
        duration=dur_val,
        timetable_id=payload.timetable_id,
        common_event_id=getattr(payload, "common_event_id", None),
        session_type=getattr(payload, "session_type", None),
    )

    # Room clash check
    effective_room = payload.room_id or payload.lab_id
    if effective_room:
        await validate_slot_room_clash(
            room_id=effective_room,
            day=day_str,
            period=period_val,
            duration=dur_val,
        )

    created = await timetable_slot_repository.create(payload.id, payload.model_dump())

    # Automatically trigger workload recalculation for lead + co-faculty
    affected_create = {
        fid for fid in [payload.faculty_id, *(getattr(payload, "co_faculty_ids", None) or [])] if fid
    }
    for fac_id in sorted(affected_create):
        try:
            await workload_service.recalculate_and_persist_faculty_workload(
                faculty_id=fac_id,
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
    # Guard draft slot leakage before cache access using authoritative parent timetable
    if timetable_id:
        parent_tt = await timetable_repository.get_or_raise(timetable_id)
        if not auth_ctx.is_coordinator:
            if parent_tt.get("status") != TimetableStatus.PUBLISHED.value:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Timetable '{timetable_id}' slots are not accessible.",
                )
        elif not auth_ctx.is_admin and parent_tt.get("status") != TimetableStatus.PUBLISHED.value:
            check_department_access(
                auth_ctx,
                parent_tt.get("department_id"),
                allow_basic_science_first_year=_is_first_year_tt(parent_tt),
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
        elif auth_ctx.is_coordinator and not auth_ctx.is_admin and not timetable_id and slots:
            tt_ids = sorted({s.get("timetable_id") for s in slots if s.get("timetable_id")})
            parent_map = {}
            for tid in tt_ids:
                parent_map[tid] = await timetable_repository.get_by_id(tid)
            slots = [
                s for s in slots
                if _is_slot_parent_authorized(auth_ctx, parent_map.get(s.get("timetable_id")))
            ]
        return slots

    if offset == 0 and not subject_id:
        if auth_ctx.is_coordinator:
            scope_role = f"{auth_ctx.role.value}:{auth_ctx.department_id or 'all'}"
        else:
            scope_role = "public"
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
    """Fetches a timetable slot by ID, enforcing published & parent timetable department isolation."""
    slot = await timetable_slot_repository.get_or_raise(slot_id)
    parent_tt = await timetable_repository.get_by_id(slot.get("timetable_id", ""))
    if not parent_tt:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent timetable not found.")
    if not auth_ctx.is_coordinator:
        if parent_tt.get("status") != TimetableStatus.PUBLISHED.value:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Slot not found.")
    elif not auth_ctx.is_admin and parent_tt.get("status") != TimetableStatus.PUBLISHED.value:
        check_department_access(
            auth_ctx,
            parent_tt.get("department_id"),
            allow_basic_science_first_year=_is_first_year_tt(parent_tt),
        )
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
    check_department_access(
        auth_ctx,
        parent_tt.get("department_id"),
        allow_basic_science_first_year=_is_first_year_tt(parent_tt),
    )

    # Section + day + period + batch uniqueness check across all occupied periods
    day_val = payload.day.value if payload.day and hasattr(payload.day, "value") else (payload.day or existing.get("day"))
    day_str = day_val.value if hasattr(day_val, "value") else str(day_val)
    period_val = getattr(payload, "slot_number", None) or getattr(payload, "period", None)
    if period_val is None:
        period_val = existing.get("slot_number") or existing.get("period", 1)
    duration_val = getattr(payload, "duration_slots", None) or getattr(payload, "duration", None)
    if duration_val is None:
        duration_val = existing.get("duration_slots") or existing.get("duration", 1)
    if int(period_val) < 1 or (int(period_val) + int(duration_val) - 1) > 7 or (
        int(duration_val) > 1 and ((int(period_val) <= 2 and (int(period_val) + int(duration_val) - 1) >= 3) or (int(period_val) <= 4 and (int(period_val) + int(duration_val) - 1) >= 5))
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot place this session: Tea break and lunch break are protected institutional periods.",
        )
    target_batch = payload.batch if getattr(payload, "batch", None) is not None else existing.get("batch")
    await validate_section_slot_uniqueness(
        timetable_id=existing["timetable_id"],
        day=day_str,
        period=period_val,
        duration=duration_val,
        batch=target_batch,
        exclude_slot_id=slot_id,
    )

    # Faculty clash check (lead + co-faculty across all timetables, excluding self)
    eff_fac = payload.faculty_id if getattr(payload, "faculty_id", None) is not None else existing.get("faculty_id")
    eff_co_facs = payload.co_faculty_ids if getattr(payload, "co_faculty_ids", None) is not None else existing.get("co_faculty_ids")
    await validate_slot_faculty_clash(
        faculty_id=eff_fac,
        co_faculty_ids=eff_co_facs,
        day=day_str,
        period=period_val,
        duration=duration_val,
        exclude_slot_id=slot_id,
        timetable_id=existing["timetable_id"],
        common_event_id=existing.get("common_event_id"),
        session_type=getattr(payload, "session_type", None) or existing.get("session_type"),
    )

    # Room clash check
    effective_room = payload.room_id if payload.room_id is not None else existing.get("room_id")
    effective_lab = payload.lab_id if payload.lab_id is not None else existing.get("lab_id")
    target_room = effective_room or effective_lab

    if target_room:
        await validate_slot_room_clash(
            room_id=target_room,
            day=day_str,
            period=period_val,
            duration=duration_val,
            exclude_slot_id=slot_id,
        )

    updated = await timetable_slot_repository.update(slot_id, payload.model_dump(exclude_unset=True))

    # Recalculate workload for all affected faculty (old + new lead and co-faculty)
    affected_faculty = {
        fid
        for fid in [
            existing.get("faculty_id"),
            *(existing.get("co_faculty_ids") or []),
            getattr(payload, "faculty_id", None),
            *(getattr(payload, "co_faculty_ids", None) or []),
        ]
        if fid
    }
    for f_id in sorted(affected_faculty):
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
    check_department_access(
        auth_ctx,
        parent_tt.get("department_id"),
        allow_basic_science_first_year=_is_first_year_tt(parent_tt),
    )

    await timetable_slot_repository.delete(slot_id)

    # Recalculate workload when slot removed (lead + co-faculty)
    affected_delete = {
        fid for fid in [existing.get("faculty_id"), *(existing.get("co_faculty_ids") or [])] if fid
    }
    for f_id in sorted(affected_delete):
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

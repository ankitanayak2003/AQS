"""
Shared Institution-Wide Common Events Router (NSS, Placement, Institutional Activities).

Allows Coordinators to read shared common event windows scoped to the institution,
while restricting creation/coordination/modification to Institutional Admin, Principal,
or Chief Coordinator so one department coordinator cannot overwrite another department's schedule.
"""

from typing import List, Optional, Dict, Any, Set
from fastapi import APIRouter, Depends, HTTPException, status

from app.models.entities import CommonInstitutionalEvent, SemesterType, DayOfWeek
from app.schemas.entities import (
    CommonEventCreate,
    CommonEventCoordinateRequest,
    CommonEventRelocateRequest,
)
from app.repositories import (
    common_institutional_event_repository,
    institutional_assignment_repository,
    timetable_repository,
    timetable_slot_repository,
    academic_year_repository,
    room_repository,
    lab_repository,
    subject_repository,
    faculty_repository,
)
from app.services.common_event_service import (
    coordinate_common_event_window,
    normalize_common_events_from_sources,
    relocate_nss_with_exchange,
)
from app.services.solver import resolve_working_days
from app.services.workload_service import determine_semester_type
from app.core.dependencies import (
    require_faculty_or_above,
    require_coordinator_or_admin,
    require_admin_only,
    check_department_access,
    AuthContext,
)
from app.core.exceptions import (
    ConcurrencyConflictError,
    EntityNotFoundError,
    RelationshipValidationError,
)
from app.core.cache import cache_manager

router = APIRouter(prefix="/api/v1/common-events", tags=["Common Institutional Events"])


@router.get("/", response_model=List[CommonInstitutionalEvent])
async def list_common_events(
    academic_year: Optional[str] = None,
    semester_type: Optional[SemesterType] = None,
    event_type: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """Lists active institution-wide common events (read-only for coordinators & faculty)."""
    filters: Dict[str, Any] = {}
    if academic_year:
        filters["academic_year"] = academic_year
    if semester_type:
        filters["semester_type"] = semester_type.value
    if event_type:
        filters["event_type"] = event_type.upper()
    return await common_institutional_event_repository.list_all(filters=filters, limit=100)


@router.post("/", response_model=CommonInstitutionalEvent, status_code=status.HTTP_201_CREATED)
async def create_common_event(
    payload: CommonEventCreate,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Creates a shared institution-wide common event (e.g. NSS occupying 2 consecutive periods)."""
    evt_type = payload.event_type.strip().upper()
    if evt_type == "NSS" and payload.duration_periods != 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Institution-wide NSS event must occupy exactly 2 consecutive periods.",
        )

    doc_id = payload.id or (
        f"cev_{payload.academic_year.replace('-', '_')}_{payload.semester_type.value.lower()}_{evt_type.lower()}"
    )
    data = payload.model_dump(mode="json")
    data["id"] = doc_id
    data["event_type"] = evt_type
    data["created_by"] = auth_ctx.uid
    created = await common_institutional_event_repository.create(doc_id, data)
    await cache_manager.invalidate_timetable(department_id=None)
    return created


@router.post("/coordinate", response_model=Dict[str, Any])
async def coordinate_common_event(
    payload: CommonEventCoordinateRequest,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """
    Uses CP-SAT to determine a shared conflict-free institutional time window for NSS or Placement
    across all participating sections. Supports dry_run=True with zero Firestore writes.
    """
    evt_type = payload.event_type.strip().upper()
    if evt_type == "NSS" and payload.duration_periods != 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Institution-wide NSS event must occupy exactly 2 consecutive periods.",
        )

    ay_doc = await academic_year_repository.get_by_id(f"ay_{payload.academic_year.replace('-', '_')}")
    wd_count = (ay_doc or {}).get("working_days_per_week") if ay_doc else None
    days_enum = resolve_working_days(working_days_count=wd_count)
    days = [d.value for d in days_enum]

    existing_slots = await timetable_slot_repository.list_all(limit=2000)
    existing_events = await common_institutional_event_repository.list_all(
        filters={"academic_year": payload.academic_year, "semester_type": payload.semester_type.value},
        limit=100,
    )

    fac_ids = [payload.faculty_id] if payload.faculty_id else []
    fac_ids.extend([f for f in payload.co_faculty_ids if f and f not in fac_ids])

    window = coordinate_common_event_window(
        existing_slots=existing_slots,
        existing_common_events=existing_events,
        days=days,
        periods_per_day=payload.periods_per_day,
        lunch_period=payload.lunch_period,
        duration_periods=payload.duration_periods,
        faculty_ids=fac_ids,
        room_id=payload.room_id,
        prefer_late_periods=True,
    )
    if not window:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"No conflict-free {payload.duration_periods}-period institutional window available "
                f"for shared {evt_type} event under current faculty/schedule commitments."
            ),
        )

    doc_id = f"cev_{payload.academic_year.replace('-', '_')}_{payload.semester_type.value.lower()}_{evt_type.lower()}"
    event_data = {
        "id": doc_id,
        "academic_year": payload.academic_year,
        "semester_type": payload.semester_type.value,
        "semesters": payload.semesters,
        "department_ids": payload.department_ids,
        "sections": payload.sections,
        "event_type": evt_type,
        "subject_id": payload.subject_id,
        "subject_code": payload.subject_code,
        "subject_name": payload.subject_name,
        "day": window["day"],
        "start_period": window["start_period"],
        "duration_periods": window["duration_periods"],
        "faculty_id": payload.faculty_id,
        "co_faculty_ids": payload.co_faculty_ids,
        "room_id": payload.room_id,
        "is_active": True,
        "created_by": auth_ctx.uid,
    }

    if not payload.dry_run:
        existing = await common_institutional_event_repository.get_by_id(doc_id)
        if existing:
            event_data = await common_institutional_event_repository.update(doc_id, event_data)
        else:
            event_data = await common_institutional_event_repository.create(doc_id, event_data)
        await cache_manager.invalidate_timetable(department_id=None)

    return {"dry_run": payload.dry_run, "event": event_data}


@router.post("/{event_id}/relocate", response_model=Dict[str, Any])
async def relocate_nss_event(
    event_id: str,
    payload: CommonEventRelocateRequest,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Relocates a shared 2-consecutive-period NSS event to a new (target_day, target_start_period)
    and automatically swaps/reschedules displaced classes across all participating sections
    using coordinated CP-SAT optimization and an atomic Firestore transaction.
    Supports dry_run=True with zero Firestore writes.
    """
    cev_raw = await common_institutional_event_repository.get_by_id(event_id)
    inst_raw = None
    if not cev_raw:
        inst_raw = await institutional_assignment_repository.get_by_id(event_id)
        if not inst_raw:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Common NSS event '{event_id}' not found.",
            )
        normalized = normalize_common_events_from_sources([], [inst_raw])
        if not normalized:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Institutional assignment '{event_id}' is not a movable common NSS event.",
            )
        event_doc = normalized[0]
        legacy_inst_id = event_id
    else:
        event_doc = normalize_common_events_from_sources([cev_raw], [])[0]
        # Check if a legacy institutionalAssignments mirror with same id exists
        maybe_inst = await institutional_assignment_repository.get_by_id(event_id)
        legacy_inst_id = event_id if maybe_inst else None

    if str(event_doc.get("event_type") or "").upper() != "NSS":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Event '{event_id}' has type '{event_doc.get('event_type')}'; NSS relocation requires an NSS event.",
        )

    ay = payload.academic_year or event_doc.get("academic_year") or "2026-2027"
    evt_sem_type = str(event_doc.get("semester_type") or "ODD").upper()
    evt_sems = set(event_doc.get("semesters") or [])
    evt_depts = [d for d in (event_doc.get("department_ids") or []) if d]
    evt_secs = {str(s).replace("Section", "").strip().upper() for s in (event_doc.get("sections") or []) if s}

    # Check RBAC authority before loading schedules
    if not auth_ctx.is_admin:
        if not evt_depts or len(evt_depts) > 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Institution-wide or multi-department NSS relocation requires Admin, Principal, or Chief Coordinator privileges.",
            )
        check_department_access(auth_ctx, evt_depts[0])

    # Fetch academic year working days & same-term timetables
    ay_doc = await academic_year_repository.get_by_id(f"ay_{ay.replace('-', '_')}")
    wd_count = (ay_doc or {}).get("working_days_per_week") if ay_doc else None
    days_enum = resolve_working_days(working_days_count=wd_count)
    days = [d.value for d in days_enum]

    all_tts = await timetable_repository.list_all(filters={"academic_year": ay}, limit=500)
    term_tts = [
        t for t in all_tts
        if (str(t.get("semester_type") or determine_semester_type(t.get("semester") or 1).value).upper() == evt_sem_type)
    ]

    participating_tts: List[Dict[str, Any]] = []
    non_part_tt_ids: Set[str] = set()
    for t in term_tts:
        t_sem = t.get("semester")
        t_dept = t.get("department_id")
        t_sec = str(t.get("section") or "").replace("Section", "").strip().upper()

        sem_ok = (not evt_sems) or (t_sem in evt_sems)
        if not evt_depts:
            dept_ok = True
        elif t_dept is None:
            dept_ok = any(str(d).lower() in ("dept_basic_science", "basic_science", "firstyear", "none") for d in evt_depts)
        else:
            dept_ok = t_dept in evt_depts
        sec_ok = (not evt_secs) or (t_sec in evt_secs)

        if sem_ok and dept_ok and sec_ok:
            participating_tts.append(t)
        else:
            non_part_tt_ids.add(t["id"])

    if not auth_ctx.is_admin:
        for t in participating_tts:
            check_department_access(auth_ctx, t.get("department_id"))

    if payload.expected_versions:
        for t in participating_tts:
            tid = t["id"]
            if tid in payload.expected_versions and t.get("version") != payload.expected_versions[tid]:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Concurrent modification detected on timetable '{tid}' before relocation.",
                )

    part_tt_ids = {t["id"] for t in participating_tts}
    all_slots = await timetable_slot_repository.list_all(limit=5000)
    slots_by_tt: Dict[str, List[Dict[str, Any]]] = {tid: [] for tid in part_tt_ids}
    non_part_slots: List[Dict[str, Any]] = []

    for sl in all_slots:
        stid = sl.get("timetable_id")
        if stid in part_tt_ids:
            slots_by_tt[stid].append(sl)
        elif stid in non_part_tt_ids:
            non_part_slots.append(sl)

    raw_rooms = await room_repository.list_all(limit=300)
    raw_labs = await lab_repository.list_all(limit=300)
    raw_subs = await subject_repository.list_all(limit=500)
    raw_fac = await faculty_repository.list_all(limit=300)
    raw_cevs = await common_institutional_event_repository.list_all(
        filters={"academic_year": ay, "semester_type": evt_sem_type},
        limit=100,
    )

    subjects_map = {s["id"]: s for s in raw_subs if s.get("id")}
    faculty_map = {f["id"]: f for f in raw_fac if f.get("id")}

    plan = relocate_nss_with_exchange(
        event=event_doc,
        target_day=payload.target_day.value,
        target_start_period=payload.target_start_period,
        participating_timetables=participating_tts,
        slots_by_timetable=slots_by_tt,
        non_participating_slots=non_part_slots,
        other_common_events=raw_cevs,
        rooms=raw_rooms,
        labs=raw_labs,
        subjects_map=subjects_map,
        faculty_map=faculty_map,
        days=days,
        periods_per_day=payload.periods_per_day,
        lunch_period=payload.lunch_period,
    )

    if plan.get("status") == "NO_OP":
        return {"dry_run": payload.dry_run, **plan}

    if plan.get("status") not in ("OPTIMAL", "FEASIBLE"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": plan.get("reason") or "NSS relocation infeasible.",
                "affected_sections": plan.get("affected_sections", []),
                "affected_subjects": plan.get("affected_subjects", []),
                "clashes": plan.get("clashes", []),
            },
        )

    if payload.dry_run:
        return {"dry_run": True, **plan}

    expected_tt_states = {
        t["id"]: {"version": t.get("version"), "updated_at": t.get("updated_at")}
        for t in participating_tts
    }
    try:
        commit_res = await common_institutional_event_repository.commit_nss_relocation_transaction(
            event_id=event_id,
            target_day=payload.target_day.value,
            target_start_period=payload.target_start_period,
            expected_event_updated_at=cev_raw.get("updated_at") if cev_raw else None,
            expected_timetable_states=expected_tt_states,
            deletes_by_tt=plan["deletes_by_tt"],
            creates_by_tt=plan["creates_by_tt"],
            legacy_inst_id=legacy_inst_id,
            actor_uid=auth_ctx.uid,
        )
    except ConcurrencyConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except RelationshipValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        if "Aborted" in type(exc).__name__ or "concurrent" in str(exc).lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
        raise

    await cache_manager.invalidate_timetable(department_id=None)
    return {"dry_run": False, **plan, "commit": commit_res}


@router.delete("/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_common_event(
    event_id: str,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Deletes a shared common institutional event."""
    await common_institutional_event_repository.delete(event_id)
    await cache_manager.invalidate_timetable(department_id=None)

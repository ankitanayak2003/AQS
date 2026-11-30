"""Timetable master schedules router with CP-SAT generation, validation, and department scoping."""

import logging
from typing import List, Optional, Dict, Any

logger = logging.getLogger("aqs.timetables")
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import Timetable, TimetableStatus, SemesterType, UserRole, Subject, TimetableSlot, DayOfWeek
from app.schemas.entities import (
    TimetableCreate,
    TimetableUpdate,
    TimetableDraftSaveRequest,
    TimetableDraftSaveResponse,
    TimetableGenerationRequest,
    TimetableGenerationResponse,
    TimetableValidationResponse,
)
from app.repositories import (
    academic_year_repository,
    timetable_repository,
    timetable_slot_repository,
    subject_repository,
    allotment_repository,
    room_repository,
    lab_repository,
    faculty_repository,
    subject_preference_repository,
    fixed_classroom_repository,
    soft_constraint_repository,
    institutional_duty_repository,
)
from app.services.solver import timetable_solver, resolve_working_days
from app.services.validator import schedule_validator
from app.services.workload_service import workload_service, determine_semester_type
from app.core.realtime import realtime_broadcaster
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    require_coordinator_or_admin,
    get_optional_user_context,
    get_current_user_context,
    check_department_access,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/timetables", tags=["Timetables"])


@router.post("/", response_model=Timetable, status_code=status.HTTP_201_CREATED)
async def create_timetable(
    payload: TimetableCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Initializes a master timetable container. Department optional for First Year."""
    if payload.department_id:
        check_department_access(auth_ctx, payload.department_id)
    created = await timetable_repository.create(payload.id, payload.model_dump())
    return created


@router.post("/draft", response_model=TimetableDraftSaveResponse)
@router.post("/{timetable_id}/draft", response_model=TimetableDraftSaveResponse)
async def save_timetable_draft(
    payload: TimetableDraftSaveRequest,
    timetable_id: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Saves a timetable container and its draft slot placements atomically to Firestore.
    Replaces any existing draft slots for this timetable to prevent orphaned placements.
    Enforces First Year rule (department_id = None).
    """
    if timetable_id and payload.timetable_id and timetable_id != payload.timetable_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path timetable_id does not match request body timetable_id.",
        )

    effective_id = timetable_id or payload.timetable_id
    if not effective_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="timetable_id is required in path or request body",
        )

    # Enforce First Year rule: semesters 1-2 or cycle timetables must not carry an engineering department
    if payload.cycle and payload.semester not in (1, 2):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cycle timetables are only valid for First Year (semesters 1 and 2).",
        )
    is_first_year = payload.semester in (1, 2) or bool(payload.cycle)
    if is_first_year and payload.department_id and str(payload.department_id).lower() not in (
        "dept_basic_science", "dept_firstyear", "firstyear", "first year", "none"
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="First Year timetables must have department_id = null and cannot be assigned an engineering department.",
        )

    # Check department access if department_id is set
    if not is_first_year and payload.department_id:
        check_department_access(auth_ctx, payload.department_id)

    draft_data = {
        "academic_year": payload.academic_year,
        "semester": payload.semester,
        "semester_type": payload.semester_type,
        "department_id": None if is_first_year else payload.department_id,
        "section": payload.section,
        "status": payload.status,
    }

    placements_data = [p.model_dump() for p in payload.placements]

    result = await timetable_repository.save_draft_placements(
        timetable_id=effective_id,
        timetable_data=draft_data,
        placements=placements_data,
    )

    # Automatically recalculate and persist authoritative workload for all affected faculty
    affected_faculty = {p.faculty_id for p in payload.placements if getattr(p, "faculty_id", None)}
    for fac_id in affected_faculty:
        try:
            await workload_service.recalculate_and_persist_faculty_workload(
                faculty_id=fac_id,
                academic_year=payload.academic_year,
                semester=payload.semester,
                department_id=payload.department_id,
            )
        except Exception:
            pass

    await cache_manager.invalidate_timetable(effective_id, payload.department_id)
    return result


async def resolve_academic_year_working_days(
    academic_year: Optional[str],
    working_days_count: Optional[int] = None,
    explicit_days: Optional[List[DayOfWeek]] = None,
    academic_year_repo=None,
) -> List[DayOfWeek]:
    """
    Resolves working days from the academic year configuration in Firestore,
    respecting explicit overrides and falling back to Monday-Friday.
    """
    if explicit_days:
        return resolve_working_days(explicit_days=explicit_days)

    if working_days_count is not None:
        return resolve_working_days(working_days_count=working_days_count)

    repo = academic_year_repo or academic_year_repository
    count = None
    if academic_year and repo:
        try:
            getter = getattr(repo, "get_by_id", None) or getattr(repo, "get", None)
            doc = None
            if getter:
                doc = await getter(academic_year)
                if not doc:
                    norm_id = f"ay_{academic_year.replace('-', '_')}" if not academic_year.startswith("ay_") else academic_year
                    doc = await getter(norm_id)
            if not doc and hasattr(repo, "list_all"):
                matches = await repo.list_all(filters={"year": academic_year})
                if matches:
                    doc = matches[0]

            if doc:
                count = doc.get("working_days_per_week") or doc.get("working_days_count")
        except Exception as e:
            logger.warning(f"Failed to resolve academic year working days for '{academic_year}': {e}")

    return resolve_working_days(working_days_count=count)


@router.post("/generate", response_model=TimetableGenerationResponse)
async def generate_timetable(
    request: TimetableGenerationRequest,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Automatic Timetable Generation using Google OR-Tools CP-SAT.

    1. Retrieves department subjects, active allotments, classrooms, and laboratories.
    2. Decomposes IPCC subjects into theory lectures and practical laboratory blocks.
    3. Divides practical subjects into two batches (B1, B2) if section strength exceeds lab capacity.
    4. Enforces hard constraints: no faculty double-booking, no room/lab collision, 2 consecutive lab periods.
    5. Preserves Dean-locked institutional assignments.
    6. Optimizes soft constraints: honors faculty ranked subject preferences (Rank 1 > 2 > 3).
    7. Saves generated timetable and slots to Firestore repositories.
    """
    if request.department_id:
        check_department_access(auth_ctx, request.department_id)

    if request.days is None:
        request.days = await resolve_academic_year_working_days(
            academic_year=request.academic_year,
            working_days_count=getattr(request, "working_days_count", None),
            explicit_days=None,
        )

    clean_sec = request.section.replace("Section", "").strip()

    # 1. Fetch active allotments scoped strictly to this specific class
    allot_filters = {
        "academic_year": request.academic_year,
        "semester": request.semester,
    }
    all_allots = await allotment_repository.list_all(filters=allot_filters)

    # Match section and distinguish subject-owning department from receiving department
    allotments = []
    seen_allotment_ids = set()
    for a in all_allots:
        a_sec = a.get("section", "").replace("Section", "").strip().upper()
        if a_sec != clean_sec.upper():
            continue

        a_id = a.get("id")
        if a_id and a_id in seen_allotment_ids:
            continue

        allot_dept = a.get("department_id")
        target_dept = (
            a.get("allotted_department_id")
            or a.get("target_department_id")
            or a.get("receiving_department_id")
            or allot_dept
        )

        is_match = False
        if not request.department_id:
            # First Year / Basic Science allocations (semesters 1-2)
            if not allot_dept or allot_dept in (
                "dept_basic_science", "dept_firstyear", "dept_math", "dept_physics", "dept_chemistry"
            ):
                is_match = True
        else:
            # Engineering department allocations:
            # 1. Allotment explicitly targeted to receiving department
            if target_dept == request.department_id or allot_dept == request.department_id:
                is_match = True
            # 2. Allotment belongs to a requested subject
            elif request.subject_ids and a.get("subject_id") in request.subject_ids:
                is_match = True

        if is_match:
            allotments.append(a)
            if a_id:
                seen_allotment_ids.add(a_id)

    # If department generation and no subject_ids specified, also inspect service subjects (Math, Humanities)
    if request.department_id and not request.subject_ids:
        for a in all_allots:
            a_sec = a.get("section", "").replace("Section", "").strip().upper()
            if a_sec != clean_sec.upper():
                continue
            a_id = a.get("id")
            if a_id and a_id in seen_allotment_ids:
                continue

            sub_id = a.get("subject_id")
            if sub_id:
                sub_doc = await subject_repository.get_by_id(sub_id)
                if sub_doc:
                    sub_owner_dept = sub_doc.get("department_id")
                    allotted_to = sub_doc.get("allotted_department_ids") or sub_doc.get("teaching_departments") or []
                    if (
                        request.department_id in allotted_to
                        or (sub_owner_dept in ("dept_math", "dept_humanities", "dept_basic_science") and a.get("department_id") == request.department_id)
                    ):
                        allotments.append(a)
                        if a_id:
                            seen_allotment_ids.add(a_id)

    # 2. Scope subjects strictly to those allocated or requested for this specific class
    subject_models = []
    seen_sub_ids = set()
    if request.subject_ids:
        for s_id in request.subject_ids:
            if s_id not in seen_sub_ids:
                s_data = await subject_repository.get_by_id(s_id)
                if s_data:
                    subject_models.append(Subject(**s_data) if isinstance(s_data, dict) else s_data)
                    seen_sub_ids.add(s_id)
    elif allotments:
        allocated_sub_ids = [a["subject_id"] for a in allotments if a.get("subject_id")]
        for s_id in allocated_sub_ids:
            if s_id not in seen_sub_ids:
                s_data = await subject_repository.get_by_id(s_id)
                if s_data:
                    subject_models.append(Subject(**s_data) if isinstance(s_data, dict) else s_data)
                    seen_sub_ids.add(s_id)

    # If no subjects are allocated to this class, reject rather than importing all unallocated catalog subjects
    if not subject_models:
        dept_str = f" in department '{request.department_id}'" if request.department_id else ""
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"No subjects have been allocated to class {request.academic_year} Sem {request.semester} Section {clean_sec}{dept_str}. "
                "Automatic timetable generation only includes subjects allocated to this class. "
                "Please allocate faculty to subjects for this section first."
            ),
        )

    # 3. Fetch active eligible rooms and labs from Firestore
    raw_rooms = await room_repository.list_all(filters={"is_active": True, "is_available": True}, limit=300)
    raw_labs = await lab_repository.list_all(filters={"is_active": True, "is_available": True}, limit=300)
    from app.models.entities import Room, Lab, FacultySubjectPreference
    rooms_list = [Room(**r) for r in raw_rooms if r.get("room_type") != "LAB"] if raw_rooms else []
    
    # Merge laboratory inventory
    all_raw_labs = {l["id"]: l for l in raw_labs if l.get("is_active", True) and l.get("is_available", True)}
    for r in raw_rooms:
        if r.get("room_type") == "LAB" and r["id"] not in all_raw_labs:
            all_raw_labs[r["id"]] = r
    labs_list = [Lab(**l) for l in all_raw_labs.values()] if all_raw_labs else []

    # 4. Fetch finalized preferences for soft constraint optimization with boundary normalization
    raw_prefs = await subject_preference_repository.get_finalized_preferences_for_coordinator(
        department_id=request.department_id,
        academic_year=request.academic_year,
        semester=request.semester,
    )
    prefs: List[Any] = []
    seen_pref_ids = set()
    if raw_prefs:
        for p in raw_prefs:
            p_id = p.get("id") if isinstance(p, dict) else getattr(p, "id", None)
            if p_id:
                seen_pref_ids.add(p_id)
            if isinstance(p, dict):
                try:
                    prefs.append(FacultySubjectPreference(**p))
                except Exception:
                    prefs.append(p)
            else:
                prefs.append(p)

    # Also include finalized preferences for cross-department service subjects (e.g. Math, Humanities)
    if request.department_id:
        svc_depts = {
            s.department_id for s in subject_models
            if s.department_id and s.department_id != request.department_id
        }
        for s_dept in svc_depts:
            svc_prefs = await subject_preference_repository.get_finalized_preferences_for_coordinator(
                department_id=s_dept,
                academic_year=request.academic_year,
                semester=request.semester,
            )
            for p in svc_prefs:
                p_id = p.get("id") if isinstance(p, dict) else getattr(p, "id", None)
                if p_id and p_id in seen_pref_ids:
                    continue
                if p_id:
                    seen_pref_ids.add(p_id)
                if isinstance(p, dict):
                    try:
                        prefs.append(FacultySubjectPreference(**p))
                    except Exception:
                        prefs.append(p)
                else:
                    prefs.append(p)

    # 5. Fetch and resolve Dean-locked institutional allotments and slots
    dept_tag = request.department_id.replace("dept_", "") if request.department_id else "firstyear"
    clean_ay = request.academic_year.replace("-", "_")
    target_tt_id = f"tt_{clean_ay}_{dept_tag}_sem{request.semester}_sec{clean_sec.lower()}"
    target_sem_type = determine_semester_type(request.semester)

    locked_allotments = await allotment_repository.list_all(
        filters={"academic_year": request.academic_year, "is_locked": True}
    )
    locked_slots = []
    for l_alt in locked_allotments:
        alt_dept = l_alt.get("department_id")
        alt_sem = l_alt.get("semester")
        alt_sec = l_alt.get("section")

        # Skip if explicitly designated for a different department, semester, or section
        if alt_dept and request.department_id and alt_dept != request.department_id:
            continue
        if alt_sem is not None and alt_sem != request.semester:
            continue
        if alt_sec and alt_sec.replace("Section", "").strip().upper() != clean_sec.upper():
            continue

        l_day = l_alt.get("day") or l_alt.get("day_of_week")
        l_period = l_alt.get("period") or l_alt.get("slot_number") or l_alt.get("startPeriod") or l_alt.get("start_period")

        if not l_day or str(l_day).upper() not in [d.value for d in request.days]:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Dean-locked allotment '{l_alt.get('id', 'unknown')}' "
                    f"({l_alt.get('lock_reason') or l_alt.get('subject_name') or l_alt.get('subject_id') or 'Institutional Slot'}) "
                    f"is incomplete or cannot be resolved: missing or invalid scheduled day '{l_day}'. "
                    "Dean-locked institutional slots must specify an authoritative day."
                ),
            )
        if l_period is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Dean-locked allotment '{l_alt.get('id', 'unknown')}' "
                    f"({l_alt.get('lock_reason') or l_alt.get('subject_name') or l_alt.get('subject_id') or 'Institutional Slot'}) "
                    f"is incomplete or cannot be resolved: missing scheduled period. "
                    "Dean-locked institutional slots must specify an authoritative period."
                ),
            )
        try:
            l_period_int = int(l_period)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Dean-locked allotment '{l_alt.get('id', 'unknown')}' "
                    f"has invalid period value '{l_period}'. Must be an integer between 1 and {request.periods_per_day}."
                ),
            )
        if l_period_int not in range(1, request.periods_per_day + 1):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Dean-locked allotment '{l_alt.get('id', 'unknown')}' "
                    f"period {l_period_int} is out of valid range (1-{request.periods_per_day})."
                ),
            )
        if l_period_int == request.lunch_period:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Dean-locked allotment '{l_alt.get('id', 'unknown')}' "
                    f"is scheduled at period {l_period_int}, which conflicts with institutional lunch break."
                ),
            )

        locked_slots.append({
            "name": l_alt.get("lock_reason") or l_alt.get("subject_name") or l_alt.get("subject_id") or "Dean Institutional Slot",
            "subject_id": l_alt.get("subject_id") or l_alt.get("id"),
            "subject_name": l_alt.get("subject_name") or l_alt.get("lock_reason") or "Institutional Activity",
            "day": str(l_day).upper(),
            "slot_number": l_period_int,
            "period": l_period_int,
            "startPeriod": l_period_int,
            "faculty_id": l_alt.get("faculty_id"),
            "assignedFaculty": l_alt.get("faculty_name") or l_alt.get("faculty_id") or "Institutional Faculty",
            "room_id": l_alt.get("room_id") or l_alt.get("venue"),
            "venue": l_alt.get("room_name") or l_alt.get("venue") or "Auditorium",
            "is_locked": True,
            "locked_by": l_alt.get("locked_by", "usr_dean"),
            "lock_reason": l_alt.get("lock_reason", "Dean-Locked Institutional Assignment"),
        })

    # Also resolve and preserve pre-existing locked slots from timetable_slots for this class
    existing_class_slots = await timetable_slot_repository.list_all(filters={"timetable_id": target_tt_id})
    for s in existing_class_slots:
        if s.get("is_locked"):
            s_day = s.get("day")
            s_p = s.get("slot_number") or s.get("period")
            if not s_day or s_p is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Existing Dean-locked slot '{s.get('id')}' is incomplete: missing day or period.",
                )
            s_day_str = str(s_day.value if hasattr(s_day, "value") else s_day).upper()
            try:
                s_p_int = int(s_p)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Existing Dean-locked slot '{s.get('id')}' has invalid period value '{s_p}'.",
                )
            if not any(ls.get("day") == s_day_str and (ls.get("slot_number") or ls.get("period")) == s_p_int for ls in locked_slots):
                locked_slots.append({
                    "name": s.get("lock_reason") or s.get("subject_name") or s.get("subject_id") or "Preserved Locked Slot",
                    "subject_id": s.get("subject_id"),
                    "subject_name": s.get("subject_name") or "Institutional Activity",
                    "day": s_day_str,
                    "slot_number": s_p_int,
                    "period": s_p_int,
                    "startPeriod": s_p_int,
                    "faculty_id": s.get("faculty_id"),
                    "assignedFaculty": s.get("faculty_name") or s.get("faculty_id") or "Institutional Faculty",
                    "room_id": s.get("room_id"),
                    "venue": s.get("room_name") or s.get("room_id") or "Auditorium",
                    "is_locked": True,
                    "locked_by": s.get("locked_by", "usr_dean"),
                    "lock_reason": s.get("lock_reason", "Preserved Dean-Locked Slot"),
                })

    # 6. Build Institution-wide Busy Masks across all departments and Basic Science
    all_institution_tts = await timetable_repository.list_all(
        filters={"academic_year": request.academic_year}, limit=500
    )
    inst_tt_map = {tt["id"]: tt for tt in all_institution_tts}
    all_institution_slots = await timetable_slot_repository.list_all(limit=2000)

    external_faculty_busy: Dict[Tuple[str, str, int], bool] = {}
    external_rooms_busy: Dict[Tuple[str, str, int], bool] = {}
    external_labs_busy: Dict[Tuple[str, str, int], bool] = {}

    for s in all_institution_slots:
        s_tt_id = s.get("timetable_id")
        # Do not treat the timetable currently being generated as an existing reservation
        if s_tt_id == target_tt_id:
            continue

        parent_tt = inst_tt_map.get(s_tt_id)
        if parent_tt:
            parent_sem = parent_tt.get("semester")
            if parent_sem is not None:
                try:
                    if determine_semester_type(parent_sem) != target_sem_type:
                        continue
                except ValueError:
                    pass

        s_day_val = s.get("day")
        s_day = str(s_day_val.value if hasattr(s_day_val, "value") else s_day_val).upper()
        s_p = s.get("period") or s.get("slot_number", 1)
        s_dur = int(s.get("duration") or s.get("duration_slots") or 1)
        s_fac = s.get("faculty_id")
        s_room = s.get("room_id")
        s_lab = s.get("lab_id")

        if s_day and s_p:
            for step in range(s_dur):
                occupied_p = int(s_p) + step
                if s_fac:
                    external_faculty_busy[(s_fac, s_day, occupied_p)] = True
                if s_room:
                    external_rooms_busy[(s_room, s_day, occupied_p)] = True
                if s_lab:
                    external_labs_busy[(s_lab, s_day, occupied_p)] = True

    # Also include external Dean-locked allotments from other departments in busy masks
    for l_alt in locked_allotments:
        alt_dept = l_alt.get("department_id")
        alt_sec = l_alt.get("section")
        if (alt_dept and alt_dept != request.department_id) or (alt_sec and alt_sec.replace("Section", "").strip().upper() != clean_sec.upper()):
            l_day = str(l_alt.get("day") or l_alt.get("day_of_week") or "").upper()
            l_p = l_alt.get("period") or l_alt.get("slot_number") or l_alt.get("startPeriod")
            l_fac = l_alt.get("faculty_id")
            l_room = l_alt.get("room_id") or l_alt.get("venue")
            if l_day and l_p:
                try:
                    lp_int = int(l_p)
                    if l_fac:
                        external_faculty_busy[(l_fac, l_day, lp_int)] = True
                    if l_room:
                        external_rooms_busy[(l_room, l_day, lp_int)] = True
                except (TypeError, ValueError):
                    pass

    # 7. Conflict-aware fixed classroom selection
    fixed_clr = await fixed_classroom_repository.get_or_create_fixed_classroom(
        department_id=request.department_id,
        academic_year=request.academic_year,
        semester=request.semester,
        section=clean_sec,
    )

    # Gather candidate active eligible classrooms (excluding labs)
    eligible_db_rooms = [
        r for r in rooms_list
        if r.room_type != "LAB"
        and r.is_active
        and r.is_available
        and getattr(r, "availability_status", "AVAILABLE") == "AVAILABLE"
        and (
            not request.department_id
            or r.department_id == request.department_id
            or (request.department_id in getattr(r, "shared_departments", []))
            or getattr(r, "ownership_type", "") == "INSTITUTIONAL"
            or r.department_id is None
        )
    ]

    # Inspect other fixed classrooms to avoid duplicate room assignments across sections/semesters
    existing_fixed = await fixed_classroom_repository.list_all(
        filters={"academic_year": request.academic_year}
    )
    assigned_fixed_room_ids = set()
    for fc in existing_fixed:
        fc_room_id = fc.get("classroom_id")
        if not fc_room_id or fc.get("is_provisional", True):
            continue
        is_same_target = (
            fc.get("department_id") == request.department_id
            and fc.get("semester") == request.semester
            and str(fc.get("section", "")).replace("Section", "").strip().upper() == clean_sec.upper()
        )
        if not is_same_target:
            assigned_fixed_room_ids.add(fc_room_id)

    selected_db_room = None
    min_student_cap = request.student_count or 60

    # If already confirmed (non-provisional), verify it exists and is conflict-free
    if not fixed_clr.get("is_provisional", True) and fixed_clr.get("classroom_id"):
        confirmed = next((r for r in rooms_list if r.id == fixed_clr["classroom_id"]), None)
        if confirmed and confirmed.is_active and confirmed.is_available:
            conf_clash = sum(1 for (rid, d, p) in external_rooms_busy.keys() if rid == confirmed.id)
            if conf_clash == 0:
                selected_db_room = confirmed

    if not selected_db_room and eligible_db_rooms:
        scored = []
        for r in eligible_db_rooms:
            occupancy = sum(1 for (rid, d, p) in external_rooms_busy.keys() if rid == r.id)
            is_fixed_elsewhere = 1 if r.id in assigned_fixed_room_ids else 0
            if request.department_id and r.department_id == request.department_id:
                ownership_tier = 0
            elif request.department_id and request.department_id in getattr(r, "shared_departments", []):
                ownership_tier = 1
            else:
                ownership_tier = 2
            cap_diff = max(0, r.capacity - min_student_cap)
            under_cap = 1 if r.capacity < min_student_cap else 0
            scored.append((occupancy, is_fixed_elsewhere, under_cap, ownership_tier, cap_diff, r))

        scored.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
        zero_clash = [item[5] for item in scored if item[0] == 0]
        if zero_clash:
            selected_db_room = zero_clash[0]
        else:
            dept_label = request.department_id or "First Year"
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"No conflict-free classroom available for {dept_label} Sem {request.semester} Section {clean_sec}. "
                    f"All {len(eligible_db_rooms)} eligible classrooms have schedule collisions in the institutional timetable. "
                    "Please verify room availability or resolve room bookings."
                ),
            )

    if selected_db_room:
        fixed_room = selected_db_room
    else:
        # Preserve provisional fixed-classroom behavior only if no permanent rooms exist in system
        if not eligible_db_rooms and fixed_clr.get("is_provisional", True):
            fixed_room = Room(
                id=fixed_clr["classroom_id"],
                name=fixed_clr["classroom_name"],
                room_number=fixed_clr.get("classroom_name"),
                capacity=fixed_clr.get("capacity", 60),
                building_or_block="Main Academic Block",
                is_available=True,
                availability_status="AVAILABLE",
            )
        else:
            dept_label = request.department_id or "First Year"
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"No active, available classroom found for {dept_label} Sem {request.semester} Section {clean_sec}.",
            )

    # 7. Fetch active soft constraints, institutional duties, and faculty profiles
    active_constraints = await soft_constraint_repository.get_active_constraints(department_id=request.department_id)
    duties = await institutional_duty_repository.list_all(
        filters={"academic_year": request.academic_year, "is_active": True}, limit=100
    )
    from app.models.entities import FacultyProfile
    raw_fac_list = await faculty_repository.list_all(limit=250)
    fac_profiles_map = {f["id"]: FacultyProfile(**f) for f in raw_fac_list}
    if request.department_id is None and not fac_profiles_map:
        prov_fac_id = "fac_firstyear_provisional"
        fac_profiles_map[prov_fac_id] = FacultyProfile(
            id=prov_fac_id,
            name="Provisional Basic Science Faculty",
            email="basic.science@sode-edu.in",
            department_id="dept_basic_science",
            max_weekly_hours=16,
        )

    # 8. Run Centralized Google OR-Tools CP-SAT Solver with Institution-wide Busy Masks
    response = timetable_solver.solve(
        request=request,
        subjects=subject_models,
        allotments=allotments,
        faculty_profiles=fac_profiles_map,
        rooms=rooms_list,
        labs=labs_list,
        institutional_locked_slots=locked_slots,
        external_faculty_busy=external_faculty_busy,
        external_rooms_busy=external_rooms_busy,
        external_labs_busy=external_labs_busy,
        faculty_preferences=prefs,
        fixed_classroom=fixed_room,
        soft_constraints=active_constraints,
        institutional_duties=duties,
    )

    # 9. Persist timetable container and slots as DRAFT if solve succeeded
    if response.status in ("OPTIMAL", "FEASIBLE"):
        tt_id = response.timetable_id

        # Delete prior non-locked slots for this class timetable to prevent duplicate slots during regeneration
        # Preserve all existing locked slots
        old_slots = await timetable_slot_repository.list_all(filters={"timetable_id": tt_id})
        for os in old_slots:
            if os.get("id") and not os.get("is_locked"):
                await timetable_slot_repository.delete(os["id"])

        tt_data = {
            "id": tt_id,
            "academic_year": request.academic_year,
            "semester_type": target_sem_type.value,
            "department_id": request.department_id,
            "semester": request.semester,
            "section": clean_sec,
            "status": TimetableStatus.DRAFT.value,
            "generation_status": "GENERATED",
            "fixed_classroom_id": fixed_clr["classroom_id"],
            "solver_diagnostics": response.diagnostics,
        }
        existing_tt = await timetable_repository.get_by_id(tt_id)
        if existing_tt:
            await timetable_repository.update(tt_id, tt_data)
        else:
            await timetable_repository.create(doc_id=tt_id, data=tt_data)
        # Save slots (insert or update locked slots, insert new generated slots)
        assigned_faculty_set = set()
        for s in response.slots:
            slot_id = s.get("id")
            if slot_id:
                existing_slot = await timetable_slot_repository.get_by_id(slot_id)
                if existing_slot:
                    await timetable_slot_repository.update(slot_id, s)
                else:
                    await timetable_slot_repository.create(doc_id=slot_id, data=s)
            if s.get("faculty_id"):
                assigned_faculty_set.add(s["faculty_id"])

        # Update workload records for all participating faculty
        for f_id in assigned_faculty_set:
            if f_id.startswith("fac_firstyear_provisional"):
                continue
            try:
                await workload_service.recalculate_and_persist_faculty_workload(
                    faculty_id=f_id,
                    academic_year=request.academic_year,
                    semester=request.semester,
                    department_id=request.department_id,
                )
            except Exception as e:
                logger.warning("Failed to recalculate workload for %s: %s", f_id, e)

        await cache_manager.invalidate_timetable(tt_id, request.department_id)
        realtime_broadcaster.broadcast(
            "TIMETABLE_SAVED",
            tt_id,
            {"timetable_id": tt_id, "department_id": request.department_id},
        )

    return response


@router.post("/{timetable_id}/validate", response_model=TimetableValidationResponse)
async def validate_timetable(
    timetable_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Runs complete constraint and clash validation on an existing timetable schedule."""
    tt = await timetable_repository.get_or_raise(timetable_id)
    check_department_access(auth_ctx, tt.get("department_id"))

    # Fetch slots for this timetable
    slots_data = await timetable_slot_repository.list_all(filters={"timetable_id": timetable_id})
    slots = [TimetableSlot(**s) for s in slots_data]

    # Fetch maps
    raw_subs = await subject_repository.list_all(limit=200)
    subs_map = {s["id"]: Subject(**s) for s in raw_subs}

    raw_rooms = await room_repository.list_all(limit=100)
    from app.models.entities import Room, Lab, FacultyProfile
    rooms_map = {r["id"]: Room(**r) for r in raw_rooms}

    raw_labs = await lab_repository.list_all(limit=100)
    labs_map = {l["id"]: Lab(**l) for l in raw_labs}

    raw_fac = await faculty_repository.list_all(limit=200)
    fac_map = {f["id"]: FacultyProfile(**f) for f in raw_fac}

    duties = await institutional_duty_repository.list_all(filters={"is_active": True}, limit=100)

    return schedule_validator.validate_slots(
        slots=slots,
        subjects_map=subs_map,
        faculty_map=fac_map,
        rooms_map=rooms_map,
        labs_map=labs_map,
        institutional_duties=duties,
    )


@router.get("/faculty/{faculty_id}", response_model=List[TimetableSlot])
async def get_faculty_master_timetable(
    faculty_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """
    Retrieves complete schedule for an individual faculty member across all departments,
    sections, and semesters (e.g. Basic Science faculty teaching across Engineering sections).
    Non-coordinators only receive slots belonging to PUBLISHED timetables.
    """
    slots = await timetable_slot_repository.list_all(filters={"faculty_id": faculty_id})
    if not auth_ctx.is_coordinator:
        published_tts = await timetable_repository.list_all(
            filters={"status": TimetableStatus.PUBLISHED.value}, limit=500
        )
        published_ids = {t["id"] for t in published_tts if t.get("id")}
        return [s for s in slots if s.get("timetable_id") in published_ids]
    return slots


@router.get("/department/{department_id}", response_model=List[Timetable])
async def get_department_timetables(
    department_id: str,
    academic_year: Optional[str] = None,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Retrieves timetable schedules for a specific academic department with draft protection."""
    filters: Dict[str, Any] = {"department_id": department_id}
    if not auth_ctx.is_coordinator:
        filters["status"] = TimetableStatus.PUBLISHED.value
    elif not auth_ctx.is_admin:
        check_department_access(auth_ctx, department_id)
    if academic_year:
        filters["academic_year"] = academic_year
    return await timetable_repository.list_all(filters=filters)


@router.get("", response_model=List[Timetable], include_in_schema=False)
@router.get("/", response_model=List[Timetable])
async def list_timetables(
    academic_year: Optional[str] = None,
    department_id: Optional[str] = None,
    semester: Optional[int] = Query(default=None, ge=1, le=8),
    semester_type: Optional[SemesterType] = None,
    section: Optional[str] = None,
    status_filter: Optional[TimetableStatus] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Lists timetable schedules with role-based draft filtering."""
    filters = {}
    if not auth_ctx.is_coordinator:
        filters["status"] = TimetableStatus.PUBLISHED.value
    elif status_filter:
        filters["status"] = status_filter.value

    if auth_ctx.is_coordinator and not auth_ctx.is_admin:
        target_dept = department_id or auth_ctx.department_id
        check_department_access(auth_ctx, target_dept)
        filters["department_id"] = auth_ctx.department_id
    elif department_id:
        filters["department_id"] = department_id

    if academic_year:
        filters["academic_year"] = academic_year
    if semester:
        filters["semester"] = semester
    if semester_type:
        filters["semester_type"] = semester_type.value
    if section:
        filters["section"] = section

    return await timetable_repository.list_all(filters=filters, limit=limit, offset=offset)


@router.get("/{timetable_id}", response_model=Timetable)
async def get_timetable(
    timetable_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Fetches a timetable by ID."""
    tt = await timetable_repository.get_or_raise(timetable_id)
    if not auth_ctx.is_coordinator and tt.get("status") != TimetableStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timetable '{timetable_id}' was not found or is currently in draft.",
        )
    if auth_ctx.is_coordinator:
        check_department_access(auth_ctx, tt.get("department_id"))
    return tt


@router.put("/{timetable_id}", response_model=Timetable)
async def update_timetable(
    timetable_id: str,
    payload: TimetableUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates timetable status (e.g. DRAFT -> PUBLISHED)."""
    existing = await timetable_repository.get_or_raise(timetable_id)
    check_department_access(auth_ctx, existing.get("department_id"))
    updated = await timetable_repository.update(timetable_id, payload.model_dump(exclude_unset=True))
    await cache_manager.invalidate_timetable(timetable_id, existing.get("department_id"))
    return updated


@router.delete("/{timetable_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_timetable(
    timetable_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes a draft timetable and cascades removal of child slots."""
    existing = await timetable_repository.get_or_raise(timetable_id)
    check_department_access(auth_ctx, existing.get("department_id"))
    await timetable_repository.delete(timetable_id)
    await cache_manager.invalidate_timetable(timetable_id, existing.get("department_id"))

"""Timetable master schedules router with CP-SAT generation, validation, and department scoping."""

import asyncio
import hashlib
import inspect
import logging
import time
from typing import List, Optional, Dict, Any, Callable, Awaitable, Tuple, Set

logger = logging.getLogger("aqs.timetables")
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import (
    Timetable,
    TimetableStatus,
    SemesterType,
    UserRole,
    Subject,
    TimetableSlot,
    DayOfWeek,
    Room,
    Lab,
    FacultySubjectPreference,
    FacultyProfile,
)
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
    common_institutional_event_repository,
    institutional_assignment_repository,
    section_repository,
)
from app.services.academic_resolution import (
    detect_first_year_ambiguity,
    filter_subjects_for_section_metadata,
    get_effective_ranked_preferences,
    build_generation_preference_snapshot,
    validate_cycle_value,
    validate_stream_value,
)
from app.services.solver import timetable_solver, resolve_working_days, BASIC_SCIENCE_DEPT_IDS
from app.core.facility_groups import get_physical_facility_key
from app.services.validator import schedule_validator
from app.services.workload_service import workload_service, determine_semester_type
from app.services.common_event_service import (
    classify_subject_priority_role,
    normalize_common_events_from_sources,
)
from app.services.timetable_integrity import schedule_state_fingerprint
from app.services.constraint_manager import constraint_manager
from app.core.firebase import firebase_manager
from app.core.realtime import realtime_broadcaster
from app.core.config import settings
from app.core.cache import cache_manager, DistributedLockUnavailableError
from app.core.exceptions import (
    ConcurrencyConflictError,
    DuplicateEntityError,
    EntityNotFoundError,
    RelationshipValidationError,
)
from app.core.dependencies import (
    require_coordinator_or_admin,
    get_optional_user_context,
    get_current_user_context,
    check_department_access,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/timetables", tags=["Timetables"])


def _is_first_year_tt(tt_doc: dict) -> bool:
    return bool(
        tt_doc.get("semester") in (1, 2)
        or tt_doc.get("cycle")
        or tt_doc.get("program_type") == "BASIC_SCIENCE"
    )


def _is_tt_authorized_for_draft_read(auth_ctx: AuthContext, tt_doc: Optional[dict]) -> bool:
    if not tt_doc:
        return False
    if tt_doc.get("status") == TimetableStatus.PUBLISHED.value:
        return True
    if not auth_ctx.is_coordinator:
        return False
    if auth_ctx.is_admin:
        return True
    try:
        check_department_access(
            auth_ctx,
            tt_doc.get("department_id"),
            allow_basic_science_first_year=_is_first_year_tt(tt_doc),
        )
        return True
    except HTTPException:
        return False


@router.post("/", response_model=Timetable, status_code=status.HTTP_201_CREATED)
async def create_timetable(
    payload: TimetableCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Initializes a master timetable container. Department optional for First Year."""
    if payload.status != TimetableStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="New timetables must start in DRAFT status.",
        )
    is_first_year = bool(payload.semester in (1, 2) or getattr(payload, "cycle", None))
    check_department_access(
        auth_ctx,
        payload.department_id,
        allow_basic_science_first_year=is_first_year,
    )
    create_data = payload.model_dump()
    create_data.update({
        "status": TimetableStatus.DRAFT.value,
        "generation_status": "PENDING",
        "is_complete": False,
        "required_session_count": None,
        "scheduled_session_count": None,
        "unscheduled_session_count": None,
        "required_hours": None,
        "scheduled_hours": None,
        "unscheduled_sessions": [],
        "unscheduled_reasons": [],
        "solver_status": None,
        "generation_diagnostics": None,
    })
    created = await timetable_repository.create(payload.id, create_data)
    await cache_manager.invalidate_timetable(created["id"], payload.department_id)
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
    if payload.status != TimetableStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Draft placement saves cannot finalize or publish a timetable.",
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

    # Check department access (First-Year department_id=None only permitted for Basic Science Coordinator / Admin)
    check_department_access(
        auth_ctx,
        payload.department_id,
        allow_basic_science_first_year=is_first_year,
    )

    draft_data = {
        "academic_year": payload.academic_year,
        "semester": payload.semester,
        "semester_type": payload.semester_type,
        "department_id": None if is_first_year else payload.department_id,
        "section": payload.section,
        "cycle": payload.cycle,
        "status": payload.status,
    }

    placements_data = [p.model_dump() for p in payload.placements]

    # Collect previously assigned faculty + co-faculty before replacing draft placements
    previous_slots = await timetable_slot_repository.list_all(
        filters={"timetable_id": effective_id}, limit=500
    )
    affected_faculty = {
        fid
        for s in previous_slots
        for fid in [s.get("faculty_id"), *(s.get("co_faculty_ids") or [])]
        if fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned")
    }

    result = await timetable_repository.save_draft_placements(
        timetable_id=effective_id,
        timetable_data=draft_data,
        placements=placements_data,
    )

    # Immediately invalidate timetable/slot Redis caches before workload recalc or SSE broadcast
    await cache_manager.invalidate_timetable(effective_id, payload.department_id)

    # Automatically recalculate and persist authoritative workload for all affected faculty (lead + co-faculty + removed)
    for p in payload.placements:
        p_fac = getattr(p, "faculty_id", None)
        if p_fac and str(p_fac).strip() not in ("", "fac_unassigned", "Unassigned"):
            affected_faculty.add(p_fac)
        for cf in getattr(p, "co_faculty_ids", None) or []:
            if cf and str(cf).strip() not in ("", "fac_unassigned", "Unassigned"):
                affected_faculty.add(cf)

    workload_errors: List[str] = []
    for fac_id in sorted(affected_faculty):
        try:
            await workload_service.recalculate_and_persist_faculty_workload(
                faculty_id=fac_id,
                academic_year=payload.academic_year,
                semester=payload.semester,
                department_id=payload.department_id,
            )
        except Exception as exc:
            err_msg = f"Workload recalculation failed for faculty={fac_id}: {exc}"
            logger.error(err_msg)
            workload_errors.append(err_msg)

    await cache_manager.invalidate_workload_records()

    realtime_broadcaster.broadcast(
        "TIMETABLE_SAVED",
        effective_id,
        {
            "timetable_id": effective_id,
            "department_id": None if is_first_year else payload.department_id,
            "status": payload.status.value,
            "slot_count": len(placements_data),
        },
    )
    if workload_errors and isinstance(result, dict):
        result["workload_warnings"] = workload_errors
        base_msg = str(result.get("message") or "Draft placements saved.")
        result["message"] = f"{base_msg} Warning: {'; '.join(workload_errors)}"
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
                matches = await repo.list_all_paginated(filters={"year": academic_year})
                if matches:
                    doc = matches[0]

            if doc:
                count = doc.get("working_days_per_week") or doc.get("working_days_count")
        except Exception as e:
            logger.warning(f"Failed to resolve academic year working days for '{academic_year}': {e}")

    return resolve_working_days(working_days_count=count)


async def _parallel_fetch(factories: List[Callable[[], Any]]) -> List[Any]:
    """
    Executes synchronous-gRPC repository coroutines concurrently on threadpool workers
    when a running asyncio loop is present, falling back to sequential coroutine
    execution inside zero-loop synchronous test trampolines.
    """
    if not factories:
        return []
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        results = []
        for fn in factories:
            res = fn()
            if inspect.isawaitable(res) or hasattr(res, "send"):
                results.append(await res)
            else:
                results.append(res)
        return results

    def _run_sync(fn: Callable[[], Any]) -> Any:
        coro = fn()
        if not (inspect.isawaitable(coro) or hasattr(coro, "send")):
            return coro
        stack = [coro]
        val = None
        exc = None
        while stack:
            cur = stack[-1]
            try:
                nxt = cur.throw(exc) if exc else cur.send(val)
                exc = None
                val = None
                if hasattr(nxt, "send"):
                    stack.append(nxt)
                else:
                    stack.pop()
                    val = nxt
            except StopIteration as e:
                stack.pop()
                val = e.value
            except Exception as e:
                stack.pop()
                exc = e
                if not stack:
                    raise exc
        return val

    return list(await asyncio.gather(*(asyncio.to_thread(_run_sync, fn) for fn in factories)))


@router.post("/generate", response_model=TimetableGenerationResponse)
async def generate_timetable(
    request: TimetableGenerationRequest,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Automatic Timetable Generation using Google OR-Tools CP-SAT.

    Priority Hierarchy:
    1. Laboratory subjects (all practicals & batches, strict lab capacity, 1/2/3-faculty teams)
    2. Synchronized Common Institutional Events (NSS 2-period blocks, Placement)
    3. Theory lecture subjects (compact daily placement, zero avoidable middle free periods)
    4. Tutorials & low-priority sessions toward the end of the day

    Supports dry_run=True to return proposed timetable, validation, and faculty explanations
    with strictly zero Firestore writes or cache mutations.
    """
    is_first_year = bool(request.semester in (1, 2) or getattr(request, "cycle", None))
    check_department_access(
        auth_ctx,
        request.department_id,
        allow_basic_science_first_year=is_first_year,
    )

    clean_sec = request.section.replace("Section", "").strip()
    dept_tag = request.department_id.replace("dept_", "") if request.department_id else "firstyear"
    clean_ay = request.academic_year.replace("-", "_")
    target_tt_id = f"tt_{clean_ay}_{dept_tag}_sem{request.semester}_sec{clean_sec.lower()}"
    target_sem_type = determine_semester_type(request.semester)
    fixed_doc_id = f"fcr_{request.academic_year}_{request.department_id or 'firstyear'}_sem{request.semester}_{clean_sec.lower()}"

    allot_filters = {
        "academic_year": request.academic_year,
        "semester": request.semester,
    }

    t_req_start = time.perf_counter()
    db_obj = getattr(firebase_manager, "_db", None)
    is_mock_db = db_obj is not None and db_obj.__class__.__name__ == "MockFirestoreClient"
    db_scope = f"mock_{id(db_obj)}" if is_mock_db else "prod"
    use_redis = not is_mock_db
    if use_redis:
        await cache_manager.ensure_initialized(skip_redis=False)

    cache_hits = 0
    cache_misses = 0
    firestore_reads = 0

    epochs = await cache_manager.get_scheduling_epochs(
        ["config", "allotments", "facilities", "preferences", "subjects", "faculty", "timetables"],
        db_scope=db_scope,
        use_redis=use_redis,
    )

    _MISSING_DOC_SENTINEL = {"__aqs_missing__": True}
    _NEGATIVE_CACHE_TTL = 120
    _SCHED_TT_EPOCH_TTL = max(180, settings.CACHE_TTL_TIMETABLE_DRAFT)

    async def _cached_batch_fetch(specs: List[Tuple[str, str, int, Callable[[], Any]]]) -> List[Any]:
        """Resolves multiple version-keyed inputs via 1 Redis MGET, fetching only misses from Firestore."""
        nonlocal cache_hits, cache_misses, firestore_reads
        if not specs:
            return []
        keys = [s[0] for s in specs]
        cached_map = await cache_manager.get_many(keys, use_redis=use_redis)
        miss_indices = [i for i, k in enumerate(keys) if k not in cached_map]
        cache_hits += len(specs) - len(miss_indices)
        cache_misses += len(miss_indices)

        if miss_indices:
            miss_vals = await _parallel_fetch([specs[i][3] for i in miss_indices])
            firestore_reads += len(miss_indices)
            to_store: Dict[str, Tuple[Any, int]] = {}
            for idx, val in zip(miss_indices, miss_vals):
                k, ttl = specs[idx][0], specs[idx][2]
                cached_map[k] = val
                if val is not None:
                    to_store[k] = (val, ttl)
                else:
                    to_store[k] = (_MISSING_DOC_SENTINEL, min(ttl, _NEGATIVE_CACHE_TTL))
            if to_store:
                await cache_manager.set_many(to_store, use_redis=use_redis)

        out = []
        for k in keys:
            val = cached_map.get(k)
            if isinstance(val, dict) and val.get("__aqs_missing__"):
                val = None
            out.append(val)
        return out

    async def _cached_document_batch_fetch(
        domain: str,
        epoch: int,
        document_ids: List[str],
        ttl_seconds: int,
        repository: Any,
    ) -> List[Optional[Dict[str, Any]]]:
        """Uses per-document cache keys with bounded Firestore BatchGet requests + safe negative caching."""
        nonlocal cache_hits, cache_misses, firestore_reads
        unique_ids = list(dict.fromkeys(doc_id for doc_id in document_ids if doc_id))
        if not unique_ids:
            return []

        keys = [
            cache_manager.key_sched(db_scope, domain, epoch, f"item:{doc_id}")
            for doc_id in unique_ids
        ]
        cached_map = await cache_manager.get_many(keys, use_redis=use_redis)
        missing_indices = [i for i, key in enumerate(keys) if key not in cached_map]
        cache_hits += len(unique_ids) - len(missing_indices)
        cache_misses += len(missing_indices)
        if missing_indices:
            missing_ids = [unique_ids[i] for i in missing_indices]
            fetched_groups = await _parallel_fetch([
                lambda ids=missing_ids: repository.get_many_by_ids(ids)
            ])
            fetched = fetched_groups[0]
            firestore_reads += max(1, (len(missing_ids) + 99) // 100)
            cache_values: Dict[str, Tuple[Any, int]] = {}
            for index, value in zip(missing_indices, fetched):
                key = keys[index]
                cached_map[key] = value
                if value is not None:
                    cache_values[key] = (value, ttl_seconds)
                else:
                    cache_values[key] = (_MISSING_DOC_SENTINEL, min(ttl_seconds, _NEGATIVE_CACHE_TTL))
            if cache_values:
                await cache_manager.set_many(cache_values, use_redis=use_redis)
        out: List[Optional[Dict[str, Any]]] = []
        for key in keys:
            val = cached_map.get(key)
            if isinstance(val, dict) and val.get("__aqs_missing__"):
                val = None
            out.append(val)
        return out

    # Phase 1 Parallel Repository Reads with Versioned Redis Cache
    p1_specs: List[Tuple[str, str, int, Callable[[], Any]]] = []
    explicit_days = (request.days is not None or getattr(request, "working_days_count", None) is not None)
    if not explicit_days:
        ay_key = cache_manager.key_sched(db_scope, "config", epochs["config"], f"ay:{request.academic_year}")
        p1_specs.append((
            ay_key, "days", settings.CACHE_TTL_DEPARTMENTS,
            lambda: resolve_academic_year_working_days(academic_year=request.academic_year),
        ))
    p1_specs.extend([
        (
            cache_manager.key_sched(db_scope, "allotments", epochs["allotments"], f"ay:{request.academic_year}:sem{request.semester}"),
            "allots", settings.CACHE_TTL_FACULTY,
            lambda: allotment_repository.list_all_paginated(filters=allot_filters),
        ),
        (
            cache_manager.key_sched(db_scope, "facilities", epochs["facilities"], "rooms:active"),
            "rooms", settings.CACHE_TTL_ROOMS,
            lambda: room_repository.list_all_paginated(filters={"is_active": True, "is_available": True}),
        ),
        (
            cache_manager.key_sched(db_scope, "facilities", epochs["facilities"], "labs:active"),
            "labs", settings.CACHE_TTL_LABS,
            lambda: lab_repository.list_all_paginated(filters={"is_active": True, "is_available": True}),
        ),
        (
            cache_manager.key_sched(db_scope, "preferences", epochs["preferences"], f"gen:{request.department_id or 'global'}:{request.academic_year}:sem{request.semester}"),
            "prefs", settings.CACHE_TTL_PREFERENCES,
            lambda: subject_preference_repository.get_preferences_for_generation(
                department_id=request.department_id,
                academic_year=request.academic_year,
                semester=request.semester,
            ),
        ),
        (
            cache_manager.key_sched(db_scope, "sections", epochs.get("sections", 0), f"sec:{request.academic_year}:sem{request.semester}"),
            "sections", settings.CACHE_TTL_SECTIONS,
            lambda: section_repository.list_all_paginated(
                filters={"academic_year": request.academic_year, "semester": request.semester}
            ),
        ),
        (
            cache_manager.key_sched(db_scope, "timetables", epochs["timetables"], f"list:{request.academic_year}"),
            "tts", _SCHED_TT_EPOCH_TTL,
            lambda: timetable_repository.list_all_paginated(filters={"academic_year": request.academic_year}),
        ),
        (
            cache_manager.key_sched(db_scope, "facilities", epochs["facilities"], f"fixed:{request.academic_year}"),
            "fixed", settings.CACHE_TTL_ROOMS,
            lambda: fixed_classroom_repository.list_all_paginated(filters={"academic_year": request.academic_year}),
        ),
        (
            cache_manager.key_sched(db_scope, "config", epochs["config"], f"soft:{request.department_id or 'global'}:fy{int(request.semester in (1, 2))}:dr{int(request.dry_run)}"),
            "soft", settings.CACHE_TTL_PREFERENCES,
            lambda: (
                soft_constraint_repository.get_active_constraints(
                    department_id=request.department_id,
                    is_first_year=(request.semester in (1, 2)),
                )
                if request.dry_run
                else constraint_manager.get_active_constraints(
                    department_id=request.department_id,
                    is_first_year=(request.semester in (1, 2)),
                )
            ),
        ),
        (
            cache_manager.key_sched(db_scope, "config", epochs["config"], f"duties:{request.academic_year}"),
            "duties", settings.CACHE_TTL_PREFERENCES,
            lambda: institutional_duty_repository.list_all_paginated(
                filters={"academic_year": request.academic_year, "is_active": True}
            ),
        ),
        (
            cache_manager.key_sched(db_scope, "timetables", epochs["timetables"], f"cev:{request.academic_year}"),
            "cev", _SCHED_TT_EPOCH_TTL,
            lambda: common_institutional_event_repository.list_all_paginated(
                filters={"academic_year": request.academic_year, "is_active": True}
            ),
        ),
        (
            cache_manager.key_sched(db_scope, "timetables", epochs["timetables"], f"inst:{request.academic_year}"),
            "inst", _SCHED_TT_EPOCH_TTL,
            lambda: institutional_assignment_repository.list_all_paginated(
                filters={"academic_year": request.academic_year}
            ),
        ),
    ])
    if request.department_id is not None and request.semester >= 3 and not request.subject_ids:
        p1_specs.extend([
            (
                cache_manager.key_sched(db_scope, "subjects", epochs["subjects"], f"dept:{request.department_id}:sem{request.semester}"),
                "dept_subs", settings.CACHE_TTL_SUBJECTS,
                lambda: subject_repository.list_all_paginated(
                    filters={"department_id": request.department_id, "semester": request.semester}
                ),
            ),
            (
                cache_manager.key_sched(db_scope, "subjects", epochs["subjects"], f"svc_dept_subs:sem{request.semester}"),
                "svc_dept_subs", settings.CACHE_TTL_SUBJECTS,
                lambda: subject_repository.list_all_paginated(
                    filters={"semester": request.semester},
                    in_filter=("department_id", ["dept_math", "dept_humanities"]),
                ),
            ),
        ])

    p1_results = await _cached_batch_fetch(p1_specs)
    p1_by_name = {spec[1]: val for spec, val in zip(p1_specs, p1_results)}

    if explicit_days:
        resolved_days = resolve_working_days(
            working_days_count=getattr(request, "working_days_count", None),
            explicit_days=request.days,
        )
    else:
        raw_days = p1_by_name.get("days") or []
        resolved_days = [d if isinstance(d, DayOfWeek) else DayOfWeek(str(d).upper()) for d in raw_days]

    all_allots = p1_by_name.get("allots") or []
    raw_rooms = p1_by_name.get("rooms") or []
    raw_labs = p1_by_name.get("labs") or []
    raw_prefs = p1_by_name.get("prefs") or []
    all_institution_tts = p1_by_name.get("tts") or []
    existing_fixed = p1_by_name.get("fixed") or []
    active_constraints = p1_by_name.get("soft") or []
    duties = p1_by_name.get("duties") or []
    raw_common_events = p1_by_name.get("cev") or []
    raw_inst_assignments = p1_by_name.get("inst") or []
    raw_sections = p1_by_name.get("sections") or []

    fixed_clr_raw = next((fc for fc in existing_fixed if fc.get("id") == fixed_doc_id), None)
    if fixed_clr_raw is None and not request.dry_run:
        fixed_clr_raw = (await _parallel_fetch([
            lambda: fixed_classroom_repository.get_or_create_fixed_classroom(
                department_id=request.department_id,
                academic_year=request.academic_year,
                semester=request.semester,
                section=clean_sec,
            )
        ]))[0]
        firestore_reads += 1

    if request.days is None:
        request.days = resolved_days

    if fixed_clr_raw is None:
        year_str = "year1" if request.semester <= 2 else ("year2" if request.semester <= 4 else ("year3" if request.semester <= 6 else "year4"))
        dept_label = request.department_id.replace("dept_", "").upper() if request.department_id else "FIRST YEAR"
        fixed_clr = {
            "id": fixed_doc_id,
            "department_id": request.department_id,
            "academic_year": request.academic_year,
            "semester": request.semester,
            "section": clean_sec.upper(),
            "classroom_id": f"classroom_{dept_tag}_{year_str}_section_{clean_sec.lower()}",
            "classroom_name": f"Provisional Classroom ({dept_label} Sem {request.semester} Sec {clean_sec.upper()})",
            "is_provisional": True,
            "capacity": request.student_count or 60,
        }
    else:
        fixed_clr = fixed_clr_raw

    # Deduplicated subject lookups via cached batch fetch
    section_allots = [
        a for a in all_allots
        if a.get("section", "").replace("Section", "").strip().upper() == clean_sec.upper()
    ]
    candidate_sub_ids: List[str] = []
    seen_cand_sub: Set[str] = set()
    for a in section_allots:
        sid = a.get("subject_id")
        if sid and sid not in seen_cand_sub:
            candidate_sub_ids.append(sid)
            seen_cand_sub.add(sid)
    for sid in (request.subject_ids or []):
        if sid and sid not in seen_cand_sub:
            candidate_sub_ids.append(sid)
            seen_cand_sub.add(sid)

    fetched_subjects = await _cached_document_batch_fetch(
        "subjects",
        epochs["subjects"],
        candidate_sub_ids,
        settings.CACHE_TTL_SUBJECTS,
        subject_repository,
    )
    dept_curriculum_subs = (p1_by_name.get("dept_subs") or []) + (p1_by_name.get("svc_dept_subs") or [])
    subject_cache: Dict[str, Dict[str, Any]] = {
        sid: sdoc for sid, sdoc in zip(candidate_sub_ids, fetched_subjects) if sdoc
    }
    for sdoc in dept_curriculum_subs:
        if sdoc and sdoc.get("id") and sdoc["id"] not in subject_cache:
            subject_cache[sdoc["id"]] = sdoc

    # Match section allotments and distinguish subject-owning dept vs receiving dept
    allotments = []
    seen_allotment_ids = set()
    for a in section_allots:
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
            if not allot_dept or allot_dept in (
                "dept_basic_science", "dept_firstyear", "dept_math", "dept_physics", "dept_chemistry"
            ):
                is_match = True
        else:
            if target_dept == request.department_id or allot_dept == request.department_id:
                is_match = True
            elif request.subject_ids and a.get("subject_id") in request.subject_ids:
                is_match = True

        if is_match:
            allotments.append(a)
            if a_id:
                seen_allotment_ids.add(a_id)

    # Also include cross-department service subjects (Math, Humanities)
    if request.department_id and not request.subject_ids:
        for a in section_allots:
            a_id = a.get("id")
            if a_id and a_id in seen_allotment_ids:
                continue
            sub_doc = subject_cache.get(a.get("subject_id"))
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

    # 2. Scope subjects strictly from deduplicated subject_cache + section cycle/stream metadata
    matched_section_doc = next(
        (
            sec for sec in raw_sections
            if str(sec.get("section") or sec.get("name") or "").strip().upper() == clean_sec.upper()
            and (request.department_id is None or sec.get("department_id") == request.department_id)
        ),
        None,
    )
    try:
        req_cycle = validate_cycle_value(getattr(request, "cycle", None), allow_both=False)
        req_stream = validate_stream_value(getattr(request, "stream", None))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    doc_cycle = (matched_section_doc or {}).get("cycle")
    doc_stream = (matched_section_doc or {}).get("stream")
    if doc_cycle and req_cycle and str(doc_cycle).strip().upper() != req_cycle:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Client-supplied cycle '{req_cycle}' conflicts with verified section cycle '{doc_cycle}'.",
        )
    if doc_stream and req_stream and str(doc_stream).strip().upper() != req_stream:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Client-supplied stream '{req_stream}' conflicts with verified section stream '{doc_stream}'.",
        )

    effective_cycle = str(doc_cycle).strip().upper() if doc_cycle else req_cycle
    effective_stream = str(doc_stream).strip().upper() if doc_stream else req_stream
    unmapped_section_warning: Optional[str] = None
    if request.semester in (1, 2) and (not effective_cycle or not effective_stream):
        missing_parts = []
        if not effective_cycle:
            missing_parts.append("cycle")
        if not effective_stream:
            missing_parts.append("stream")
        unmapped_section_warning = (
            f"First-year section '{clean_sec}' (Sem {request.semester}, AY {request.academic_year}) "
            f"is missing verified {', '.join(missing_parts)} mapping; unmapped metadata was not inferred."
        )

    subject_models = []
    seen_sub_ids = set()
    if request.subject_ids:
        ordered_sub_ids = request.subject_ids
    elif request.department_id is not None and request.semester >= 3:
        ordered_sub_ids = [
            a["subject_id"] for a in allotments if a.get("subject_id")
        ] + [
            s["id"] for s in dept_curriculum_subs if s.get("id")
        ]
    else:
        ordered_sub_ids = [
            a["subject_id"] for a in allotments if a.get("subject_id")
        ]
    for s_id in ordered_sub_ids:
        if s_id not in seen_sub_ids:
            s_data = subject_cache.get(s_id)
            if s_data:
                subject_models.append(Subject(**s_data) if isinstance(s_data, dict) else s_data)
                seen_sub_ids.add(s_id)

    if request.semester in (1, 2) and (not effective_cycle or not effective_stream):
        ambiguity = detect_first_year_ambiguity([s.model_dump() for s in subject_models])
        if matched_section_doc is not None or ambiguity["has_mixed_cycles"] or ambiguity["has_mixed_streams"]:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=unmapped_section_warning,
            )

    if subject_models and (effective_cycle or effective_stream):
        filtered_info = filter_subjects_for_section_metadata(
            [s.model_dump() for s in subject_models],
            semester=request.semester,
            cycle=effective_cycle,
            stream=effective_stream,
        )
        allowed_ids = {s.get("id") for s in filtered_info["subjects"] if s.get("id")}
        subject_models = [s for s in subject_models if s.id in allowed_ids]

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

    # 3. Venues setup
    rooms_list = [Room(**r) for r in raw_rooms if r.get("room_type") != "LAB"] if raw_rooms else []
    all_raw_labs = {l["id"]: l for l in raw_labs if l.get("is_active", True) and l.get("is_available", True)}
    for r in raw_rooms:
        if r.get("room_type") == "LAB" and r["id"] not in all_raw_labs:
            all_raw_labs[r["id"]] = r
    labs_list = [Lab(**l) for l in all_raw_labs.values()] if all_raw_labs else []

    # 4. Preferences + Phase 2 Scoped Concurrent Reads (Service Prefs, Same-Term Slots, Relevant Faculty)
    prefs: List[Any] = []
    seen_pref_ids = set()
    for p in (raw_prefs or []):
        p_id = p.get("id") if isinstance(p, dict) else getattr(p, "id", None)
        if p_id:
            seen_pref_ids.add(p_id)
        try:
            prefs.append(FacultySubjectPreference(**p) if isinstance(p, dict) else p)
        except Exception:
            prefs.append(p)

    svc_depts = sorted({
        s.department_id for s in subject_models
        if request.department_id and s.department_id and s.department_id != request.department_id
    })

    # Scope institution timetable slot reads ONLY to timetables of matching ODD/EVEN term
    same_term_tt_ids: List[str] = []
    inst_tt_map = {tt["id"]: tt for tt in all_institution_tts if tt.get("id")}
    for tt in all_institution_tts:
        tt_id = tt.get("id")
        if not tt_id or tt_id == target_tt_id:
            continue
        p_sem = tt.get("semester")
        if p_sem is not None:
            try:
                if determine_semester_type(p_sem) != target_sem_type:
                    continue
            except ValueError:
                pass
        same_term_tt_ids.append(tt_id)

    # Identify relevant faculty departments to avoid loading unrelated departments
    fac_depts: Set[str] = set()
    if request.department_id:
        fac_depts.add(request.department_id)
    for s in subject_models:
        if s.department_id:
            fac_depts.add(s.department_id)
    if request.department_id is None or any(d in BASIC_SCIENCE_DEPT_IDS for d in fac_depts):
        fac_depts.update({"dept_physics", "dept_chemistry", "dept_math", "dept_humanities", "dept_basic_science"})

    from app.routers.allotments import _is_cross_dept_eligible_subject
    has_cross_dept_subject = bool(
        request.department_id
        and any(_is_cross_dept_eligible_subject(s.model_dump()) for s in subject_models)
    )

    normalized_common_events = normalize_common_events_from_sources(raw_common_events, raw_inst_assignments)

    # Concurrent Phase 2 versioned Redis + Firestore reads
    p2_specs: List[Tuple[str, str, int, Callable[[], Any]]] = []
    phase2_tags: List[Tuple[str, Any]] = []

    for s_dept in svc_depts:
        p2_specs.append((
            cache_manager.key_sched(db_scope, "preferences", epochs["preferences"], f"gen:{s_dept}:{request.academic_year}:sem{request.semester}"),
            f"svc_pref:{s_dept}",
            settings.CACHE_TTL_PREFERENCES,
            lambda sd=s_dept: subject_preference_repository.get_preferences_for_generation(
                department_id=sd, academic_year=request.academic_year, semester=request.semester
            ),
        ))
        phase2_tags.append(("svc_pref", s_dept))

    unique_same_term_tt_ids = list(dict.fromkeys(same_term_tt_ids))
    for chunk_start in range(0, len(unique_same_term_tt_ids), 30):
        timetable_id_chunk = unique_same_term_tt_ids[chunk_start : chunk_start + 30]
        chunk_hash = hashlib.sha256(
            "\0".join(timetable_id_chunk).encode("utf-8")
        ).hexdigest()[:20]
        p2_specs.append((
            cache_manager.key_sched(
                db_scope, "timetables", epochs["timetables"], f"slots_batch:{chunk_hash}"
            ),
            f"tt_slots_batch:{chunk_hash}",
            _SCHED_TT_EPOCH_TTL,
            lambda ids=timetable_id_chunk: timetable_slot_repository.list_all_paginated(
                in_filter=("timetable_id", ids)
            ),
        ))
        phase2_tags.append((f"tt_slots_batch:{chunk_hash}", timetable_id_chunk))

    phase2_results = await _cached_batch_fetch(p2_specs)

    all_institution_slots: List[Dict[str, Any]] = []
    raw_fac_by_id: Dict[str, Dict[str, Any]] = {}
    for (tag, _), res in zip(phase2_tags, phase2_results):
        if tag == "svc_pref":
            for p in res or []:
                p_id = p.get("id") if isinstance(p, dict) else getattr(p, "id", None)
                if p_id and p_id in seen_pref_ids:
                    continue
                if p_id:
                    seen_pref_ids.add(p_id)
                try:
                    prefs.append(FacultySubjectPreference(**p) if isinstance(p, dict) else p)
                except Exception:
                    prefs.append(p)
        elif tag.startswith("tt_slots_batch:"):
            all_institution_slots.extend(res or [])

    slots_by_id = {
        slot["id"]: slot for slot in all_institution_slots if slot.get("id")
    }
    all_institution_slots = list(slots_by_id.values())

    faculty_depts = sorted(fac_depts)
    if faculty_depts:
        faculty_keys = [
            cache_manager.key_sched(
                db_scope, "faculty", epochs["faculty"], f"dept:{department_id}"
            )
            for department_id in faculty_depts
        ]
        cached_faculty = await cache_manager.get_many(faculty_keys, use_redis=use_redis)
        missing_dept_indices = [
            index for index, key in enumerate(faculty_keys) if key not in cached_faculty
        ]
        cache_hits += len(faculty_depts) - len(missing_dept_indices)
        cache_misses += len(missing_dept_indices)
        if missing_dept_indices:
            missing_departments = [faculty_depts[index] for index in missing_dept_indices]
            fetched_groups = await _parallel_fetch([
                lambda departments=missing_departments:
                    faculty_repository.list_by_departments(departments)
            ])
            fetched_faculty = fetched_groups[0]
            firestore_reads += 1
            faculty_cache_values: Dict[str, Tuple[Any, int]] = {}
            for index in missing_dept_indices:
                department_id = faculty_depts[index]
                department_faculty = [
                    faculty for faculty in fetched_faculty
                    if faculty.get("department_id") == department_id
                ]
                key = faculty_keys[index]
                cached_faculty[key] = department_faculty
                faculty_cache_values[key] = (
                    department_faculty,
                    settings.CACHE_TTL_FACULTY if department_faculty else min(settings.CACHE_TTL_FACULTY, _NEGATIVE_CACHE_TTL),
                )
            if faculty_cache_values:
                await cache_manager.set_many(faculty_cache_values, use_redis=use_redis)

        for key in faculty_keys:
            for faculty in cached_faculty.get(key) or []:
                if faculty.get("id"):
                    raw_fac_by_id[faculty["id"]] = faculty

    if has_cross_dept_subject:
        all_fac_key = cache_manager.key_sched(db_scope, "faculty", epochs["faculty"], "all:active")
        cached_all_fac = await cache_manager.get(all_fac_key) if use_redis else None
        if cached_all_fac is None:
            cached_all_fac = await faculty_repository.list_all_paginated(filters={"is_active": True})
            firestore_reads += 1
            if use_redis:
                await cache_manager.set(all_fac_key, cached_all_fac, ttl_seconds=settings.CACHE_TTL_FACULTY)
        for faculty in cached_all_fac or []:
            if faculty.get("id") and faculty["id"] not in raw_fac_by_id:
                raw_fac_by_id[faculty["id"]] = faculty

    # Ensure explicitly allotted / preferred / common-event faculty not in scoped depts are still fetched
    explicit_fac_ids: Set[str] = set()
    for a in allotments:
        if a.get("faculty_id"):
            explicit_fac_ids.add(a["faculty_id"])
        for cf in a.get("co_faculty_ids") or []:
            if cf:
                explicit_fac_ids.add(cf)
    for p in prefs:
        pf = getattr(p, "faculty_id", None) or (p.get("faculty_id") if isinstance(p, dict) else None)
        if pf:
            explicit_fac_ids.add(pf)
    for ev in normalized_common_events:
        if ev.get("faculty_id"):
            explicit_fac_ids.add(ev["faculty_id"])
        for cf in ev.get("co_faculty_ids") or []:
            if cf:
                explicit_fac_ids.add(cf)

    missing_fac_ids = sorted(fid for fid in explicit_fac_ids if fid and fid not in raw_fac_by_id)
    if missing_fac_ids:
        extra_fac_docs = await _cached_document_batch_fetch(
            "faculty",
            epochs["faculty"],
            missing_fac_ids,
            settings.CACHE_TTL_FACULTY,
            faculty_repository,
        )
        for fdoc in extra_fac_docs:
            if fdoc and fdoc.get("id"):
                raw_fac_by_id[fdoc["id"]] = fdoc

    t_retrieval_done = time.perf_counter()

    def _is_mmm_slot(s: Dict[str, Any]) -> bool:
        sid = str(s.get("subject_id") or "").strip().lower()
        scode = str(s.get("subject_code") or "").strip().upper()
        sname = str(s.get("subject_name") or "").strip().upper()
        return sid in ("inst_mmm", "mmm") or scode == "MMM" or "MENTOR MENTEE" in sname

    def _is_nss_slot(s: Dict[str, Any]) -> bool:
        sid = str(s.get("subject_id") or "").strip().lower()
        scode = str(s.get("subject_code") or "").strip().upper()
        sname = str(s.get("subject_name") or "").strip().upper()
        stype = str(s.get("session_type") or "").strip().upper()
        return (
            stype == "NSS"
            or sid in ("inst_nss", "nss")
            or scode == "NSS"
            or "NATIONAL SERVICE SCHEME" in sname
        )

    target_existing_slots = [
        s for s in all_institution_slots if s.get("timetable_id") == target_tt_id
    ]
    locked_slots: List[Dict[str, Any]] = []
    seen_lock_ids: Set[str] = set()
    has_existing_mmm = False
    has_existing_nss = False
    for s in target_existing_slots:
        s_is_mmm = _is_mmm_slot(s)
        s_is_nss = _is_nss_slot(s)
        if s_is_mmm:
            has_existing_mmm = True
        if s_is_nss:
            has_existing_nss = True
        if s.get("is_locked") is True or s.get("is_fixed") is True or s_is_mmm or s_is_nss:
            sid_key = str(s.get("id") or f"{s.get('day')}_{s.get('slot_number')}_{s.get('subject_id')}")
            if sid_key not in seen_lock_ids:
                seen_lock_ids.add(sid_key)
                locked_slots.append(s)

    if not has_existing_mmm:
        locked_slots.append({
            "id": f"slot_{target_tt_id}_sat_p4_mmm",
            "timetable_id": target_tt_id,
            "day": "SATURDAY",
            "slot_number": 4,
            "period": 4,
            "start_time": "12:05",
            "end_time": "13:00",
            "duration_slots": 1,
            "session_duration_slots": 1,
            "subject_id": "inst_mmm",
            "subject_code": "MMM",
            "subject_name": "MMM – Mentor Mentee Meeting",
            "faculty_id": "fac_unassigned",
            "co_faculty_ids": [],
            "faculty_name": "Class Mentor",
            "room_id": None,
            "lab_id": None,
            "is_lab": False,
            "is_tutorial": False,
            "session_type": "INSTITUTIONAL",
            "is_locked": False,
            "locked_by": "institutional_recurring_default",
            "lock_reason": "Institution-wide recurring MMM (Saturday Period 4)",
            "allocation_notes": "Institution-wide recurring MMM – Mentor Mentee Meeting",
        })

    if not has_existing_nss:
        locked_slots.append({
            "id": f"slot_{target_tt_id}_tue_p6_nss",
            "timetable_id": target_tt_id,
            "day": "TUESDAY",
            "slot_number": 6,
            "period": 6,
            "start_time": "15:00",
            "end_time": "16:45",
            "duration_slots": 2,
            "session_duration_slots": 2,
            "subject_id": "inst_nss",
            "subject_code": "NSS",
            "subject_name": "NSS – National Service Scheme",
            "faculty_id": "fac_unassigned",
            "co_faculty_ids": [],
            "faculty_name": "NSS Coordinator",
            "room_id": fixed_clr.get("classroom_id"),
            "room_name": fixed_clr.get("classroom_name"),
            "lab_id": None,
            "is_lab": False,
            "is_tutorial": False,
            "session_type": "NSS",
            "is_locked": False,
            "locked_by": "institutional_recurring_default",
            "lock_reason": "Institution-wide recurring NSS (Tuesday Periods 6–7)",
            "allocation_notes": "Institution-wide recurring NSS – National Service Scheme",
        })

    # Keep non-NSS common events (e.g. Placement) while ensuring NSS is always governed by Tuesday P6-P7
    normalized_common_events = [
        ev for ev in (normalized_common_events or [])
        if str(ev.get("event_type") or "").strip().upper() != "NSS"
    ]

    # 6. Build Institution-wide Busy Masks across all departments and Basic Science
    active_common_event_ids: Set[str] = {
        str(ev.get("common_event_id") or ev.get("id") or "").strip().lower()
        for ev in (normalized_common_events or [])
        if (ev.get("common_event_id") or ev.get("id"))
    }
    external_faculty_busy: Dict[Tuple[str, str, int], bool] = {}
    external_rooms_busy: Dict[Tuple[str, str, int], bool] = {}
    external_labs_busy: Dict[Tuple[str, str, int], bool] = {}
    external_four_credit_faculty: Dict[str, Set[str]] = {}

    def _norm_label(val: Any) -> str:
        return " ".join(str(val or "").split()).lower()

    fac_ids_by_norm_name: Dict[str, Set[str]] = {}
    for fid, fdoc in raw_fac_by_id.items():
        norm_fname = _norm_label(fdoc.get("name"))
        if norm_fname and fid:
            fac_ids_by_norm_name.setdefault(norm_fname, set()).add(fid)

    needs_inst_faculty_lookup = any(
        s.get("timetable_id") != target_tt_id
        and not (
            str(s.get("common_event_id") or "").strip().lower() in active_common_event_ids
            and str(s.get("common_event_id") or "").strip()
        )
        and (
            not isinstance(s.get("faculty_id"), str)
            or s.get("faculty_id").strip() in ("", "fac_unassigned", "Unassigned")
        )
        and _norm_label(s.get("faculty_name")) not in ("", "unassigned", "faculty member", "assigned faculty", "institutional staff", "dr. sudarshan rao k (dean)")
        and not (
            _norm_label(s.get("faculty_name")) in ("class mentor", "nss coordinator")
            and (
                str(s.get("subject_id") or "").strip().lower() in ("inst_mmm", "mmm", "inst_nss", "nss")
                or str(s.get("subject_code") or "").strip().upper() in ("MMM", "NSS")
                or str(s.get("session_type") or "").strip().upper() in ("INSTITUTIONAL", "NSS")
            )
        )
        for s in all_institution_slots
    )
    if needs_inst_faculty_lookup:
        inst_fac_key = cache_manager.key_sched(db_scope, "faculty", epochs["faculty"], "all:inst")
        inst_faculty_docs = await cache_manager.get(inst_fac_key) if use_redis else None
        if inst_faculty_docs is None:
            inst_faculty_docs = await faculty_repository.list_all_paginated()
            firestore_reads += 1
            if use_redis:
                await cache_manager.set(inst_fac_key, inst_faculty_docs, ttl_seconds=settings.CACHE_TTL_FACULTY)
        else:
            cache_hits += 1
        for fdoc in inst_faculty_docs:
            fid = fdoc.get("id")
            norm_fname = _norm_label(fdoc.get("name"))
            if norm_fname and fid:
                fac_ids_by_norm_name.setdefault(norm_fname, set()).add(fid)

    room_ids_by_norm_name: Dict[str, Set[str]] = {}
    for r in rooms_list:
        for r_label in (getattr(r, "name", None), getattr(r, "room_number", None)):
            norm_r = _norm_label(r_label)
            if norm_r and r.id:
                room_ids_by_norm_name.setdefault(norm_r, set()).add(r.id)

    lab_ids_by_norm_name: Dict[str, Set[str]] = {}
    for lb in labs_list:
        for l_label in (getattr(lb, "name", None), getattr(lb, "lab_code", None)):
            norm_l = _norm_label(l_label)
            if norm_l and lb.id:
                lab_ids_by_norm_name.setdefault(norm_l, set()).add(lb.id)

    labs_by_id_map = {lb.id: lb for lb in labs_list if lb.id}
    rooms_by_id_map = {r.id: r for r in rooms_list if r.id}

    unresolved_legacy_resources: List[Dict[str, Any]] = []
    _ignored_fac_names = {"", "unassigned", "faculty member", "assigned faculty", "institutional staff"}
    _non_teaching_dean_names = {"dr. sudarshan rao k (dean)"}
    _inst_fac_role_labels = {"class mentor", "nss coordinator"}
    _ignored_room_names = {"", "lh-201", "lecture hall ab04", "room_default", "provisional"}
    _inst_room_placeholder_names = {"chemistry classroom", "physics classroom", "first year classroom"}

    for s in all_institution_slots:
        s_tt_id = s.get("timetable_id")
        if s_tt_id == target_tt_id:
            continue
        s_common_id = str(s.get("common_event_id") or "").strip().lower()
        if s_common_id and s_common_id in active_common_event_ids:
            # Shared multi-section common institutional event (e.g. NSS) must not self-block
            # other participating sections during sequential generation.
            continue
        parent_tt = inst_tt_map.get(s_tt_id)
        if parent_tt and parent_tt.get("semester") is not None:
            try:
                if determine_semester_type(parent_tt["semester"]) != target_sem_type:
                    continue
            except ValueError:
                pass
        elif not parent_tt and same_term_tt_ids:
            # Skip orphan slots not belonging to current academic year's same-term timetables
            continue

        s_day_val = s.get("day")
        s_day = str(s_day_val.value if hasattr(s_day_val, "value") else s_day_val or "").strip().upper()
        s_p = int(s.get("period") or s.get("slot_number") or 1)
        s_dur = max(1, int(s.get("duration") or s.get("duration_slots") or 1))
        raw_s_fac = s.get("faculty_id")
        s_fac = raw_s_fac.strip() if isinstance(raw_s_fac, str) and raw_s_fac.strip() not in ("", "fac_unassigned", "Unassigned") else None
        s_co_facs = [
            str(cf).strip() for cf in (s.get("co_faculty_ids") or [])
            if cf and str(cf).strip() not in ("", "fac_unassigned", "Unassigned")
        ]
        s_sub_id_l = str(s.get("subject_id") or "").strip().lower()
        s_scode_u = str(s.get("subject_code") or "").strip().upper()
        s_stype_u = str(s.get("session_type") or "").strip().upper()
        is_inst_mmm_or_nss_slot = (
            s_sub_id_l in ("inst_mmm", "mmm", "inst_nss", "nss")
            or s_scode_u in ("MMM", "NSS")
            or s_stype_u in ("INSTITUTIONAL", "NSS")
        )
        if not s_fac and s.get("faculty_name"):
            norm_fname = _norm_label(s.get("faculty_name"))
            if norm_fname in _non_teaching_dean_names:
                # Confirmed non-teaching Dean display name: leave s_fac=None without resolving to Mechanical faculty or failing HTTP 422.
                s_fac = None
            elif is_inst_mmm_or_nss_slot and norm_fname in _inst_fac_role_labels:
                # Institutional MMM/NSS reservation label (e.g. 'Class Mentor', 'NSS Coordinator'):
                # not an ordinary teaching faculty assignment.
                s_fac = None
            elif norm_fname not in _ignored_fac_names:
                fac_matches = fac_ids_by_norm_name.get(norm_fname, set())
                if len(fac_matches) == 1:
                    s_fac = next(iter(fac_matches))
                else:
                    unresolved_legacy_resources.append({
                        "timetable_id": s_tt_id,
                        "slot_id": s.get("id"),
                        "day": s_day,
                        "period": s_p,
                        "resource_type": "FACULTY",
                        "raw_value": s.get("faculty_name"),
                        "reason": "ambiguous_name" if len(fac_matches) > 1 else "unresolved_name",
                    })

        raw_s_room = str(s.get("room_id") or "").strip()
        s_room = raw_s_room if raw_s_room and raw_s_room != "room_default" else None
        raw_s_lab = str(s.get("lab_id") or "").strip()
        s_lab = raw_s_lab or None
        if not s_room and not s_lab and s.get("room_name"):
            norm_rname = _norm_label(s.get("room_name"))
            if is_inst_mmm_or_nss_slot and norm_rname in _inst_room_placeholder_names:
                parent_fixed_clr = str((parent_tt or {}).get("fixed_classroom_id") or "").strip()
                if parent_fixed_clr and parent_fixed_clr != "room_default":
                    s_room = parent_fixed_clr
                else:
                    s_room = None
            elif norm_rname not in _ignored_room_names:
                lab_matches = lab_ids_by_norm_name.get(norm_rname, set())
                room_matches = room_ids_by_norm_name.get(norm_rname, set())
                if bool(s.get("is_lab") or s.get("is_practical")):
                    if len(lab_matches) == 1:
                        s_lab = next(iter(lab_matches))
                    elif len(lab_matches) > 1:
                        unresolved_legacy_resources.append({
                            "timetable_id": s_tt_id,
                            "slot_id": s.get("id"),
                            "day": s_day,
                            "period": s_p,
                            "resource_type": "LAB",
                            "raw_value": s.get("room_name"),
                            "reason": "ambiguous_name",
                        })
                    elif len(room_matches) == 1:
                        s_room = next(iter(room_matches))
                    else:
                        unresolved_legacy_resources.append({
                            "timetable_id": s_tt_id,
                            "slot_id": s.get("id"),
                            "day": s_day,
                            "period": s_p,
                            "resource_type": "LAB",
                            "raw_value": s.get("room_name"),
                            "reason": "ambiguous_name" if len(room_matches) > 1 else "unresolved_name",
                        })
                else:
                    if len(room_matches) == 1 and not lab_matches:
                        s_room = next(iter(room_matches))
                    elif len(lab_matches) == 1 and not room_matches:
                        s_lab = next(iter(lab_matches))
                    else:
                        unresolved_legacy_resources.append({
                            "timetable_id": s_tt_id,
                            "slot_id": s.get("id"),
                            "day": s_day,
                            "period": s_p,
                            "resource_type": "ROOM_OR_LAB",
                            "raw_value": s.get("room_name"),
                            "reason": "ambiguous_name" if (len(room_matches) + len(lab_matches)) > 1 else "unresolved_name",
                        })
        s_sub_id = s.get("subject_id")

        if s_sub_id and not s.get("is_lab"):
            ext_sub_doc = subject_cache.get(s_sub_id)
            if ext_sub_doc and int(ext_sub_doc.get("credits") or 0) >= 4 and not ext_sub_doc.get("is_lab"):
                for f_ref in ([s_fac] if s_fac else []) + [cf for cf in s_co_facs if cf]:
                    external_four_credit_faculty.setdefault(f_ref, set()).add(s_sub_id)

        if s_day and s_p:
            for step in range(s_dur):
                occupied_p = int(s_p) + step
                session_type_upper = str(s.get("session_type") or "").strip().upper()
                is_non_theory_ext = bool(
                    s.get("is_tutorial")
                    or s.get("is_common_event")
                    or session_type_upper in ("TUTORIAL", "NSS", "PLACEMENT", "INSTITUTIONAL")
                )
                busy_tag: Any = (
                    "LAB"
                    if bool(s.get("is_lab") or s.get("lab_id"))
                    else ("NON_THEORY" if is_non_theory_ext else True)
                )
                if s_fac:
                    external_faculty_busy[(s_fac, s_day, occupied_p)] = busy_tag
                for cf in s_co_facs:
                    if cf:
                        external_faculty_busy[(cf, s_day, occupied_p)] = busy_tag
                if s_room:
                    external_rooms_busy[(s_room, s_day, occupied_p)] = True
                    phys_room = get_physical_facility_key(
                        s_room, labs_by_id=labs_by_id_map, rooms_by_id=rooms_by_id_map
                    )
                    if phys_room != s_room:
                        external_rooms_busy[(phys_room, s_day, occupied_p)] = True
                        external_labs_busy[(phys_room, s_day, occupied_p)] = True
                if s_lab:
                    external_labs_busy[(s_lab, s_day, occupied_p)] = True
                    phys_lab = get_physical_facility_key(
                        s_lab, labs_by_id=labs_by_id_map, rooms_by_id=rooms_by_id_map
                    )
                    if phys_lab != s_lab:
                        external_labs_busy[(phys_lab, s_day, occupied_p)] = True

    if unresolved_legacy_resources:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": (
                    f"Cannot guarantee clash-free generation: {len(unresolved_legacy_resources)} external slot(s) "
                    "have unresolved or ambiguous legacy faculty, classroom, or laboratory identities."
                ),
                "unresolved_legacy_resources": unresolved_legacy_resources,
            },
        )

    # 7. Conflict-aware fixed classroom selection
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

    if not fixed_clr.get("is_provisional", True) and fixed_clr.get("classroom_id"):
        confirmed = next((r for r in rooms_list if r.id == fixed_clr["classroom_id"]), None)
        if confirmed and confirmed.is_active and confirmed.is_available:
            conf_clash = sum(1 for (rid, _, _) in external_rooms_busy.keys() if rid == confirmed.id)
            if conf_clash == 0:
                selected_db_room = confirmed

    if not selected_db_room and eligible_db_rooms:
        scored = []
        for r in eligible_db_rooms:
            occupancy = sum(1 for (rid, _, _) in external_rooms_busy.keys() if rid == r.id)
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
    elif not eligible_db_rooms and fixed_clr.get("is_provisional", True):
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

    fac_profiles_map = {fid: FacultyProfile(**f) for fid, f in raw_fac_by_id.items()}
    if request.department_id is None and not fac_profiles_map:
        prov_fac_id = "fac_firstyear_provisional"
        fac_profiles_map[prov_fac_id] = FacultyProfile(
            id=prov_fac_id,
            name="Provisional Basic Science Faculty",
            email="basic.science@sode-edu.in",
            department_id="dept_basic_science",
            max_weekly_hours=16,
        )

    frozen_prefs_dicts, pref_snapshot_meta = build_generation_preference_snapshot(
        prefs,
        academic_year=request.academic_year,
        semester=request.semester,
        department_id=request.department_id or "",
        faculty_ids_in_scope=list(fac_profiles_map.keys()),
    )

    # 8. Run Centralized Google OR-Tools CP-SAT Solver off the asyncio event loop
    gen_lock_token: Optional[str] = None
    lock_ttl = max(
        int(settings.GENERATION_LOCK_TTL_SECONDS or 180),
        int(float(request.max_solve_time_seconds or 15.0) + 120),
    )
    if not request.dry_run:
        try:
            gen_lock_token = await cache_manager.acquire_generation_lock(
                target_tt_id, ttl_seconds=lock_ttl
            )
        except DistributedLockUnavailableError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Timetable generation is temporarily unavailable because the distributed "
                    "lock service (Redis) is not configured or reachable in serverless mode."
                ),
            ) from exc
        if not gen_lock_token:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Timetable generation is already in progress for '{target_tt_id}'. "
                    "Please wait for the active generation to finish before retrying."
                ),
            )

    try:
        t_solve_start = time.perf_counter()
        response = await asyncio.to_thread(
            timetable_solver.solve,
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
            faculty_preferences=frozen_prefs_dicts,
            fixed_classroom=fixed_room,
            soft_constraints=active_constraints,
            institutional_duties=duties,
            common_events=normalized_common_events,
            external_four_credit_faculty=external_four_credit_faculty,
        )
        t_solve_end = time.perf_counter()
    
        if response.diagnostics is None:
            response.diagnostics = {}
        response.diagnostics["dry_run"] = request.dry_run
        response.diagnostics["preference_snapshot"] = pref_snapshot_meta
        if unmapped_section_warning:
            response.diagnostics["unmapped_section_warning"] = unmapped_section_warning
        perf_stats: Dict[str, Any] = {
            "retrieval_ms": round((t_retrieval_done - t_req_start) * 1000.0, 2),
            "preprocessing_ms": round((t_solve_start - t_retrieval_done) * 1000.0, 2),
            "solver_total_ms": round((t_solve_end - t_solve_start) * 1000.0, 2),
            "persistence_ms": 0.0,
            "workload_recalc_ms": 0.0,
            "total_generation_ms": round((t_solve_end - t_req_start) * 1000.0, 2) if request.dry_run else None,
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            "cache_hit_ratio_percent": round((cache_hits / max(1, cache_hits + cache_misses)) * 100.0, 2),
            "firestore_reads": firestore_reads,
            "redis_active": bool(use_redis and cache_manager.is_redis_active),
        }
        response.diagnostics["performance"] = perf_stats
    
        # Strictly honor dry_run=True: ZERO Firestore writes, ZERO cache invalidations, ZERO broadcasts
        if request.dry_run:
            return response
    
        # 9. Batched Persistence as DRAFT if solve succeeded
        if (
            response.status in ("OPTIMAL", "FEASIBLE")
            and response.diagnostics.get("is_valid", False)
            and response.scheduled_session_count > 0
        ):
            tt_id = response.timetable_id
            existing_tt = inst_tt_map.get(tt_id) or await timetable_repository.get_by_id(tt_id)
            if not response.is_complete and existing_tt:
                response.diagnostics["persistence_skipped"] = (
                    "Existing timetable placements were preserved; incremental partial retry "
                    "is not enabled."
                )
                response.generation_diagnostics["persistence_skipped"] = True
                response.validation_messages.append(
                    "Partial result was returned without persistence because an existing timetable "
                    "was preserved."
                )
                return response
    
            tt_data = {
                "id": tt_id,
                "academic_year": request.academic_year,
                "semester_type": target_sem_type.value,
                "department_id": request.department_id,
                "semester": request.semester,
                "section": clean_sec,
                "status": TimetableStatus.DRAFT.value,
                "generation_status": "GENERATED" if response.is_complete else "PARTIAL",
                "fixed_classroom_id": fixed_clr["classroom_id"],
                "solver_diagnostics": response.diagnostics,
                "generation_diagnostics": response.generation_diagnostics,
                "is_complete": response.is_complete,
                "required_session_count": response.required_session_count,
                "scheduled_session_count": response.scheduled_session_count,
                "unscheduled_session_count": response.unscheduled_session_count,
                "required_hours": response.required_hours,
                "scheduled_hours": response.scheduled_hours,
                "unscheduled_sessions": response.unscheduled_sessions,
                "unscheduled_reasons": response.unscheduled_reasons,
                "solver_status": response.solver_status,
                "preference_snapshot": pref_snapshot_meta,
            }
            slot_payloads = []
            for slot in response.slots:
                slot_payload = dict(slot)
                slot_payload.setdefault("is_locked", False)
                slot_payloads.append(slot_payload)
            tt_data["schedule_state_fingerprint"] = schedule_state_fingerprint(slot_payloads)
            t_persist_start = time.perf_counter()
            try:
                await timetable_repository.save_generated_schedule(
                    tt_data,
                    slot_payloads,
                    is_complete=response.is_complete,
                )
            except (asyncio.TimeoutError, TimeoutError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail=(
                        f"Timed out waiting for Firestore to save timetable '{tt_id}'. "
                        "The final persistence outcome is unknown and the save may still complete on the server; "
                        "please refresh and check the existing timetable before retrying generation."
                    ),
                ) from exc
            except (ConcurrencyConflictError, DuplicateEntityError, RelationshipValidationError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Generated timetable was not persisted because the schedule changed concurrently or is protected: {exc}",
                ) from exc
            persistence_ms = round((time.perf_counter() - t_persist_start) * 1000.0, 2)
            perf_stats["persistence_ms"] = persistence_ms
            logger.info("Timetable persistence finished: timetable_id=%s persistence_ms=%.2f", tt_id, persistence_ms)
    
            assigned_faculty_set = set()
            for s in response.slots:
                if s.get("faculty_id"):
                    assigned_faculty_set.add(s["faculty_id"])
                for cf in s.get("co_faculty_ids") or []:
                    if cf:
                        assigned_faculty_set.add(cf)
    
            valid_wl_facs = sorted(fid for fid in assigned_faculty_set if not fid.startswith("fac_firstyear_provisional"))
            t_wl_start = time.perf_counter()
            if valid_wl_facs:
                sem_tt_ids = {
                    t["id"] for t in all_institution_tts
                    if t.get("id") and t.get("id") != tt_id and t.get("semester") == request.semester
                }
                sem_slots = [s for s in all_institution_slots if s.get("timetable_id") in sem_tt_ids]
                sem_slots.extend(response.slots)
                try:
                    await workload_service.recalculate_and_persist_batch_from_context(
                        faculty_ids=valid_wl_facs,
                        academic_year=request.academic_year,
                        semester=request.semester,
                        faculty_profiles=raw_fac_by_id,
                        semester_slots=sem_slots,
                        semester_allotments=all_allots,
                        active_duties=duties,
                        default_department_id=request.department_id,
                    )
                except (asyncio.TimeoutError, TimeoutError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                        detail=(
                            f"Timetable '{tt_id}' was saved, but workload recalculation timed out waiting for Firestore. "
                            "The final workload update outcome is unknown; please refresh and check before retrying."
                        ),
                    ) from exc
            workload_recalc_ms = round((time.perf_counter() - t_wl_start) * 1000.0, 2)
            perf_stats["workload_recalc_ms"] = workload_recalc_ms
            perf_stats["total_generation_ms"] = round((time.perf_counter() - t_req_start) * 1000.0, 2)
            logger.info(
                "Generation completed: timetable_id=%s workload_recalc_ms=%.2f total_generation_ms=%.2f",
                tt_id, workload_recalc_ms, perf_stats["total_generation_ms"],
            )
    
            await cache_manager.invalidate_timetable(tt_id, request.department_id)
            realtime_broadcaster.broadcast(
                "TIMETABLE_SAVED",
                tt_id,
                {"timetable_id": tt_id, "department_id": request.department_id},
            )
    
        return response
    finally:
        if gen_lock_token:
            try:
                await asyncio.shield(
                    cache_manager.release_generation_lock(target_tt_id, gen_lock_token)
                )
            except BaseException as exc:
                logger.warning("Failed to release generation lock for '%s': %s", target_tt_id, str(exc))


@router.post("/{timetable_id}/validate", response_model=TimetableValidationResponse)
async def validate_timetable(
    timetable_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Runs complete constraint and clash validation on an existing timetable schedule."""
    tt = await timetable_repository.get_or_raise(timetable_id)
    check_department_access(
        auth_ctx,
        tt.get("department_id"),
        allow_basic_science_first_year=_is_first_year_tt(tt),
    )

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
        required_non_empty_days=["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"],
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
    if auth_ctx.is_coordinator:
        scope_role = f"{auth_ctx.role.value}:{auth_ctx.department_id or 'all'}"
    else:
        scope_role = "public"
    cache_key = cache_manager.key_faculty_timetables(faculty_id, scope_role=scope_role)
    ttl = settings.CACHE_TTL_TIMETABLE_DRAFT if auth_ctx.is_coordinator else settings.CACHE_TTL_TIMETABLE_FINAL

    async def _fetch():
        slots = await timetable_slot_repository.list_all(filters={"faculty_id": faculty_id})
        if not auth_ctx.is_coordinator:
            published_tts = await timetable_repository.list_all(
                filters={"status": TimetableStatus.PUBLISHED.value}, limit=500
            )
            published_ids = {t["id"] for t in published_tts if t.get("id")}
            return [s for s in slots if s.get("timetable_id") in published_ids]
        if not auth_ctx.is_admin and slots:
            tt_ids = sorted({s.get("timetable_id") for s in slots if s.get("timetable_id")})
            parent_map = {}
            for tid in tt_ids:
                parent_map[tid] = await timetable_repository.get_by_id(tid)
            return [
                s for s in slots
                if _is_tt_authorized_for_draft_read(auth_ctx, parent_map.get(s.get("timetable_id")))
            ]
        return slots

    return await cache_manager.get_or_set(cache_key, _fetch, ttl_seconds=ttl)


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

    scope_role = auth_ctx.role.value if auth_ctx.is_coordinator else "public"
    cache_key = cache_manager.key_department_timetables(
        department_id=department_id,
        academic_year=academic_year,
        scope_role=scope_role,
    )
    ttl = settings.CACHE_TTL_TIMETABLE_DRAFT if auth_ctx.is_coordinator else settings.CACHE_TTL_TIMETABLE_FINAL
    return await cache_manager.get_or_set(
        cache_key,
        lambda: timetable_repository.list_all(filters=filters),
        ttl_seconds=ttl,
    )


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
    """Lists timetable schedules with role-based draft filtering and scoped caching."""
    filters = {}
    if not auth_ctx.is_coordinator:
        filters["status"] = TimetableStatus.PUBLISHED.value
    elif status_filter:
        filters["status"] = status_filter.value

    bs_unscoped = False
    if auth_ctx.is_coordinator and not auth_ctx.is_admin:
        if auth_ctx.is_basic_science_coordinator and department_id is None:
            bs_unscoped = True
        else:
            target_dept = department_id if department_id is not None else auth_ctx.department_id
            check_department_access(auth_ctx, target_dept)
            filters["department_id"] = department_id if (auth_ctx.is_basic_science_coordinator and department_id) else auth_ctx.department_id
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

    if offset == 0 and semester_type is None and not bs_unscoped:
        scope_role = auth_ctx.role.value if auth_ctx.is_coordinator else "public"
        cache_key = cache_manager.key_timetables_list(
            scope_role=scope_role,
            department_id=filters.get("department_id"),
            academic_year=academic_year,
            semester=semester,
            section=section,
            status_filter=filters.get("status"),
        )
        ttl = settings.CACHE_TTL_TIMETABLE_DRAFT if auth_ctx.is_coordinator else settings.CACHE_TTL_TIMETABLE_FINAL
        return await cache_manager.get_or_set(
            cache_key,
            lambda: timetable_repository.list_all(filters=filters, limit=limit, offset=offset),
            ttl_seconds=ttl,
        )

    rows = await timetable_repository.list_all(filters=filters, limit=limit, offset=offset)
    if bs_unscoped:
        rows = [t for t in rows if _is_tt_authorized_for_draft_read(auth_ctx, t)]
    return rows


@router.get("/{timetable_id}", response_model=Timetable)
async def get_timetable(
    timetable_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Fetches a timetable by ID with RBAC enforcement and Cache-Aside."""
    scope_role = auth_ctx.role.value if auth_ctx.is_coordinator else "public"
    cache_key = cache_manager.key_timetable_item(timetable_id, scope_role=scope_role)
    ttl = settings.CACHE_TTL_TIMETABLE_DRAFT if auth_ctx.is_coordinator else settings.CACHE_TTL_TIMETABLE_FINAL

    tt = await cache_manager.get(cache_key)
    if tt is None:
        tt = await timetable_repository.get_or_raise(timetable_id)
        if not auth_ctx.is_coordinator and tt.get("status") != TimetableStatus.PUBLISHED.value:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Timetable '{timetable_id}' was not found or is currently in draft.",
            )
        if auth_ctx.is_coordinator and tt.get("status") != TimetableStatus.PUBLISHED.value:
            check_department_access(
                auth_ctx,
                tt.get("department_id"),
                allow_basic_science_first_year=_is_first_year_tt(tt),
            )
        await cache_manager.set(cache_key, tt, ttl_seconds=ttl)
        return tt

    if not auth_ctx.is_coordinator and tt.get("status") != TimetableStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Timetable '{timetable_id}' was not found or is currently in draft.",
        )
    if auth_ctx.is_coordinator and tt.get("status") != TimetableStatus.PUBLISHED.value:
        check_department_access(
            auth_ctx,
            tt.get("department_id"),
            allow_basic_science_first_year=_is_first_year_tt(tt),
        )
    return tt


async def _assert_timetable_ready_for_lifecycle(timetable: Dict[str, Any]) -> None:
    """Require persisted completeness evidence and fresh hard-constraint validation."""
    timetable_id = str(timetable["id"])
    if timetable.get("is_complete") is not True:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Timetable cannot be finalized or published because verified completeness "
                "metadata is missing or marks it incomplete."
            ),
        )

    required_sessions = timetable.get("required_session_count")
    scheduled_sessions = timetable.get("scheduled_session_count")
    unscheduled_sessions = timetable.get("unscheduled_session_count")
    required_hours = timetable.get("required_hours")
    scheduled_hours = timetable.get("scheduled_hours")
    if (
        not all(isinstance(value, int) for value in (
            required_sessions, scheduled_sessions, unscheduled_sessions,
            required_hours, scheduled_hours,
        ))
        or required_sessions != scheduled_sessions
        or unscheduled_sessions != 0
        or required_hours != scheduled_hours
        or timetable.get("unscheduled_sessions")
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Timetable completeness metadata does not prove full session and hour coverage.",
        )

    raw_timetables = await timetable_repository.list_all_paginated()
    timetable_by_id = {str(item["id"]): item for item in raw_timetables if item.get("id")}
    current_scope = timetable_by_id.get(timetable_id, timetable)
    all_slots = await timetable_slot_repository.list_all_paginated(
        filters={"timetable_id": timetable_id}
    )
    saved_fingerprint = timetable.get("schedule_state_fingerprint")
    if (
        not saved_fingerprint
        or saved_fingerprint != schedule_state_fingerprint(all_slots)
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Persisted placements differ from the schedule that was checked for completeness. "
                "Regenerate and revalidate this timetable before finalization."
            ),
        )
    all_slot_data = await timetable_slot_repository.list_all_paginated()
    schedulable_slots = [
        slot for slot in all_slots
        if not slot.get("is_locked") and slot.get("scheduling_unit_id")
    ]
    unit_slot_map: Dict[str, List[Dict[str, Any]]] = {}
    for slot in schedulable_slots:
        unit_slot_map.setdefault(str(slot["scheduling_unit_id"]), []).append(slot)

    if (
        len(unit_slot_map) != scheduled_sessions
        or len(schedulable_slots) != scheduled_hours
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Persisted slots no longer match the verified session and hour coverage.",
        )

    for unit_id, unit_slots in unit_slot_map.items():
        duration = int(unit_slots[0].get("session_duration_slots") or 1)
        periods = sorted(
            int(slot.get("slot_number") or slot.get("period") or 0)
            for slot in unit_slots
        )
        if (
            len(unit_slots) != duration
            or len({str(slot.get("day", "")).upper() for slot in unit_slots}) != 1
            or periods != list(range(periods[0], periods[0] + duration))
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Scheduled unit '{unit_id}' is incomplete or non-contiguous.",
            )
        for slot in unit_slots:
            required_team = int(slot.get("required_faculty_count") or 0)
            team = {
                faculty_id
                for faculty_id in [slot.get("faculty_id"), *(slot.get("co_faculty_ids") or [])]
                if faculty_id
            }
            if required_team and len(team) != required_team:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Scheduled unit '{unit_id}' lacks its required faculty team.",
                )

    labs_by_scope: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for slot in schedulable_slots:
        if not slot.get("is_lab"):
            continue
        scope_key = (str(slot.get("timetable_id")), str(slot.get("subject_id")))
        row = labs_by_scope.setdefault(
            scope_key,
            {"count": int(slot.get("required_batch_count") or 1), "batches": set()},
        )
        if slot.get("batch"):
            row["batches"].add(str(slot["batch"]))
    for (_, subject_id), row in labs_by_scope.items():
        if row["count"] > 1 and row["batches"] != {
            f"B{batch_index}" for batch_index in range(1, row["count"] + 1)
        }:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Laboratory subject '{subject_id}' lacks a required batch rotation.",
            )

    subject_data = await subject_repository.list_all_paginated()
    faculty_data = await faculty_repository.list_all_paginated()
    room_data = await room_repository.list_all_paginated()
    lab_data = await lab_repository.list_all_paginated()
    duty_data = await institutional_duty_repository.list_all_paginated(filters={"is_active": True})
    allotment_data = await allotment_repository.list_all_paginated(
        filters={
            "academic_year": current_scope.get("academic_year"),
            "semester": current_scope.get("semester"),
        }
    )
    finalized_preferences = await subject_preference_repository.get_preferences_for_generation(
        department_id=current_scope.get("department_id"),
        academic_year=current_scope.get("academic_year"),
        semester=current_scope.get("semester"),
    )
    faculty_subject_rank: Dict[Tuple[str, str], int] = {}
    for preference in finalized_preferences:
        faculty_id = preference.get("faculty_id")
        for item in get_effective_ranked_preferences(preference):
            subject_id = item.get("subject_id")
            rank = item.get("preference_rank")
            if faculty_id and subject_id and isinstance(rank, int):
                key = (str(faculty_id), str(subject_id))
                faculty_subject_rank[key] = min(rank, faculty_subject_rank.get(key, rank))
    subjects_map = {item["id"]: Subject(**item) for item in subject_data if item.get("id")}
    faculty_map = {item["id"]: FacultyProfile(**item) for item in faculty_data if item.get("id")}
    rooms_map = {item["id"]: Room(**item) for item in room_data if item.get("id")}
    labs_map = {item["id"]: Lab(**item) for item in lab_data if item.get("id")}
    normalized_events = normalize_common_events_from_sources(
        await common_institutional_event_repository.list_all_paginated(),
        await institutional_assignment_repository.list_all_paginated(),
    )
    events_by_id = {str(event["id"]): event for event in normalized_events}

    for slot in schedulable_slots:
        subject = subjects_map.get(str(slot.get("subject_id") or ""))
        if subject is None:
            event = events_by_id.get(str(slot.get("common_event_id") or ""))
            if not event:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Scheduled slot '{slot.get('id')}' references a missing subject or event.",
                )
            assigned_team = {
                faculty_id
                for faculty_id in [slot.get("faculty_id"), *(slot.get("co_faculty_ids") or [])]
                if faculty_id
            }
            required_event_team = {
                faculty_id
                for faculty_id in [event.get("faculty_id"), *(event.get("co_faculty_ids") or [])]
                if faculty_id
            }
            if required_event_team and assigned_team != required_event_team:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Common event '{event['id']}' does not retain its required faculty team.",
                )
            if any(
                faculty_id not in faculty_map
                or not faculty_map[faculty_id].is_active
                or faculty_map[faculty_id].is_placeholder
                for faculty_id in assigned_team
            ):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Common event '{event['id']}' has a missing or inactive faculty assignment.",
                )
            continue
        role = classify_subject_priority_role(subject)
        allotted_faculty = sorted({
            str(faculty_id)
            for allotment in allotment_data
            if allotment.get("subject_id") == subject.id
            and allotment.get("section") == current_scope.get("section")
            for faculty_id in [
                allotment.get("faculty_id"),
                *(allotment.get("co_faculty_ids") or []),
            ]
            if faculty_id
        })
        eligible, _ = timetable_solver._build_candidate_pool_and_eligibility(
            subject=subject,
            allotted_fac_ids=allotted_faculty,
            effective_faculty_profiles=faculty_map,
            faculty_subject_rank=faculty_subject_rank,
            faculty_available_capacity={
                faculty_id: profile.max_weekly_hours
                for faculty_id, profile in faculty_map.items()
            },
            request_department_id=current_scope.get("department_id"),
            subject_role=role,
        )
        assigned_team = {
            faculty_id
            for faculty_id in [slot.get("faculty_id"), *(slot.get("co_faculty_ids") or [])]
            if faculty_id
        }
        if not assigned_team.issubset(set(eligible)):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Scheduled slot '{slot.get('id')}' has an ineligible or inactive faculty assignment.",
            )

    current_event_ids = {
        str(slot["common_event_id"])
        for slot in all_slots
        if slot.get("common_event_id")
    }
    for event_id in current_event_ids:
        event_slots = [
            slot for slot in all_slot_data
            if str(slot.get("common_event_id") or "") == event_id
        ]
        signatures_by_timetable: Dict[str, set] = {}
        for slot in event_slots:
            tt_id = str(slot.get("timetable_id") or "")
            signatures_by_timetable.setdefault(tt_id, set()).add((
                str(slot.get("day", "")).upper(),
                int(slot.get("session_start_period") or slot.get("slot_number") or slot.get("period") or 0),
                int(slot.get("session_duration_slots") or 1),
            ))
        signatures = {
            signature
            for timetable_signatures in signatures_by_timetable.values()
            for signature in timetable_signatures
        }
        if len(signatures) != 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Common event '{event_id}' is not synchronized across sections.",
            )

        event = events_by_id.get(event_id)
        if event:
            expected_semesters = {int(value) for value in event.get("semesters") or []}
            expected_departments = {str(value) for value in event.get("department_ids") or []}
            expected_sections = {str(value).upper() for value in event.get("sections") or []}
            event_semester_type = str(event.get("semester_type") or "").upper()
            participant_timetables = []
            for header in raw_timetables:
                if header.get("academic_year") != event.get("academic_year"):
                    continue
                if expected_semesters and int(header.get("semester") or 0) not in expected_semesters:
                    continue
                if not expected_semesters and event_semester_type:
                    if determine_semester_type(header.get("semester")).value != event_semester_type:
                        continue
                if expected_departments and str(header.get("department_id")) not in expected_departments:
                    continue
                if expected_sections and str(header.get("section", "")).upper() not in expected_sections:
                    continue
                participant_timetables.append(str(header["id"]))
            for participant_id in participant_timetables:
                if not any(
                    str(slot.get("timetable_id")) == participant_id
                    and str(slot.get("common_event_id")) == event_id
                    for slot in all_slot_data
                ):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=f"Common event '{event_id}' is missing from a participating section.",
                    )

    current_models = [TimetableSlot(**slot) for slot in all_slots]
    same_term_external = []
    for slot in all_slot_data:
        parent = timetable_by_id.get(str(slot.get("timetable_id") or ""))
        if not parent or parent.get("id") == timetable_id:
            continue
        if parent.get("academic_year") != current_scope.get("academic_year"):
            continue
        if determine_semester_type(parent.get("semester")) != determine_semester_type(
            current_scope.get("semester")
        ):
            continue
        same_term_external.append(TimetableSlot(**slot))

    validation = schedule_validator.validate_slots(
        slots=current_models,
        subjects_map=subjects_map,
        faculty_map=faculty_map,
        rooms_map=rooms_map,
        labs_map=labs_map,
        external_department_slots=same_term_external,
        institutional_duties=duty_data,
        required_non_empty_days=["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"],
    )
    if not validation.is_valid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Timetable fails current mandatory conflict validation.",
                "clashes": validation.clashes,
            },
        )


@router.put("/{timetable_id}", response_model=Timetable)
async def update_timetable(
    timetable_id: str,
    payload: TimetableUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates timetable status through the simplified lifecycle (DRAFT -> FINALIZED -> PUBLISHED)."""
    existing = await timetable_repository.get_or_raise(timetable_id)
    check_department_access(
        auth_ctx,
        existing.get("department_id"),
        allow_basic_science_first_year=_is_first_year_tt(existing),
    )
    requested_status = payload.status
    if requested_status in (TimetableStatus.FINALIZED, TimetableStatus.PUBLISHED):
        await _assert_timetable_ready_for_lifecycle(existing)
        try:
            updated = await timetable_repository.transition_status_if_unchanged(
                timetable_id,
                requested_status.value,
                expected_version=int(existing.get("version", 1)),
                expected_fingerprint=str(existing["schedule_state_fingerprint"]),
            )
        except ConcurrencyConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
    else:
        updated = await timetable_repository.update(
            timetable_id, payload.model_dump(mode="json", exclude_unset=True)
        )
    await cache_manager.invalidate_timetable(timetable_id, existing.get("department_id"))
    return updated


@router.delete("/{timetable_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_timetable(
    timetable_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes a draft timetable, cascades removal of child slots, and recalculates affected workloads."""
    existing = await timetable_repository.get_or_raise(timetable_id)
    check_department_access(
        auth_ctx,
        existing.get("department_id"),
        allow_basic_science_first_year=_is_first_year_tt(existing),
    )

    existing_slots = await timetable_slot_repository.list_all(
        filters={"timetable_id": timetable_id}, limit=500
    )
    affected_faculty = {
        fid
        for s in existing_slots
        for fid in [s.get("faculty_id"), *(s.get("co_faculty_ids") or [])]
        if fid
    }

    await timetable_repository.delete(timetable_id)

    if affected_faculty and existing.get("academic_year") and existing.get("semester") is not None:
        for fac_id in sorted(affected_faculty):
            try:
                await workload_service.recalculate_and_persist_faculty_workload(
                    faculty_id=fac_id,
                    academic_year=existing["academic_year"],
                    semester=existing["semester"],
                    department_id=existing.get("department_id"),
                )
            except Exception as exc:
                logger.warning("Workload recalculation failed for faculty=%s after timetable delete: %s", fac_id, exc)

    await cache_manager.invalidate_timetable(timetable_id, existing.get("department_id"))

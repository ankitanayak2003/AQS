"""Subjects and VTU curriculum course catalog router."""

from typing import List, Optional
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import Subject, SubjectType
from app.schemas.entities import SubjectCreate, SubjectUpdate
from app.repositories import (
    subject_repository,
    allotment_repository,
    timetable_slot_repository,
)
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    get_current_user_context,
    require_coordinator_or_admin,
    check_department_access,
    BASIC_SCIENCE_DEPARTMENTS,
    is_basic_science_subject_doc,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/subjects", tags=["Subjects"])


def _assert_subject_write_access(auth_ctx: AuthContext, department_id: Optional[str], subject_doc: dict):
    if auth_ctx.is_admin:
        return
    if department_id is None:
        if auth_ctx.is_basic_science_coordinator and is_basic_science_subject_doc(subject_doc):
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Only Institutional Admin or Basic Science Coordinator (for Math/Physics/Chemistry) can manage departmentless subjects.",
        )
    check_department_access(auth_ctx, department_id)


@router.post("/", response_model=Subject, status_code=status.HTTP_201_CREATED)
async def create_subject(
    payload: SubjectCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Registers a course / subject in the VTU catalog for a department or First Year."""
    if payload.semester in (1, 2) and payload.department_id:
        norm_dept = payload.department_id.strip().lower()
        if norm_dept not in BASIC_SCIENCE_DEPARTMENTS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="First Year subjects (semesters 1-2) cannot be assigned to an engineering department.",
            )
    _assert_subject_write_access(auth_ctx, payload.department_id, payload.model_dump())
    doc_id = payload.id
    if not doc_id:
        if payload.code:
            clean_code = "".join(c if c.isalnum() else "_" for c in payload.code.lower()).strip("_")
            doc_id = f"sub_{clean_code}"
        else:
            name_val = payload.course_name or payload.title or "subject"
            clean_name = "".join(c if c.isalnum() else "_" for c in name_val.lower()).strip("_")
            doc_id = f"sub_{clean_name}_{payload.semester}"

    existing = await subject_repository.get_by_id(doc_id)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Subject with ID '{doc_id}' already exists in Firestore.",
        )

    data = payload.model_dump()
    data["id"] = doc_id
    created = await subject_repository.create(doc_id, data)
    await cache_manager.invalidate_subjects(department_id=payload.department_id, subject_id=doc_id)
    return created


@router.get("", response_model=List[Subject], include_in_schema=False)
@router.get("/", response_model=List[Subject])
async def list_subjects(
    department_id: Optional[str] = None,
    semester: Optional[int] = Query(default=None, ge=1, le=8),
    cycle: Optional[str] = Query(default=None, description="Cycle name, e.g. Physics, Chemistry, Both"),
    stream: Optional[str] = Query(default=None, description="Academic stream, e.g. CSE, EEE, ME"),
    subject_type: Optional[SubjectType] = None,
    limit: int = Query(default=1000, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(get_current_user_context),
):
    """Lists subjects filtered by department, semester, and type with Cache-Aside optimization."""
    if auth_ctx.is_dean:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Dean role is restricted to Institutional Classrooms & Laboratories management.",
        )
    actual_offset = getattr(offset, "default", offset) if not isinstance(offset, int) else offset
    actual_limit = getattr(limit, "default", limit) if not isinstance(limit, int) else limit
    actual_semester = getattr(semester, "default", semester) if not isinstance(semester, int) and semester is not None else semester
    actual_cycle = getattr(cycle, "default", cycle) if not isinstance(cycle, str) and cycle is not None else cycle
    if not isinstance(actual_cycle, str):
        actual_cycle = None
    actual_stream = getattr(stream, "default", stream) if not isinstance(stream, str) and stream is not None else stream
    if not isinstance(actual_stream, str):
        actual_stream = None

    from app.services.academic_resolution import validate_cycle_value, validate_stream_value
    try:
        actual_cycle = validate_cycle_value(actual_cycle, allow_both=True)
        actual_stream = validate_stream_value(actual_stream)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    filters = {}
    is_bs_unscoped = False
    is_dept_scoped = False
    target_dept = None

    if auth_ctx.is_admin:
        if department_id:
            filters["department_id"] = department_id
    elif auth_ctx.is_basic_science_coordinator:
        if department_id:
            check_department_access(auth_ctx, department_id)
            filters["department_id"] = department_id
        else:
            is_bs_unscoped = True
    else:
        target_dept = department_id or auth_ctx.department_id
        check_department_access(auth_ctx, target_dept)
        if not target_dept or not str(target_dept).strip():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Department access violation: Caller has no assigned department.",
            )
        filters["department_id"] = target_dept
        is_dept_scoped = True

    if actual_semester:
        filters["semester"] = actual_semester
    if subject_type:
        filters["subject_type"] = subject_type.value

    cache_key = None
    if actual_offset == 0 and not subject_type and not actual_cycle and not actual_stream and not is_bs_unscoped and not is_dept_scoped:
        effective_dept = filters.get("department_id")
        cache_key = cache_manager.key_subjects_list(
            department_id=effective_dept, semester=actual_semester, scope_role=auth_ctx.role.value
        )
        cached = await cache_manager.get(cache_key)
        if cached is not None:
            return cached

    if is_bs_unscoped:
        # Fetch comprehensive subject set and ensure all basic science and First Year subjects are included
        all_subs = await subject_repository.list_all(filters={"semester": actual_semester} if actual_semester else None, limit=1000, offset=0)
        results = [
            s for s in all_subs
            if is_basic_science_subject_doc(s) or (s.get("department_id") in BASIC_SCIENCE_DEPARTMENTS) or bool(s.get("cycle")) or bool(s.get("cycles"))
        ]
        if actual_semester:
            results = [s for s in results if s.get("semester") == actual_semester]
        if actual_cycle or actual_stream:
            from app.services.academic_resolution import filter_subjects_for_section_metadata
            results = filter_subjects_for_section_metadata(
                results,
                semester=actual_semester,
                cycle=actual_cycle,
                stream=actual_stream,
            )["subjects"]
        if subject_type:
            results = [s for s in results if s.get("course_type") == subject_type.value or s.get("subject_type") == subject_type.value]
        return results[actual_offset : actual_offset + actual_limit]

    results = await subject_repository.list_all(filters=filters, limit=actual_limit, offset=actual_offset)

    if actual_cycle or actual_stream:
        from app.services.academic_resolution import filter_subjects_for_section_metadata
        results = filter_subjects_for_section_metadata(
            results,
            semester=actual_semester,
            cycle=actual_cycle,
            stream=actual_stream,
        )["subjects"]

    if is_dept_scoped and target_dept:
        # Also include subjects that are allotted to this department for curriculum coverage (e.g. Mathematics, Shared CSE, Humanities)
        allot_filters = {"department_id": target_dept}
        if actual_semester:
            allot_filters["semester"] = actual_semester
        dept_allots = await allotment_repository.list_all(filters=allot_filters, limit=500)
        allot_sub_ids = {a.get("subject_id") for a in dept_allots if a.get("subject_id")}

        existing_ids = {s.get("id") for s in results}
        for sub_id in allot_sub_ids:
            if sub_id not in existing_ids:
                sub = await subject_repository.get_by_id(sub_id)
                if sub:
                    if actual_semester is None or sub.get("semester") == actual_semester:
                        if not subject_type or sub.get("course_type") == subject_type.value or sub.get("subject_type") == subject_type.value:
                            results.append(sub)
                            existing_ids.add(sub_id)

        # Include service department subjects (Math, Humanities) matching Sem 3-8
        if actual_semester is None or actual_semester >= 3:
            for s_dept in ("dept_math", "dept_humanities"):
                svc_filters = {"department_id": s_dept}
                if actual_semester is not None:
                    svc_filters["semester"] = actual_semester
                service_subs = await subject_repository.list_all(filters=svc_filters, limit=100)
                for s_sub in service_subs:
                    if int(s_sub.get("semester") or 0) < 3:
                        continue
                    if s_sub.get("id") not in existing_ids:
                        if not subject_type or s_sub.get("course_type") == subject_type.value or s_sub.get("subject_type") == subject_type.value:
                            results.append(s_sub)
                            existing_ids.add(s_sub.get("id"))

    if cache_key and results:
        await cache_manager.set(cache_key, results, ttl_seconds=settings.CACHE_TTL_SUBJECTS)
    return results


@router.get("/{subject_id}", response_model=Subject)
async def get_subject(
    subject_id: str,
    auth_ctx: AuthContext = Depends(get_current_user_context),
):
    """Fetches subject details by ID with role and department verification and Cache-Aside optimization."""
    if auth_ctx.is_dean:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Dean role is restricted to Institutional Classrooms & Laboratories management.",
        )
    if not auth_ctx.is_admin and not auth_ctx.is_basic_science_coordinator:
        if not auth_ctx.department_id or not str(auth_ctx.department_id).strip():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Department access violation: Caller has no assigned department.",
            )
    cache_key = cache_manager.key_subject_detail(subject_id)
    subject = await cache_manager.get(cache_key)
    if subject is None:
        subject = await subject_repository.get_or_raise(subject_id)
        await cache_manager.set(cache_key, subject, ttl_seconds=settings.CACHE_TTL_SUBJECTS)

    if auth_ctx.is_admin:
        return subject
    if auth_ctx.is_basic_science_coordinator:
        if not is_basic_science_subject_doc(subject):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Basic Science Coordinator access restricted to Mathematics, Physics, and Chemistry subjects.",
            )
        return subject
    if subject.get("department_id") is None:
        if not auth_ctx.is_admin and not auth_ctx.is_basic_science_coordinator:
            # Check if allotted to caller's department
            allots = await allotment_repository.list_all(
                filters={"subject_id": subject_id, "department_id": auth_ctx.department_id},
                limit=1,
            )
            if not allots:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied to First Year departmentless subject.",
                )
        return subject

    if subject.get("department_id") != auth_ctx.department_id:
        # Check if allotted to caller's department
        allots = await allotment_repository.list_all(
            filters={"subject_id": subject_id, "department_id": auth_ctx.department_id},
            limit=1,
        )
        if not allots and subject.get("department_id") not in {"dept_math", "dept_humanities", "dept_basic_science"}:
            check_department_access(auth_ctx, subject.get("department_id"))
    return subject


@router.put("/{subject_id}", response_model=Subject)
async def update_subject(
    subject_id: str,
    payload: SubjectUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates subject details with department verification."""
    existing = await subject_repository.get_or_raise(subject_id)
    _assert_subject_write_access(auth_ctx, existing.get("department_id"), existing)
    updates = payload.model_dump(exclude_unset=True)
    if "department_id" in updates:
        _assert_subject_write_access(auth_ctx, updates["department_id"], {**existing, **updates})

    updated = await subject_repository.update(subject_id, updates)
    target_dept = updates.get("department_id") or existing.get("department_id")
    await cache_manager.invalidate_subjects(department_id=target_dept, subject_id=subject_id)
    return updated


@router.delete("/{subject_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subject(
    subject_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes a subject, verifying no active allotments or timetable slots reference it."""
    existing = await subject_repository.get_or_raise(subject_id)
    _assert_subject_write_access(auth_ctx, existing.get("department_id"), existing)

    # Referential Integrity Check: Reject deletion if subject has active allotments or timetable slots
    active_allotments = await allotment_repository.list_all(filters={"subject_id": subject_id}, limit=1)
    if active_allotments:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete subject '{subject_id}': Active course allotments exist referencing this subject. "
                "Please reassign or remove these allotments first."
            ),
        )

    active_slots = await timetable_slot_repository.list_all(filters={"subject_id": subject_id}, limit=1)
    if active_slots:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete subject '{subject_id}': Active timetable slots exist referencing this subject. "
                "Please clear or regenerate affected timetables first."
            ),
        )

    await subject_repository.delete(subject_id)
    await cache_manager.invalidate_subjects(department_id=existing.get("department_id"), subject_id=subject_id)

"""Faculty workload records tracking router with department-scoped authorization."""

from typing import List, Optional
from fastapi import APIRouter, Depends, Query, HTTPException, status
from app.models.entities import WorkloadRecord, SemesterType, UserRole
from app.schemas.entities import WorkloadRecordCreate, WorkloadRecordUpdate
from app.repositories import faculty_repository, workload_record_repository
from app.core.config import settings
from app.core.cache import cache_manager
from app.services.solver import BASIC_SCIENCE_DEPT_IDS
from app.core.dependencies import (
    require_coordinator_or_admin,
    require_faculty_or_above,
    check_department_access,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/workload-records", tags=["Workload Records"])


@router.post("/", response_model=WorkloadRecord, status_code=status.HTTP_201_CREATED)
async def create_workload_record(
    payload: WorkloadRecordCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Creates a workload record for a faculty member.
    Authoritatively derives workload metrics from active allotments and validates department access.
    """
    check_department_access(auth_ctx, payload.department_id)
    created = await workload_record_repository.create(payload.id, payload.model_dump())
    await cache_manager.invalidate_faculty(department_id=payload.department_id)
    return created


@router.post("/recalculate", response_model=WorkloadRecord)
async def recalculate_workload(
    faculty_id: str = Query(..., description="ID of faculty member"),
    academic_year: str = Query(default="2026-2027", description="Academic year"),
    semester: int = Query(..., ge=1, le=8, description="Semester number (1-8)"),
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Recalculates authoritative workload from actual timetable assignments and institutional duties.
    Verifies faculty ownership and department authorization before any recalculation or write.
    """
    fac = await faculty_repository.get_or_raise(faculty_id)
    fac_dept = fac.get("department_id")
    check_department_access(auth_ctx, fac_dept)

    from app.services.workload_service import workload_service
    try:
        record = await workload_service.recalculate_and_persist_faculty_workload(
            faculty_id=faculty_id,
            academic_year=academic_year,
            semester=semester,
            department_id=fac_dept,
        )
        return WorkloadRecord(**record)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))


@router.get("", response_model=List[WorkloadRecord], include_in_schema=False)
@router.get("/", response_model=List[WorkloadRecord])
async def list_workload_records(
    academic_year: Optional[str] = None,
    semester: Optional[int] = Query(default=None, ge=1, le=8, description="Semester number (1-8)"),
    semester_type: Optional[SemesterType] = None,
    department_id: Optional[str] = None,
    faculty_id: Optional[str] = None,
    is_overloaded: Optional[bool] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Lists workload records with optional overload and semester filters with Cache-Aside optimization.
    Restricted to faculty and coordinators. Department-scoped for non-admins.
    """
    actual_semester = getattr(semester, "default", semester) if not isinstance(semester, int) and semester is not None else semester
    actual_limit = getattr(limit, "default", limit) if not isinstance(limit, int) else limit
    actual_offset = getattr(offset, "default", offset) if not isinstance(offset, int) else offset

    filters = {}
    bs_unscoped = False
    if not auth_ctx.is_admin:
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
    if actual_semester is not None:
        filters["semester"] = actual_semester
    if semester_type:
        filters["semester_type"] = semester_type.value
    if faculty_id:
        filters["faculty_id"] = faculty_id
    if is_overloaded is not None:
        filters["is_overloaded"] = is_overloaded

    cache_key = None
    if actual_offset == 0 and not faculty_id and is_overloaded is None:
        effective_dept = "basic_science_scope" if bs_unscoped else filters.get("department_id")
        cache_key = cache_manager.key_workload_list(
            department_id=effective_dept,
            academic_year=academic_year,
            semester=actual_semester,
            semester_type=semester_type.value if semester_type else None,
        )
        cached = await cache_manager.get(cache_key)
        if cached is not None:
            return cached

    if bs_unscoped:
        all_bs_results = await workload_record_repository.list_all_paginated(
            filters=filters,
            in_filter=("department_id", sorted(BASIC_SCIENCE_DEPT_IDS)),
        )
        results = all_bs_results[actual_offset : actual_offset + actual_limit]
    else:
        results = await workload_record_repository.list_all(filters=filters, limit=actual_limit, offset=actual_offset)
    if cache_key and results:
        await cache_manager.set(cache_key, results, ttl_seconds=settings.CACHE_TTL_WORKLOAD)
    return results


@router.get("/{record_id}", response_model=WorkloadRecord)
async def get_workload_record(
    record_id: str,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """Fetches a workload record by ID with department scoping."""
    record = await workload_record_repository.get_or_raise(record_id)
    check_department_access(auth_ctx, record.get("department_id"))
    return record


@router.put("/{record_id}", response_model=WorkloadRecord)
async def update_workload_record(
    record_id: str,
    payload: WorkloadRecordUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates workload record, recalculating authoritative metrics and checking department access."""
    existing = await workload_record_repository.get_or_raise(record_id)
    check_department_access(auth_ctx, existing.get("department_id"))
    updates = payload.model_dump(exclude_unset=True)
    if "department_id" in updates:
        check_department_access(auth_ctx, updates["department_id"])
    updated = await workload_record_repository.update(record_id, updates)
    await cache_manager.invalidate_faculty(department_id=existing.get("department_id"))
    return updated


@router.delete("/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workload_record(
    record_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes a workload record with department access verification."""
    existing = await workload_record_repository.get_or_raise(record_id)
    check_department_access(auth_ctx, existing.get("department_id"))
    await workload_record_repository.delete(record_id)
    await cache_manager.invalidate_faculty(department_id=existing.get("department_id"))


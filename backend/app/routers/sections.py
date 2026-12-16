"""Class academic sections router."""

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from app.models.entities import Section
from app.schemas.entities import SectionUpdate
from app.repositories import section_repository
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    require_coordinator_or_admin,
    get_optional_user_context,
    check_department_access,
    AuthContext,
)
from app.services.academic_resolution import (
    summarize_unmapped_sections,
    validate_cycle_value,
    validate_stream_value,
)

router = APIRouter(prefix="/api/v1/sections", tags=["Sections"])


@router.post("", response_model=Section, status_code=status.HTTP_201_CREATED, include_in_schema=False)
@router.post("/", response_model=Section, status_code=status.HTTP_201_CREATED)
async def create_section(
    payload: Section,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Creates a section record and invalidates section caches."""
    is_first_year = bool(payload.semester in (1, 2) or payload.cycle)
    check_department_access(auth_ctx, payload.department_id, allow_basic_science_first_year=is_first_year)
    created = await section_repository.create(payload.id, payload.model_dump())
    await cache_manager.invalidate_sections(department_id=payload.department_id)
    return created


@router.get("", response_model=List[Section], include_in_schema=False)
@router.get("/", response_model=List[Section])
async def list_sections(
    department_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    semester: Optional[int] = None,
    student_year: Optional[str] = None,
    cycle: Optional[str] = None,
    stream: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Lists sections with role-safe Redis Cache-Aside optimization."""
    filters = {}
    if department_id:
        filters["department_id"] = department_id
    if academic_year:
        filters["academic_year"] = academic_year
    if semester:
        filters["semester"] = semester
    if student_year:
        filters["student_year"] = student_year
    if cycle:
        filters["cycle"] = cycle.upper()
    if stream:
        filters["stream"] = stream.upper()

    if offset == 0 and not cycle and not stream:
        cache_key = cache_manager.key_sections_list(
            department_id=department_id,
            academic_year=academic_year,
            semester=semester,
            student_year=student_year,
        )
        return await cache_manager.get_or_set(
            cache_key,
            lambda: section_repository.list_all(filters=filters, limit=limit, offset=offset),
            ttl_seconds=settings.CACHE_TTL_SECTIONS,
        )

    return await section_repository.list_all(filters=filters, limit=limit, offset=offset)


@router.get("/audit/unmapped", response_model=Dict[str, Any])
async def audit_unmapped_sections(
    department_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Reports sections missing cycle or stream metadata without guessing values."""
    filters: Dict[str, Any] = {}
    if department_id:
        filters["department_id"] = department_id
    if academic_year:
        filters["academic_year"] = academic_year
    sections = await section_repository.list_all(filters=filters or None, limit=500)
    unmapped = summarize_unmapped_sections(sections)
    return {
        "total_sections": len(sections),
        "unmapped_count": len(unmapped),
        "unmapped_sections": unmapped,
    }


@router.patch("/{section_id}", response_model=Section)
async def update_section(
    section_id: str,
    payload: SectionUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates section metadata (including verified cycle/stream mapping) and invalidates caches."""
    existing = await section_repository.get_or_raise(section_id)
    is_first_year = bool(existing.get("semester") in (1, 2) or existing.get("cycle"))
    check_department_access(auth_ctx, existing.get("department_id"), allow_basic_science_first_year=is_first_year)
    updates = payload.model_dump(exclude_unset=True)
    try:
        if "cycle" in updates and updates["cycle"] is not None:
            updates["cycle"] = validate_cycle_value(updates["cycle"], allow_both=False)
        if "stream" in updates and updates["stream"] is not None:
            updates["stream"] = validate_stream_value(updates["stream"])
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    updated = await section_repository.update(section_id, updates) if updates else existing
    await cache_manager.invalidate_sections(department_id=existing.get("department_id"))
    await cache_manager.invalidate_timetable(department_id=existing.get("department_id"))
    return updated


@router.get("/{section_id}", response_model=Section)
async def get_section(
    section_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Fetches a section by ID with Cache-Aside optimization."""
    cache_key = cache_manager.key_section_detail(section_id)
    return await cache_manager.get_or_set(
        cache_key,
        lambda: section_repository.get_or_raise(section_id),
        ttl_seconds=settings.CACHE_TTL_SECTIONS,
    )

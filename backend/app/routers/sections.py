"""Class academic sections router."""

from typing import List, Optional
from fastapi import APIRouter, Depends, Query, status
from app.models.entities import Section
from app.repositories import section_repository
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    require_coordinator_or_admin,
    get_optional_user_context,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/sections", tags=["Sections"])


@router.post("", response_model=Section, status_code=status.HTTP_201_CREATED, include_in_schema=False)
@router.post("/", response_model=Section, status_code=status.HTTP_201_CREATED)
async def create_section(
    payload: Section,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Creates a section record and invalidates section caches."""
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

    if offset == 0:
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

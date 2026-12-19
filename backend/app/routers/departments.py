"""Departments router for institutional and academic programs."""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from app.models.entities import Department
from app.schemas.entities import DepartmentCreate, DepartmentUpdate
from app.repositories import (
    department_repository,
    faculty_repository,
    section_repository,
    subject_repository,
    timetable_repository,
)
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    require_admin_only,
    get_optional_user_context,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/departments", tags=["Departments"])


@router.post("/", response_model=Department, status_code=status.HTTP_201_CREATED)
async def create_department(
    payload: DepartmentCreate,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Creates a new institutional department record. Restricted to administrators."""
    created = await department_repository.create(payload.id, payload.model_dump())
    await cache_manager.invalidate_departments()
    return created


@router.get("", response_model=List[Department], include_in_schema=False)
@router.get("/", response_model=List[Department])
async def list_departments(
    category: Optional[str] = None,
    is_academic_program: Optional[bool] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Lists all institutional departments with Cache-Aside optimization."""
    cache_key = None
    if offset == 0 and is_academic_program is None:
        cache_key = cache_manager.key_departments(category)
        cached = await cache_manager.get(cache_key)
        if cached is not None:
            return cached

    filters = {}
    if category:
        filters["category"] = category
    if is_academic_program is not None:
        filters["is_academic_program"] = is_academic_program

    results = await department_repository.list_all(filters=filters, limit=limit, offset=offset)
    if cache_key and results:
        await cache_manager.set(cache_key, results, ttl_seconds=settings.CACHE_TTL_DEPARTMENTS)
    return results


@router.get("/{dept_id}", response_model=Department)
async def get_department(
    dept_id: str,
    auth_ctx: AuthContext = Depends(get_optional_user_context),
):
    """Fetches department details by ID."""
    return await department_repository.get_or_raise(dept_id)


@router.put("/{dept_id}", response_model=Department)
async def update_department(
    dept_id: str,
    payload: DepartmentUpdate,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Updates department details. Restricted to administrators."""
    updates = payload.model_dump(exclude_unset=True)
    updated = await department_repository.update(dept_id, updates)
    await cache_manager.invalidate_departments()
    return updated


@router.delete("/{dept_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(
    dept_id: str,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Deletes a department record after checking for dependent institutional records."""
    await department_repository.get_or_raise(dept_id)

    for label, repo in (
        ("faculty", faculty_repository),
        ("subjects", subject_repository),
        ("sections", section_repository),
        ("timetables", timetable_repository),
    ):
        dependents = await repo.list_all(filters={"department_id": dept_id}, limit=1)
        if dependents:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot delete department '{dept_id}': dependent {label} records still exist.",
            )

    await department_repository.delete(dept_id)
    await cache_manager.invalidate_departments()


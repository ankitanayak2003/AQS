"""Faculty-Subject teaching allotment router with department scoping."""

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import Allotment
from app.schemas.entities import AllotmentCreate, AllotmentUpdate
from app.repositories import allotment_repository, faculty_repository, subject_repository
from app.core.config import settings
from app.core.cache import cache_manager
from app.core.dependencies import (
    require_coordinator_or_admin,
    require_faculty_or_above,
    require_admin_only,
    check_department_access,
    BASIC_SCIENCE_DEPARTMENTS,
    is_basic_science_subject_doc,
    AuthContext,
)
from app.core.realtime import realtime_broadcaster

router = APIRouter(prefix="/api/v1/allotments", tags=["Allotments"])


async def _validate_allotment_scope_access(
    auth_ctx: AuthContext,
    department_id: Optional[str],
    semester: Optional[int] = None,
    subject_id: Optional[str] = None,
) -> Optional[str]:
    """
    Validates First Year (department_id=None) and department-scoped access for allotment writes.
    Basic Science Coordinator is strictly limited to Mathematics, Physics, and Chemistry.
    """
    is_first_year = semester in (1, 2)
    effective_dept = department_id
    if is_first_year:
        if department_id and department_id.strip().lower() not in BASIC_SCIENCE_DEPARTMENTS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="First Year allocations (semesters 1-2) must have department_id = null and cannot use an engineering department.",
            )
        effective_dept = None

    if effective_dept is None:
        if auth_ctx.is_admin:
            return None
        if auth_ctx.is_basic_science_coordinator:
            if not subject_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Basic Science Coordinator requires a valid Basic Science subject reference.",
                )
            sub_doc = await subject_repository.get_by_id(subject_id)
            if not sub_doc or not is_basic_science_subject_doc(sub_doc):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Basic Science Coordinator can only manage Mathematics, Physics, and Chemistry allocations.",
                )
            return None
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Institutional Admin or Basic Science Coordinator (for Math/Physics/Chemistry) can manage First Year allocations.",
        )

    check_department_access(auth_ctx, effective_dept)
    return effective_dept


def _is_cross_dept_eligible_subject(sub_doc: Dict[str, Any]) -> bool:
    """
    Identifies Placement and Open Elective subjects from authoritative Firestore metadata/codes.
    Ordinary theory and laboratory subjects return False and require own-department faculty.
    """
    event_cat = str(sub_doc.get("event_category") or "").strip().upper()
    course_type = str(sub_doc.get("course_type") or "").strip().upper()
    code_u = str(sub_doc.get("code") or sub_doc.get("subject_code") or "").strip().upper()
    name_l = str(sub_doc.get("course_name") or sub_doc.get("title") or "").strip().lower()

    if bool(sub_doc.get("is_open_elective") or sub_doc.get("is_placement")):
        return True
    if event_cat in ("PLACEMENT", "OPEN_ELECTIVE"):
        return True
    if course_type in ("OEC", "POEC", "OE", "OPEN_ELECTIVE", "PLACEMENT"):
        return True
    if not code_u and name_l == "placement":
        return True
    return False


async def _validate_allotment_faculty_eligibility(
    auth_ctx: AuthContext,
    effective_dept: Optional[str],
    subject_id: Optional[str],
    faculty_id: Optional[str],
    co_faculty_ids: Optional[List[str]] = None,
) -> None:
    """
    Enforces faculty department eligibility for Department Coordinator allotments:
    - Ordinary theory and laboratory subjects: lead and co-faculty must belong to effective_dept.
    - Placement and Open Elective subjects: eligible faculty from any department may be selected.
    - Rejects missing/unresolved department IDs for Department Coordinators (fail-closed) and placeholder faculty IDs.
    """
    clean_dept = str(effective_dept or "").strip() or None
    if clean_dept is None:
        if auth_ctx.is_admin or auth_ctx.is_basic_science_coordinator:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Department access violation: Coordinator's authorized department could not be resolved.",
        )

    if not auth_ctx.is_admin and not auth_ctx.is_basic_science_coordinator:
        auth_dept = str(auth_ctx.department_id or "").strip() or None
        if not auth_dept or clean_dept != auth_dept:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Department access violation: Coordinator's authorized department is missing or mismatched.",
            )

    clean_lead = str(faculty_id or "").strip()
    if not clean_lead or clean_lead in ("fac_unassigned", "Unassigned"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A valid faculty member must be explicitly selected (unassigned/placeholder IDs are not allowed).",
        )

    if not subject_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="subject_id is required to validate faculty eligibility.",
        )

    sub_doc = await subject_repository.get_by_id(subject_id)
    if not sub_doc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Subject '{subject_id}' was not found.",
        )

    allow_cross_dept = _is_cross_dept_eligible_subject(sub_doc)
    team_ids = [clean_lead]
    for cf in co_faculty_ids or []:
        cf_clean = str(cf or "").strip()
        if cf_clean:
            if cf_clean in ("fac_unassigned", "Unassigned"):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Co-faculty cannot use placeholder IDs.",
                )
            if cf_clean not in team_ids:
                team_ids.append(cf_clean)

    for fid in team_ids:
        fac_doc = await faculty_repository.get_by_id(fid)
        if not fac_doc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Faculty '{fid}' was not found.",
            )
        if not allow_cross_dept and fac_doc.get("department_id") != clean_dept:
            sub_label = sub_doc.get("code") or sub_doc.get("course_name") or subject_id
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Faculty '{fac_doc.get('name') or fid}' belongs to department '{fac_doc.get('department_id')}' "
                    f"and cannot be allotted to ordinary subject '{sub_label}' in '{clean_dept}'. "
                    "Cross-department faculty are only permitted for Placement and Open Elective subjects."
                ),
            )


@router.post("/", response_model=Allotment, status_code=status.HTTP_201_CREATED)
async def create_allotment(
    payload: AllotmentCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Allots a subject to a faculty member.
    Verifies department ownership and referential integrity for faculty and subject.
    Dean/Admin can create locked institutional allotments.
    """
    effective_dept = await _validate_allotment_scope_access(
        auth_ctx, payload.department_id, payload.semester, payload.subject_id
    )
    await _validate_allotment_faculty_eligibility(
        auth_ctx,
        effective_dept,
        payload.subject_id,
        payload.faculty_id,
        getattr(payload, "co_faculty_ids", None),
    )
    dump_data = payload.model_dump()
    dump_data["department_id"] = effective_dept
    dump_data["is_locked"] = False
    dump_data["locked_by"] = None
    created = await allotment_repository.create(payload.id, dump_data)
    await cache_manager.invalidate_allotments(department_id=effective_dept)
    realtime_broadcaster.broadcast("ALLOTMENT_UPDATED", created["id"], {"department_id": effective_dept})
    return created


@router.put("/upsert", response_model=Allotment)
async def upsert_allotment(
    payload: AllotmentCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Idempotently creates or updates a subject-faculty allotment for a class scope.
    Prevents duplicate allotments on repeated saves.
    """
    effective_dept = await _validate_allotment_scope_access(
        auth_ctx, payload.department_id, payload.semester, payload.subject_id
    )
    await _validate_allotment_faculty_eligibility(
        auth_ctx,
        effective_dept,
        payload.subject_id,
        payload.faculty_id,
        getattr(payload, "co_faculty_ids", None),
    )
    dump_data = payload.model_dump()
    dump_data["department_id"] = effective_dept
    dump_data["is_locked"] = False
    dump_data["locked_by"] = None
    saved = await allotment_repository.upsert_for_scope(dump_data, override_lock=True)
    await cache_manager.invalidate_allotments(department_id=effective_dept)
    realtime_broadcaster.broadcast("ALLOTMENT_UPDATED", saved["id"], {"department_id": effective_dept})
    return saved


@router.get("", response_model=List[Allotment], include_in_schema=False)
@router.get("/", response_model=List[Allotment])
async def list_allotments(
    academic_year: Optional[str] = None,
    department_id: Optional[str] = None,
    semester: Optional[int] = Query(default=None, ge=1, le=8),
    faculty_id: Optional[str] = None,
    subject_id: Optional[str] = None,
    section: Optional[str] = None,
    limit: int = Query(default=1000, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """Lists course allotments with filters and Cache-Aside optimization."""
    filters = {}
    if auth_ctx.is_admin:
        if department_id:
            filters["department_id"] = department_id
    elif auth_ctx.is_basic_science_coordinator:
        if department_id:
            check_department_access(auth_ctx, department_id)
            filters["department_id"] = department_id
    else:
        target_dept = department_id or auth_ctx.department_id
        check_department_access(auth_ctx, target_dept)
        if not target_dept or not str(target_dept).strip():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Department access violation: Caller has no assigned department.",
            )
        filters["department_id"] = target_dept

    if academic_year:
        filters["academic_year"] = academic_year
    if semester:
        filters["semester"] = semester
    if faculty_id:
        filters["faculty_id"] = faculty_id
    if subject_id:
        filters["subject_id"] = subject_id
    if section:
        filters["section"] = section

    async def _fetch():
        res = await allotment_repository.list_all(filters=filters, limit=limit, offset=offset)
        if auth_ctx.is_basic_science_coordinator and not department_id:
            filtered = []
            subject_cache: dict[str, Optional[dict]] = {}
            for a in res:
                dept = a.get("department_id")
                if dept is not None and str(dept).strip().lower() in BASIC_SCIENCE_DEPARTMENTS:
                    filtered.append(a)
                elif dept is None:
                    sid = a.get("subject_id")
                    if sid:
                        if sid not in subject_cache:
                            subject_cache[sid] = await subject_repository.get_by_id(sid)
                        if is_basic_science_subject_doc(subject_cache[sid]):
                            filtered.append(a)
            res = filtered
        return res

    if offset == 0 and not faculty_id and not subject_id:
        effective_dept = filters.get("department_id")
        cache_key = cache_manager.key_allotments_list(
            academic_year=academic_year,
            department_id=effective_dept,
            semester=semester,
            section=section,
            scope_role=auth_ctx.role.value,
        )
        return await cache_manager.get_or_set(
            cache_key,
            _fetch,
            ttl_seconds=settings.CACHE_TTL_FACULTY,
        )

    return await _fetch()


@router.get("/{allotment_id}", response_model=Allotment)
async def get_allotment(
    allotment_id: str,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """Fetches an allotment by ID with department verification."""
    alt = await allotment_repository.get_or_raise(allotment_id)
    check_department_access(auth_ctx, alt.get("department_id"))
    if alt.get("department_id") is None and not auth_ctx.is_admin:
        if not auth_ctx.is_basic_science_coordinator:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied to First Year departmentless allotment.",
            )
        subj_doc = await subject_repository.get_by_id(alt.get("subject_id")) if alt.get("subject_id") else None
        if not is_basic_science_subject_doc(subj_doc):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Basic Science Coordinator can only view Basic Science subject allotments.",
            )
    return alt


@router.put("/{allotment_id}", response_model=Allotment)
async def update_allotment(
    allotment_id: str,
    payload: AllotmentUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates teaching allotment, respecting Dean locks unless caller has Dean/Admin override."""
    existing = await allotment_repository.get_or_raise(allotment_id)
    effective_dept = await _validate_allotment_scope_access(
        auth_ctx,
        existing.get("department_id"),
        existing.get("semester"),
        existing.get("subject_id"),
    )
    patch_data = payload.model_dump(exclude_unset=True)
    if "faculty_id" in patch_data or "co_faculty_ids" in patch_data or "subject_id" in patch_data:
        await _validate_allotment_faculty_eligibility(
            auth_ctx,
            effective_dept,
            patch_data.get("subject_id", existing.get("subject_id")),
            patch_data.get("faculty_id", existing.get("faculty_id")),
            patch_data.get("co_faculty_ids", existing.get("co_faculty_ids")),
        )
    updated = await allotment_repository.update(
        allotment_id,
        patch_data,
        override_lock=auth_ctx.is_admin,
    )
    await cache_manager.invalidate_allotments(department_id=existing.get("department_id"))
    realtime_broadcaster.broadcast("ALLOTMENT_UPDATED", allotment_id, {"department_id": existing.get("department_id")})
    return updated


@router.delete("/{allotment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_allotment(
    allotment_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes an allotment cleanly."""
    existing = await allotment_repository.get_or_raise(allotment_id)
    await _validate_allotment_scope_access(
        auth_ctx,
        existing.get("department_id"),
        existing.get("semester"),
        existing.get("subject_id"),
    )
    await allotment_repository.delete(allotment_id, override_lock=True)
    await cache_manager.invalidate_allotments(department_id=existing.get("department_id"))
    realtime_broadcaster.broadcast("ALLOTMENT_UPDATED", allotment_id, {"department_id": existing.get("department_id")})

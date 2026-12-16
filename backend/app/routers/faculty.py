"""
Faculty profile management router with strict department-wise access control.
Enforces multi-tenancy visibility rules:
- Dean / Principal / Admin: Global access to faculty across all departments.
- Basic Science Coordinator: Read-only access across all departments to view cross-department assignments,
  scoped write access to Basic Science only.
- Department Coordinator / HOD: Strictly isolated to assigned department.
- Faculty: Access to own department faculty and own profile.
"""

from typing import List, Optional
import logging
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import FacultyProfile, UserRole, User
from app.schemas.entities import (
    FacultyCreate,
    FacultyUpdate,
    FacultyLoginProvisionRequest,
    FacultyLoginProvisionResponse,
)
from app.repositories import (
    faculty_repository,
    allotment_repository,
    timetable_slot_repository,
    subject_preference_repository,
    user_repository,
)
from app.core.dependencies import (
    require_coordinator_or_admin,
    require_faculty_or_above,
    check_department_access,
    AuthContext,
)
from app.core.realtime import realtime_broadcaster
from app.core.firebase import firebase_manager
from app.core.config import settings
from app.core.cache import cache_manager
from firebase_admin import auth as fb_auth

logger = logging.getLogger("faculty_timetable.faculty")

router = APIRouter(prefix="/api/v1/faculty", tags=["Faculty"])


@router.post("/", response_model=FacultyProfile, status_code=status.HTTP_201_CREATED)
async def create_faculty(
    payload: FacultyCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Registers a faculty member. Scoped strictly by department ownership."""
    check_department_access(auth_ctx, payload.department_id)
    doc_id = payload.id
    if not doc_id:
        clean_dept = "".join(c if c.isalnum() else "_" for c in payload.department_id.lower()).strip("_")
        clean_name = "".join(c if c.isalnum() else "_" for c in payload.name.lower()).strip("_")
        doc_id = f"fac_{clean_dept}_{clean_name}"

    existing = await faculty_repository.get_by_id(doc_id)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Faculty member with ID '{doc_id}' already exists in Firestore.",
        )

    data = payload.model_dump()
    data["id"] = doc_id
    created = await faculty_repository.create(doc_id, data)
    await cache_manager.invalidate_faculty(department_id=payload.department_id, faculty_id=doc_id)
    realtime_broadcaster.broadcast("FACULTY_CREATED", doc_id, {"name": payload.name, "department_id": payload.department_id})
    return created


@router.get("", response_model=List[FacultyProfile], include_in_schema=False)
@router.get("/", response_model=List[FacultyProfile])
async def list_faculty(
    department_id: Optional[str] = None,
    designation: Optional[str] = None,
    is_active: Optional[bool] = None,
    include_cross_department: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Lists faculty profiles with strict multi-tenancy isolation and Cache-Aside optimization:
    - Dean / Principal / Admin: Can view faculty from every department.
    - Basic Science Coordinator: Can view faculty across all departments (to inspect cross-department teaching).
    - Department Coordinator / HOD: Restricted strictly to their assigned department.
    """
    filters = {}

    if auth_ctx.is_principal or auth_ctx.is_admin:
        # Global institutional view
        if department_id:
            filters["department_id"] = department_id
    elif auth_ctx.is_basic_science_coordinator:
        # Cross-department read access for Basic Science Coordinator
        if department_id:
            filters["department_id"] = department_id
    else:
        # Department Coordinator, HOD, or Faculty
        if department_id and department_id != auth_ctx.department_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Access denied: Your account is scoped to department '{auth_ctx.department_id}' "
                    f"and cannot access faculty belonging to department '{department_id}'."
                ),
            )
        if not (include_cross_department and auth_ctx.is_coordinator and not department_id):
            filters["department_id"] = auth_ctx.department_id

    if designation:
        filters["designation"] = designation
    if is_active is not None:
        filters["is_active"] = is_active

    cache_key = None
    if offset == 0 and not designation and is_active is None:
        effective_dept = filters.get("department_id")
        scope_tag = f"{auth_ctx.role.value}:cross_dept" if (include_cross_department and effective_dept is None and auth_ctx.is_coordinator and not auth_ctx.is_admin and not auth_ctx.is_basic_science_coordinator) else auth_ctx.role.value
        cache_key = cache_manager.key_faculty_list(department_id=effective_dept, scope_role=scope_tag)
        cached = await cache_manager.get(cache_key)
        if cached is not None:
            return cached

    results = await faculty_repository.list_all(filters=filters, limit=limit, offset=offset)
    if cache_key and results:
        await cache_manager.set(cache_key, results, ttl_seconds=settings.CACHE_TTL_FACULTY)
    return results


@router.get("/{faculty_id}", response_model=FacultyProfile)
async def get_faculty(
    faculty_id: str,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Fetches a specific faculty profile by ID with Cache-Aside optimization.
    Enforces that Department Coordinators cannot access faculty from other departments via URL manipulation.
    """
    cache_key = cache_manager.key_faculty_detail(faculty_id)
    fac = await cache_manager.get(cache_key)
    if fac is None:
        fac = await faculty_repository.get_or_raise(faculty_id)
        await cache_manager.set(cache_key, fac, ttl_seconds=settings.CACHE_TTL_FACULTY)

    fac_dept = fac.get("department_id")

    if auth_ctx.is_principal or auth_ctx.is_admin or auth_ctx.is_basic_science_coordinator:
        return fac

    if fac_dept != auth_ctx.department_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Access denied: Faculty '{faculty_id}' belongs to department '{fac_dept}'. "
                f"Your account only has access to department '{auth_ctx.department_id}'."
            ),
        )

    return fac


def _normalize_email(email: Optional[str]) -> str:
    return str(email or "").strip().lower()


def _is_user_owned_by_faculty(user_doc: Optional[dict], fac_doc: dict) -> bool:
    """
    Verifies that a Firestore user record legitimately belongs to this faculty profile
    rather than an unrelated Admin, Dean, HOD, or another department's user.
    """
    if not user_doc:
        return False
    linked_uid = fac_doc.get("user_id") or fac_doc.get("uid")
    if linked_uid and user_doc.get("id") != linked_uid:
        return False

    user_role = str(user_doc.get("role") or "").strip().upper()
    if user_role != UserRole.FACULTY.value:
        return False

    user_dept = user_doc.get("department_id")
    fac_dept = fac_doc.get("department_id")
    if user_dept and fac_dept and user_dept != fac_dept:
        return False

    return True


async def _find_user_by_normalized_email(norm_email: str) -> Optional[dict]:
    if not norm_email:
        return None
    all_users = await user_repository.list_all(limit=1000)
    for u in all_users:
        if _normalize_email(u.get("email")) == norm_email:
            return u
    return None


async def _assert_no_faculty_email_collision(
    norm_email: str,
    exclude_faculty_id: Optional[str] = None,
) -> None:
    if not norm_email:
        return
    all_faculty = await faculty_repository.list_all(limit=1000)
    for fac in all_faculty:
        if exclude_faculty_id and fac.get("id") == exclude_faculty_id:
            continue
        if _normalize_email(fac.get("email")) == norm_email:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Email '{norm_email}' is already assigned to another faculty profile.",
            )


@router.put("/{faculty_id}", response_model=FacultyProfile)
async def update_faculty(
    faculty_id: str,
    payload: FacultyUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates faculty details. Verifies department ownership and email uniqueness."""
    existing = await faculty_repository.get_or_raise(faculty_id)
    check_department_access(auth_ctx, existing.get("department_id"))
    if payload.department_id:
        check_department_access(auth_ctx, payload.department_id)

    updates = payload.model_dump(exclude_unset=True)
    if "email" in updates and updates["email"] is not None:
        norm_new_email = _normalize_email(updates["email"])
        norm_old_email = _normalize_email(existing.get("email"))
        if norm_new_email != norm_old_email:
            await _assert_no_faculty_email_collision(norm_new_email, exclude_faculty_id=faculty_id)
            existing_user = await _find_user_by_normalized_email(norm_new_email)
            if existing_user and not _is_user_owned_by_faculty(existing_user, existing):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Email '{norm_new_email}' belongs to an existing unrelated user account.",
                )
        updates["email"] = norm_new_email

    updated = await faculty_repository.update(faculty_id, updates)
    target_dept = payload.department_id or existing.get("department_id")
    await cache_manager.invalidate_faculty(department_id=target_dept, faculty_id=faculty_id)

    # Synchronize user active state only for the verified linked faculty user
    if payload.is_active is not None:
        linked_uid = existing.get("user_id") or existing.get("uid")
        linked_user = await user_repository.get_by_id(linked_uid) if linked_uid else None
        if linked_user is None:
            norm_email = _normalize_email(updated.get("email") or existing.get("email"))
            linked_user = await _find_user_by_normalized_email(norm_email)

        if linked_user and _is_user_owned_by_faculty(linked_user, updated):
            try:
                await user_repository.update(linked_user["id"], {"is_active": payload.is_active})
                await cache_manager.invalidate_user(linked_user["id"])
                if firebase_manager.is_initialized:
                    try:
                        fb_auth.update_user(linked_user["id"], disabled=not payload.is_active)
                    except Exception:
                        pass
            except Exception as exc:
                logger.warning("Could not synchronize user active state for %s: %s", linked_user["id"], exc)

    realtime_broadcaster.broadcast("FACULTY_UPDATED", faculty_id, {"faculty_id": faculty_id})
    return updated


@router.post("/{faculty_id}/provision-login", response_model=FacultyLoginProvisionResponse)
async def provision_faculty_login(
    faculty_id: str,
    payload: FacultyLoginProvisionRequest = FacultyLoginProvisionRequest(),
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Provisions or toggles Firebase Authentication and Firestore user identity for a faculty member.
    Enforces strict department scoping and prevents email-collision account takeover.
    """
    fac = await faculty_repository.get_or_raise(faculty_id)
    target_dept = fac.get("department_id")
    check_department_access(auth_ctx, target_dept)

    email = _normalize_email(fac.get("email"))
    if not email or "@" not in email:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Faculty '{faculty_id}' has no valid institutional email configured for login provisioning.",
        )

    await _assert_no_faculty_email_collision(email, exclude_faculty_id=faculty_id)
    existing_email_user = await _find_user_by_normalized_email(email)
    if existing_email_user and not _is_user_owned_by_faculty(existing_email_user, fac):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot provision login: email '{email}' already belongs to an unrelated user account.",
        )

    name = fac.get("name", "Faculty Member")
    uid = fac.get("user_id") or fac.get("uid")

    if firebase_manager.is_initialized:
        try:
            fb_user = None
            try:
                fb_user = fb_auth.get_user_by_email(email)
            except fb_auth.UserNotFoundError:
                fb_user = None
            except Exception as exc:
                logger.warning("Error looking up Firebase user for %s: %s", email, exc)

            if fb_user is not None:
                if uid and fb_user.uid != uid:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Firebase Auth account for '{email}' does not match this faculty member's linked user_id.",
                    )
                fb_user_doc = await user_repository.get_by_id(fb_user.uid)
                if fb_user_doc and not _is_user_owned_by_faculty(fb_user_doc, fac):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Cannot provision login: Firebase Auth UID '{fb_user.uid}' belongs to an unrelated account.",
                    )

            if payload.enable_login:
                if fb_user is None:
                    fb_user = fb_auth.create_user(
                        email=email,
                        password=payload.password or "123456",
                        display_name=name,
                        email_verified=True,
                        disabled=False,
                    )
                else:
                    fb_auth.update_user(fb_user.uid, disabled=False)
                uid = fb_user.uid
            else:
                if fb_user is not None:
                    fb_auth.update_user(fb_user.uid, disabled=True)
                    uid = fb_user.uid
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Firebase Authentication provisioning failed for %s: %s", email, exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Firebase Authentication provisioning failed: {str(exc)}",
            )
    else:
        # Offline development or unit test mode
        if not uid:
            uid = existing_email_user["id"] if existing_email_user else f"user_{faculty_id.replace('fac_', '')}"

    # Sync Firestore users/{uid} document
    if uid:
        user_doc = await user_repository.get_by_id(uid)
        if user_doc is None:
            if payload.enable_login:
                new_user = User(
                    id=uid,
                    email=email,
                    display_name=name,
                    role=UserRole.FACULTY,
                    department_id=target_dept,
                    is_active=True,
                )
                await user_repository.create(uid, new_user.model_dump())
        else:
            if not _is_user_owned_by_faculty(user_doc, fac):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot overwrite unrelated user record '{uid}'.",
                )
            await user_repository.update(
                uid,
                {
                    "is_active": payload.enable_login,
                    "department_id": target_dept,
                    "role": UserRole.FACULTY.value,
                },
            )

    # Sync faculty record with authoritative user_id link
    fac_updates: dict = {
        "has_login_access": payload.enable_login,
        "is_active": payload.enable_login if payload.enable_login else fac.get("is_active", True),
    }
    if uid:
        fac_updates["user_id"] = uid
    updated_fac = await faculty_repository.update(faculty_id, fac_updates)

    await cache_manager.invalidate_faculty(department_id=target_dept, faculty_id=faculty_id)
    if uid:
        await cache_manager.invalidate_user(uid)

    action_text = "enabled and provisioned" if payload.enable_login else "disabled and revoked"
    realtime_broadcaster.broadcast(
        "FACULTY_UPDATED",
        faculty_id,
        {"faculty_id": faculty_id, "has_login_access": payload.enable_login},
    )

    return FacultyLoginProvisionResponse(
        faculty_id=faculty_id,
        email=email,
        uid=uid,
        has_login_access=payload.enable_login,
        is_active=updated_fac.get("is_active", True),
        message=f"Faculty portal login access successfully {action_text} in Firebase Auth and Firestore.",
    )


@router.delete("/{faculty_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_faculty(
    faculty_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes a faculty profile, verifying no active allotments or timetable slots exist."""
    existing = await faculty_repository.get_or_raise(faculty_id)
    check_department_access(auth_ctx, existing.get("department_id"))

    # Referential Integrity Check: Reject deletion if faculty is referenced in active academic records
    active_allotments = await allotment_repository.list_all(filters={"faculty_id": faculty_id}, limit=1)
    if active_allotments:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete faculty '{faculty_id}': Active course allotments exist referencing this faculty member. "
                "Please reassign or delete these allotments first."
            ),
        )

    active_slots = await timetable_slot_repository.list_all(filters={"faculty_id": faculty_id}, limit=1)
    if active_slots:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete faculty '{faculty_id}': Active timetable slots exist referencing this faculty member. "
                "Please regenerate or edit affected timetables first."
            ),
        )

    active_prefs = await subject_preference_repository.list_all(filters={"faculty_id": faculty_id}, limit=1)
    if active_prefs:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete faculty '{faculty_id}': Active submitted subject preferences exist for this faculty member. "
                "Please clear these preference submissions first."
            ),
        )

    linked_uid = existing.get("user_id") or existing.get("uid")
    linked_user = await user_repository.get_by_id(linked_uid) if linked_uid else None
    if linked_user is None:
        norm_email = _normalize_email(existing.get("email"))
        linked_user = await _find_user_by_normalized_email(norm_email)

    if linked_user and _is_user_owned_by_faculty(linked_user, existing):
        try:
            await user_repository.update(linked_user["id"], {"is_active": False})
            await cache_manager.invalidate_user(linked_user["id"])
            if firebase_manager.is_initialized:
                try:
                    fb_auth.update_user(linked_user["id"], disabled=True)
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("Could not revoke user access for deleted faculty %s: %s", linked_user["id"], exc)

    await faculty_repository.delete(faculty_id)
    await cache_manager.invalidate_faculty(department_id=existing.get("department_id"), faculty_id=faculty_id)
    realtime_broadcaster.broadcast("FACULTY_DELETED", faculty_id, {"faculty_id": faculty_id})

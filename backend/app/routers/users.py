"""User management router with strict RBAC."""

from typing import List, Optional, Set
from fastapi import APIRouter, Depends, Query, status, HTTPException
from app.models.entities import User, UserRole
from app.schemas.entities import UserCreate, UserUpdate
from app.repositories import user_repository
from app.core.cache import cache_manager
from app.core.dependencies import (
    BASIC_SCIENCE_DEPARTMENTS,
    get_current_user_context,
    parse_user_role,
    require_admin_only,
    require_coordinator_or_admin,
    check_department_access,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/users", tags=["Users"])

# Deprecated for new provisioning or role assignment; historical accounts remain readable for auth compatibility
DISALLOWED_PROVISIONING_ROLES = {UserRole.PRINCIPAL, UserRole.STUDENT_VIEWER}

# Roles that non-admin coordinators/HODs can never assign or escalate into
ELEVATED_ROLES = {
    UserRole.ADMIN,
    UserRole.CHIEF_COORDINATOR,
    UserRole.DEAN,
    UserRole.PRINCIPAL,
    UserRole.HOD,
    UserRole.DEPARTMENT_COORDINATOR,
    UserRole.BASIC_SCIENCE_COORDINATOR,
}


def _extract_normalized_payload_roles(
    primary_role: Optional[UserRole],
    roles_list: Optional[List[UserRole]],
    role_assignments: Optional[List],
) -> tuple[Set[UserRole], List[Optional[str]]]:
    """Normalizes and collects every role and assignment department from a user payload."""
    collected_roles: Set[UserRole] = set()
    assignment_depts: List[Optional[str]] = []

    if primary_role is not None:
        parsed = parse_user_role(primary_role)
        if not parsed:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid primary role specified.",
            )
        collected_roles.add(parsed)

    if roles_list:
        for item in roles_list:
            parsed = parse_user_role(item)
            if not parsed:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Invalid role '{item}' in roles list.",
                )
            collected_roles.add(parsed)

    if role_assignments:
        for assignment in role_assignments:
            raw_r = assignment.get("role") if isinstance(assignment, dict) else getattr(assignment, "role", None)
            raw_d = assignment.get("department_id") if isinstance(assignment, dict) else getattr(assignment, "department_id", None)
            parsed = parse_user_role(raw_r)
            if not parsed:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Invalid role '{raw_r}' in role_assignments.",
                )
            collected_roles.add(parsed)
            if raw_d is not None:
                assignment_depts.append(raw_d)

    return collected_roles, assignment_depts


def _validate_roles_for_actor(
    auth_ctx: AuthContext,
    collected_roles: Set[UserRole],
    assignment_depts: List[Optional[str]],
    primary_role: Optional[UserRole] = None,
) -> None:
    """Rejects disallowed provisioning roles, elevated role assignments, and conflicting non-admin roles."""
    for r in collected_roles:
        if r in DISALLOWED_PROVISIONING_ROLES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Role '{r.value}' is not permitted for provisioning or role assignment.",
            )

    if not auth_ctx.is_admin:
        for r in collected_roles:
            if r in ELEVATED_ROLES:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Elevated privileges required: Only administrators can assign coordinator, HOD, Dean, or admin roles.",
                )
        if primary_role is not None and len(collected_roles) > 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators can assign multiple or conflicting institutional roles.",
            )
        for dept in assignment_depts:
            check_department_access(auth_ctx, dept)


@router.post("/", response_model=User, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Provisions a new user.
    Security:
    - Only ADMIN or CHIEF_COORDINATOR can provision admin/coordinator/HOD/Dean roles.
    - Department coordinators and HODs can only provision Faculty within their own department.
    - Validates role, roles, and role_assignments uniformly.
    - PRINCIPAL and STUDENT_VIEWER are excluded from new user provisioning.
    """
    collected_roles, assignment_depts = _extract_normalized_payload_roles(
        payload.role, payload.roles, payload.role_assignments
    )
    _validate_roles_for_actor(auth_ctx, collected_roles, assignment_depts, primary_role=payload.role)

    # Department scoping for non-admin callers (never allow None/"" bypass)
    if not auth_ctx.is_admin:
        check_department_access(auth_ctx, payload.department_id)

    created = await user_repository.create(payload.id, payload.model_dump())
    await cache_manager.invalidate_user(payload.id)
    return created


@router.get("/", response_model=List[User])
async def list_users(
    role: Optional[UserRole] = None,
    department_id: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Lists users. Coordinators are scoped to their department unless administrator."""
    filters = {}
    if not auth_ctx.is_admin:
        if department_id is not None:
            check_department_access(auth_ctx, department_id)
            filters["department_id"] = department_id
        elif auth_ctx.department_id:
            check_department_access(auth_ctx, auth_ctx.department_id)
            filters["department_id"] = auth_ctx.department_id
        elif not auth_ctx.is_basic_science_coordinator:
            check_department_access(auth_ctx, None)
    elif department_id:
        filters["department_id"] = department_id

    if role:
        filters["role"] = role.value

    results = await user_repository.list_all(filters=filters, limit=limit, offset=offset)
    if not auth_ctx.is_admin and auth_ctx.is_basic_science_coordinator and "department_id" not in filters:
        results = [
            u for u in results
            if str(u.get("department_id") or "").strip().lower() in BASIC_SCIENCE_DEPARTMENTS
        ]
    return results


@router.get("/{user_id}", response_model=User)
async def get_user(
    user_id: str,
    auth_ctx: AuthContext = Depends(get_current_user_context),
):
    """Fetches user details. Callers can view self or own-department users (if coordinator/HOD) or any user (if admin)."""
    user = await user_repository.get_or_raise(user_id)
    if auth_ctx.uid != user_id:
        if not auth_ctx.is_coordinator:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You may only view your own user profile.",
            )
        if not auth_ctx.is_admin:
            check_department_access(auth_ctx, user.get("department_id"))
    return user


@router.put("/{user_id}", response_model=User)
async def update_user(
    user_id: str,
    payload: UserUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates user. Enforces target department scope and blocks unauthorized role escalation across all role fields."""
    target_user = await user_repository.get_or_raise(user_id)

    if not auth_ctx.is_admin:
        check_department_access(auth_ctx, target_user.get("department_id"))

    fields_set = payload.model_fields_set
    role_fields_touched = bool({"role", "roles", "role_assignments"} & fields_set)

    if role_fields_touched:
        collected_roles, assignment_depts = _extract_normalized_payload_roles(
            payload.role if "role" in fields_set else None,
            payload.roles if "roles" in fields_set else None,
            payload.role_assignments if "role_assignments" in fields_set else None,
        )
        for r in collected_roles:
            if r in DISALLOWED_PROVISIONING_ROLES:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Role '{r.value}' cannot be assigned through user management.",
                )

        if not auth_ctx.is_admin:
            target_primary = parse_user_role(target_user.get("role"))
            is_changing_primary = (
                "role" in fields_set and payload.role is not None and payload.role != target_primary
            )
            if is_changing_primary or "roles" in fields_set or "role_assignments" in fields_set:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only administrators can modify user roles or multi-role assignments.",
                )

    if "department_id" in fields_set and payload.department_id != target_user.get("department_id"):
        if not auth_ctx.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators can transfer user departments.",
            )

    updated = await user_repository.update(user_id, payload.model_dump(exclude_unset=True))
    await cache_manager.invalidate_user(user_id)
    return updated


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: str,
    auth_ctx: AuthContext = Depends(require_admin_only),
):
    """Deletes a user account. Restricted exclusively to administrators."""
    await user_repository.delete(user_id)
    await cache_manager.invalidate_user(user_id)

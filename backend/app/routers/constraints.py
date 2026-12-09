"""
Soft Constraints and Natural-Language Scheduling Rules Router for AQS.

Enforces:
1. Allowlisted constraint inspection and execution.
2. Department coordinator and administrator RBAC scoping.
3. Natural-language preview and confirmation workflows.
4. Reversible change auditing.
"""

from typing import List, Optional, Dict, Any
import math
from fastapi import APIRouter, Depends, Query, status, HTTPException
from pydantic import BaseModel, Field, field_validator
from app.models.entities import SoftConstraint, UserRole
from app.schemas.entities import (
    SoftConstraintCreate,
    SoftConstraintUpdate,
    ConstraintPreviewRequest,
    ConstraintPreviewResponse,
    ConstraintApplyRequest,
)
from app.services.constraint_manager import constraint_manager
from app.services.constraint_nlp import constraint_nlp_service
from app.services.constraint_catalogue import (
    SUPPORTED_SOFT_CONSTRAINTS,
    PROTECTED_HARD_CONSTRAINTS,
)
from app.repositories import constraint_audit_repository
from app.core.dependencies import (
    get_optional_user_context,
    require_coordinator_or_admin,
    require_faculty_or_above,
    check_department_access,
    AuthContext,
)

router = APIRouter(prefix="/api/v1/constraints", tags=["Soft Constraints"])


class WeightUpdateRequest(BaseModel):
    weight: float = Field(ge=0.0, le=100.0, description="New optimization objective weight (0.0 to 100.0)")

    @field_validator("weight")
    def validate_weight(cls, v: float) -> float:
        if v is not None:
            if math.isnan(v) or math.isinf(v):
                raise ValueError("Constraint weight must be finite and cannot be NaN or infinity.")
            if v < 0.0 or v > 100.0:
                raise ValueError(f"Constraint weight must be between 0.0 and 100.0 (got {v}).")
        return v


@router.get("/catalogue", response_model=Dict[str, Any])
async def get_constraint_catalogue(
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Returns the allowlisted catalogue of supported soft constraints and protected hard constraints.
    """
    return {
        "supported_soft_constraints": [c.model_dump() for c in SUPPORTED_SOFT_CONSTRAINTS.values()],
        "protected_hard_constraints": [
            {"constraint_id": k, **v} for k, v in PROTECTED_HARD_CONSTRAINTS.items()
        ],
    }


@router.get("/active", response_model=List[SoftConstraint])
async def get_active_constraints_for_scope(
    department_id: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Retrieves the authoritative active soft constraints applied to timetable generation
    for the current user's scope, factoring in institutional defaults and department overrides.
    """
    target_dept = department_id
    if not auth_ctx.is_admin and auth_ctx.department_id:
        target_dept = auth_ctx.department_id

    active = await constraint_manager.get_active_constraints(department_id=target_dept)
    return [SoftConstraint(**r) for r in active]


@router.get("/history", response_model=List[Dict[str, Any]])
async def get_constraint_audit_history(
    scope_type: Optional[str] = None,
    scope_id: Optional[str] = None,
    constraint_id: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=200),
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Retrieves persistent audit history log of soft-constraint additions, modifications, and toggles.
    """
    target_scope_id = scope_id
    if not auth_ctx.is_admin and auth_ctx.department_id and (scope_type == "DEPARTMENT" or not scope_type):
        target_scope_id = auth_ctx.department_id

    entries = await constraint_audit_repository.list_audit_entries(
        scope_type=scope_type,
        scope_id=target_scope_id,
        constraint_id=constraint_id,
        limit=limit,
    )
    return entries


@router.get("", response_model=List[SoftConstraint], include_in_schema=False)
@router.get("/", response_model=List[SoftConstraint])
async def list_soft_constraints(
    department_id: Optional[str] = None,
    category: Optional[str] = None,
    is_enabled: Optional[bool] = None,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Lists soft constraints. Coordinators view institutional rules plus their own departmental rules.
    """
    target_dept = department_id
    if not auth_ctx.is_admin and auth_ctx.department_id:
        target_dept = auth_ctx.department_id

    raw = await constraint_manager.list_all_constraints(
        department_id=target_dept,
        category=category,
        is_enabled=is_enabled,
    )
    return [SoftConstraint(**r) for r in raw]


@router.post("/", response_model=SoftConstraint, status_code=status.HTTP_201_CREATED)
async def create_soft_constraint(
    payload: SoftConstraintCreate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Creates or registers a soft constraint.
    Department coordinators can only create rules scoped to their department.
    """
    if payload.scope_type == "INSTITUTION" and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Institutional Admin or Principal can create institution-wide soft constraints.",
        )
    if payload.scope_type == "BASIC_SCIENCE" and not (auth_ctx.is_admin or auth_ctx.role == UserRole.BASIC_SCIENCE_COORDINATOR):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Basic Science Coordinator or Admin can create Basic Science cycle soft constraints.",
        )
    if payload.scope_type == "DEPARTMENT" and payload.scope_id != "ALL":
        check_department_access(auth_ctx, payload.scope_id)

    data = payload.model_dump()
    saved = await constraint_manager.save_constraint(
        data,
        user_id=auth_ctx.uid,
        user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
        action="CREATE",
    )
    return SoftConstraint(**saved)


@router.put("/{constraint_id}", response_model=SoftConstraint)
async def update_soft_constraint(
    constraint_id: str,
    payload: SoftConstraintUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates an existing soft constraint with RBAC protection."""
    from app.repositories import soft_constraint_repository
    existing = await soft_constraint_repository.get_or_raise(constraint_id)

    scope_type = existing.get("scope_type", "INSTITUTION")
    scope_id = existing.get("scope_id", "ALL")

    if scope_type == "INSTITUTION" and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Institutional Admin or Principal can modify institutional constraints.",
        )
    if scope_type == "BASIC_SCIENCE" and not (auth_ctx.is_admin or auth_ctx.role == UserRole.BASIC_SCIENCE_COORDINATOR):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Basic Science Coordinator or Admin can modify Basic Science constraints.",
        )
    if scope_type == "DEPARTMENT" and scope_id != "ALL":
        check_department_access(auth_ctx, scope_id)

    updates = payload.model_dump(exclude_unset=True)
    merged = {**existing, **updates}
    saved = await constraint_manager.save_constraint(
        merged,
        user_id=auth_ctx.uid,
        user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
        action="UPDATE",
    )
    return SoftConstraint(**saved)


@router.put("/{constraint_id}/weight", response_model=SoftConstraint)
async def update_soft_constraint_weight(
    constraint_id: str,
    payload: WeightUpdateRequest,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Quick endpoint for modifying a constraint's optimization objective weight."""
    from app.repositories import soft_constraint_repository
    existing = await soft_constraint_repository.get_or_raise(constraint_id)
    scope_type = existing.get("scope_type", "INSTITUTION")
    scope_id = existing.get("scope_id", "ALL")

    if scope_type == "INSTITUTION" and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Institutional Admin or Principal can modify institutional constraints.",
        )
    if scope_type == "BASIC_SCIENCE" and not (auth_ctx.is_admin or auth_ctx.role == UserRole.BASIC_SCIENCE_COORDINATOR):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Basic Science Coordinator or Admin can modify Basic Science constraints.",
        )
    if scope_type == "DEPARTMENT" and scope_id != "ALL":
        check_department_access(auth_ctx, scope_id)

    saved = await constraint_manager.save_constraint(
        {**existing, "weight": payload.weight},
        user_id=auth_ctx.uid,
        user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
        action="UPDATE_WEIGHT",
    )
    return SoftConstraint(**saved)


@router.post("/{constraint_id}/toggle", response_model=SoftConstraint)
async def toggle_soft_constraint(
    constraint_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Toggles enabled status on/off without deleting the constraint definition."""
    from app.repositories import soft_constraint_repository
    existing = await soft_constraint_repository.get_or_raise(constraint_id)
    scope_type = existing.get("scope_type", "INSTITUTION")
    scope_id = existing.get("scope_id", "ALL")

    if scope_type == "INSTITUTION" and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Institutional Admin or Principal can toggle institutional constraints.",
        )
    if scope_type == "BASIC_SCIENCE" and not (auth_ctx.is_admin or auth_ctx.role == UserRole.BASIC_SCIENCE_COORDINATOR):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Basic Science Coordinator or Admin can toggle Basic Science constraints.",
        )
    if scope_type == "DEPARTMENT" and scope_id != "ALL":
        check_department_access(auth_ctx, scope_id)

    saved = await constraint_manager.toggle_constraint(
        constraint_id,
        user_id=auth_ctx.uid,
        user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
    )
    return SoftConstraint(**saved)


@router.delete("/{constraint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_soft_constraint(
    constraint_id: str,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Deletes a soft constraint with persistent audit trail for undo."""
    from app.repositories import soft_constraint_repository
    existing = await soft_constraint_repository.get_or_raise(constraint_id)
    scope_type = existing.get("scope_type", "INSTITUTION")
    scope_id = existing.get("scope_id", "ALL")

    if scope_type == "INSTITUTION" and not auth_ctx.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Institutional Admin or Principal can delete institutional constraints.",
        )
    if scope_type == "BASIC_SCIENCE" and not (auth_ctx.is_admin or auth_ctx.role == UserRole.BASIC_SCIENCE_COORDINATOR):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Basic Science Coordinator or Admin can delete Basic Science constraints.",
        )
    if scope_type == "DEPARTMENT" and scope_id != "ALL":
        check_department_access(auth_ctx, scope_id)

    await constraint_manager.delete_constraint(
        constraint_id,
        user_id=auth_ctx.uid,
        user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
    )


@router.post("/preview", response_model=ConstraintPreviewResponse)
@router.post("/parse-instruction", response_model=ConstraintPreviewResponse)
async def parse_natural_language_instruction(
    payload: ConstraintPreviewRequest,
    auth_ctx: AuthContext = Depends(require_faculty_or_above),
):
    """
    Parses plain English instruction into structured constraint operation preview.
    Maps instruction to allowlisted constraint catalogue and intercepts any hard constraint tampering.
    """
    target_dept = payload.department_id or auth_ctx.department_id
    preview = constraint_nlp_service.parse_instruction(
        instruction=payload.instruction,
        caller_department_id=target_dept,
    )
    return ConstraintPreviewResponse(**preview)


@router.post("/apply", status_code=status.HTTP_200_OK)
async def apply_constraint_operation(
    payload: ConstraintApplyRequest,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """
    Applies confirmed natural-language operation and updates Firestore with RBAC validation.
    """
    try:
        res = await constraint_nlp_service.apply_constraint_operation(
            request_data=payload.model_dump(),
            user_context=auth_ctx,
        )
        return res
    except PermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(ve))


@router.post("/revert", status_code=status.HTTP_200_OK)
async def revert_last_constraint_change(
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Reverts the most recent soft-constraint operation."""
    user_role_str = auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role)
    reverted = await constraint_manager.revert_last_change(
        user_id=auth_ctx.uid,
        user_role=user_role_str,
        department_id=auth_ctx.department_id,
    )
    if not reverted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No previous constraint operations available to revert.",
        )
    return {"status": "SUCCESS", "reverted": reverted}

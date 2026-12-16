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


_VALID_CONSTRAINT_SCOPES = {"INSTITUTION", "BASIC_SCIENCE", "DEPARTMENT"}


def _authorize_constraint_scope(
    auth_ctx: AuthContext,
    scope_type_raw: Optional[str],
    scope_id_raw: Optional[str],
    action_label: str = "modify",
) -> tuple[str, str]:
    """Normalizes and enforces RBAC on constraint scope_type and scope_id."""
    scope_type = str(scope_type_raw or "").strip().upper()
    if scope_type not in _VALID_CONSTRAINT_SCOPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported constraint scope_type '{scope_type_raw}'. Must be INSTITUTION, BASIC_SCIENCE, or DEPARTMENT.",
        )

    scope_id = str(scope_id_raw or "").strip()

    if scope_type == "INSTITUTION":
        if not auth_ctx.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Only Institutional Admin or Principal can {action_label} institution-wide soft constraints.",
            )
        if not scope_id:
            scope_id = "ALL"
        elif scope_id.upper() != "ALL":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Institutional constraints must use scope_id 'ALL'.",
            )
        return scope_type, "ALL"

    if scope_type == "BASIC_SCIENCE":
        if not (auth_ctx.is_admin or auth_ctx.is_basic_science_coordinator):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Only Basic Science Coordinator or Admin can {action_label} Basic Science cycle soft constraints.",
            )
        if not scope_id:
            scope_id = "BASIC_SCIENCE"
        elif scope_id.upper() == "ALL" and not auth_ctx.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Non-administrators cannot assign scope_id 'ALL' to Basic Science constraints.",
            )
        return scope_type, scope_id

    # scope_type == "DEPARTMENT"
    if not scope_id or scope_id.upper() == "ALL":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Department-scoped constraints require a specific department identifier.",
        )
    check_department_access(auth_ctx, scope_id)
    return scope_type, scope_id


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
    if not auth_ctx.is_admin:
        if auth_ctx.is_basic_science_coordinator:
            if department_id is not None:
                check_department_access(auth_ctx, department_id)
                target_dept = department_id
            else:
                target_dept = auth_ctx.department_id
        else:
            check_department_access(auth_ctx, auth_ctx.department_id)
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
    norm_scope_type = str(scope_type).strip().upper() if scope_type is not None else None
    if norm_scope_type is not None and norm_scope_type not in _VALID_CONSTRAINT_SCOPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported constraint scope_type '{scope_type}'.",
        )

    target_scope_id = scope_id
    if not auth_ctx.is_admin:
        if auth_ctx.is_basic_science_coordinator:
            if norm_scope_type == "INSTITUTION":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only Institutional Admin or Principal can inspect institutional constraint audit history.",
                )
            if norm_scope_type == "DEPARTMENT" and scope_id is not None:
                check_department_access(auth_ctx, scope_id)
        else:
            check_department_access(auth_ctx, auth_ctx.department_id)
            if norm_scope_type in ("INSTITUTION", "BASIC_SCIENCE"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You are only authorized to inspect your own department's constraint audit history.",
                )
            norm_scope_type = "DEPARTMENT"
            target_scope_id = auth_ctx.department_id

    entries = await constraint_audit_repository.list_audit_entries(
        scope_type=norm_scope_type,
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
    if not auth_ctx.is_admin:
        if auth_ctx.is_basic_science_coordinator:
            if department_id is not None:
                check_department_access(auth_ctx, department_id)
                target_dept = department_id
            else:
                target_dept = auth_ctx.department_id
        else:
            check_department_access(auth_ctx, auth_ctx.department_id)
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
    from app.repositories import soft_constraint_repository

    norm_scope_type, norm_scope_id = _authorize_constraint_scope(
        auth_ctx, payload.scope_type, payload.scope_id, action_label="create"
    )

    if payload.id:
        existing = await soft_constraint_repository.get_by_id(payload.id)
        if existing:
            _authorize_constraint_scope(
                auth_ctx,
                existing.get("scope_type", "INSTITUTION"),
                existing.get("scope_id", "ALL"),
                action_label="overwrite",
            )

    data = payload.model_dump()
    data["scope_type"] = norm_scope_type
    data["scope_id"] = norm_scope_id
    try:
        saved = await constraint_manager.save_constraint(
            data,
            user_id=auth_ctx.uid,
            user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
            action="CREATE",
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(ve)) from ve
    return SoftConstraint(**saved)


@router.put("/{constraint_id}", response_model=SoftConstraint)
async def update_soft_constraint(
    constraint_id: str,
    payload: SoftConstraintUpdate,
    auth_ctx: AuthContext = Depends(require_coordinator_or_admin),
):
    """Updates an existing soft constraint with RBAC protection on both source and destination scopes."""
    from app.repositories import soft_constraint_repository
    existing = await soft_constraint_repository.get_or_raise(constraint_id)

    src_scope_type, src_scope_id = _authorize_constraint_scope(
        auth_ctx,
        existing.get("scope_type", "INSTITUTION"),
        existing.get("scope_id", "ALL"),
        action_label="modify",
    )

    updates = payload.model_dump(exclude_unset=True)
    if "scope_type" in updates or "scope_id" in updates:
        dst_scope_type, dst_scope_id = _authorize_constraint_scope(
            auth_ctx,
            updates.get("scope_type", src_scope_type),
            updates.get("scope_id", src_scope_id),
            action_label="move to",
        )
        updates["scope_type"] = dst_scope_type
        updates["scope_id"] = dst_scope_id

    merged = {**existing, **updates}
    try:
        saved = await constraint_manager.save_constraint(
            merged,
            user_id=auth_ctx.uid,
            user_role=auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role),
            action="UPDATE",
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(ve)) from ve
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
    _authorize_constraint_scope(
        auth_ctx,
        existing.get("scope_type", "INSTITUTION"),
        existing.get("scope_id", "ALL"),
        action_label="modify",
    )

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
    _authorize_constraint_scope(
        auth_ctx,
        existing.get("scope_type", "INSTITUTION"),
        existing.get("scope_id", "ALL"),
        action_label="toggle",
    )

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
    _authorize_constraint_scope(
        auth_ctx,
        existing.get("scope_type", "INSTITUTION"),
        existing.get("scope_id", "ALL"),
        action_label="delete",
    )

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
    """Reverts the most recent soft-constraint operation within the caller's authorized scope."""
    user_role_str = auth_ctx.role.value if hasattr(auth_ctx.role, "value") else str(auth_ctx.role)
    if auth_ctx.is_admin:
        eff_scope_type = None
        eff_scope_id = None
    elif auth_ctx.is_basic_science_coordinator:
        eff_scope_type = "BASIC_SCIENCE"
        eff_scope_id = auth_ctx.department_id
    else:
        check_department_access(auth_ctx, auth_ctx.department_id)
        eff_scope_type = "DEPARTMENT"
        eff_scope_id = auth_ctx.department_id

    reverted = await constraint_manager.revert_last_change(
        user_id=auth_ctx.uid,
        user_role=user_role_str,
        scope_type=eff_scope_type,
        scope_id=eff_scope_id,
        department_id=auth_ctx.department_id,
    )
    if not reverted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No previous constraint operations available to revert.",
        )
    return {"status": "SUCCESS", "reverted": reverted}

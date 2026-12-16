"""
Centralized Soft-Constraint Management Service for AQS.

Provides:
1. Allowlisted soft constraint rule types and categorization.
2. Default seed rules for VTU scheduling optimization.
3. Department and institutional scope management.
4. Enabling, disabling, priority adjusting, and weight optimization.
5. In-memory and Firestore-backed persistence.
6. Operation history for undo / revert capabilities.
"""

from typing import List, Dict, Any, Optional
import math
import logging
from app.models.entities import (
    SoftConstraint,
    SoftConstraintCategory,
    ConstraintScopeType,
    utc_now_iso,
)
from app.repositories import soft_constraint_repository, constraint_audit_repository
from app.services.constraint_catalogue import (
    SUPPORTED_SOFT_CONSTRAINTS,
    PROTECTED_HARD_CONSTRAINTS,
)

logger = logging.getLogger("aqs.constraints")

# Standard allowlisted rule types supported by the CP-SAT engine (backward compatible dictionary)
ALLOWLISTED_RULE_TYPES = {
    c_id: {
        "name": c.name,
        "description": c.description,
        "category": c.category,
        "default_weight": c.default_weight,
        "default_priority": c.default_priority,
        "default_params": dict(c.default_parameters),
    }
    for c_id, c in SUPPORTED_SOFT_CONSTRAINTS.items()
}

# Standard Default Seed Constraints across all allowlisted categories
DEFAULT_SEED_CONSTRAINTS: List[Dict[str, Any]] = [
    {
        "id": f"sc_{c_id.lower()}_inst",
        "name": c.name,
        "description": c.description,
        "category": c.category,
        "rule_type": c_id,
        "is_enabled": True,
        "priority": c.default_priority,
        "weight": c.default_weight,
        "scope_type": ConstraintScopeType.INSTITUTION.value,
        "scope_id": "ALL",
        "parameters": dict(c.default_parameters),
        "source": "catalogue_seed",
    }
    for c_id, c in SUPPORTED_SOFT_CONSTRAINTS.items()
]


def validate_constraint_weight(weight: Any) -> float:
    """
    Validates constraint weight:
    - Must be a valid numeric value.
    - Must be non-negative (>= 0.0).
    - Cannot exceed maximum limit of 100.0.
    - Cannot be NaN or infinity.
    """
    if weight is None:
        return 10.0
    try:
        w_val = float(weight)
    except (TypeError, ValueError):
        raise ValueError(f"Constraint weight must be a valid numeric value, got '{weight}'.")
    if math.isnan(w_val) or math.isinf(w_val):
        raise ValueError("Constraint weight must be finite and cannot be NaN or infinity.")
    if w_val < 0.0:
        raise ValueError(f"Constraint weight cannot be negative (got {w_val}).")
    if w_val > 100.0:
        raise ValueError(f"Constraint weight cannot exceed maximum limit of 100.0 (got {w_val}).")
    return w_val


class ConstraintManager:
    """Manages soft constraints and persistent audit history with scope precedence."""

    def __init__(self):
        # In-memory stack for immediate fast undo
        self._history_stack: List[Dict[str, Any]] = []

    async def ensure_defaults_seeded(self) -> None:
        """Seeds default institutional soft constraints if none exist."""
        existing = await soft_constraint_repository.list_all(limit=10)
        if not existing:
            now = utc_now_iso()
            for seed in DEFAULT_SEED_CONSTRAINTS:
                seed_data = {
                    **seed,
                    "created_at": now,
                    "updated_at": now,
                    "created_by": "system_init",
                }
                await soft_constraint_repository.create(seed["id"], seed_data)
            logger.info("Seeded %d default institutional soft constraints.", len(DEFAULT_SEED_CONSTRAINTS))

    async def get_active_constraints(
        self,
        department_id: Optional[str] = None,
        seed_if_empty: bool = True,
        is_first_year: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Returns all active soft constraints applicable to this generation run.
        Enforces scope precedence:
        - Department overrides take precedence over Basic Science / Institutional defaults.
        - Basic Science overrides take precedence over Institutional defaults for First Year runs.
        """
        if seed_if_empty:
            await self.ensure_defaults_seeded()
        return await soft_constraint_repository.get_active_constraints(
            department_id=department_id,
            is_first_year=is_first_year,
        )

    async def list_all_constraints(
        self,
        department_id: Optional[str] = None,
        category: Optional[str] = None,
        is_enabled: Optional[bool] = None,
        seed_if_empty: bool = True,
    ) -> List[Dict[str, Any]]:
        """Lists all stored constraints with optional filtering and scope matching."""
        if seed_if_empty:
            await self.ensure_defaults_seeded()
        filters = {}
        if is_enabled is not None:
            filters["is_enabled"] = is_enabled
        if category:
            filters["category"] = category

        rules = await soft_constraint_repository.list_all(filters=filters, limit=300)
        if department_id:
            dept_lower = department_id.strip().lower()
            return [
                r for r in rules
                if str(r.get("scope_id", "")).strip().lower() in ("all", dept_lower, "basic_science")
            ]
        return rules

    async def save_constraint(
        self,
        rule_data: Dict[str, Any],
        user_id: Optional[str] = None,
        user_role: Optional[str] = "COORDINATOR",
        action: str = "SAVE",
    ) -> Dict[str, Any]:
        """Saves or updates a soft constraint and records a persistent audit entry."""
        rule_id = rule_data.get("id")
        if not rule_id:
            r_type = rule_data.get("rule_type", "CUSTOM").lower()
            scope = (rule_data.get("scope_id") or "all").lower().replace("dept_", "")
            rule_id = f"sc_{r_type}_{scope}"
            rule_data["id"] = rule_id

        # Validate rule_type against allowlisted soft constraints
        from app.services.constraint_catalogue import SUPPORTED_SOFT_CONSTRAINTS
        raw_rule_type = str(rule_data.get("rule_type") or "").strip().upper()
        if not raw_rule_type or raw_rule_type not in SUPPORTED_SOFT_CONSTRAINTS:
            raise ValueError(f"Unsupported soft constraint rule_type '{rule_data.get('rule_type')}'.")
        rule_data["rule_type"] = raw_rule_type

        # Normalize scope_type
        raw_scope_type = str(rule_data.get("scope_type") or "INSTITUTION").strip().upper()
        if raw_scope_type not in {"INSTITUTION", "BASIC_SCIENCE", "DEPARTMENT"}:
            raise ValueError(f"Unsupported constraint scope_type '{raw_scope_type}'.")
        rule_data["scope_type"] = raw_scope_type

        # Validate weight if provided
        if "weight" in rule_data and rule_data["weight"] is not None:
            rule_data["weight"] = validate_constraint_weight(rule_data["weight"])

        # Preserve snapshot for revert
        prev = await soft_constraint_repository.get_by_id(rule_id)
        
        # 1. Update in-memory stack
        self._history_stack.append({
            "action": action,
            "rule_id": rule_id,
            "scope_type": rule_data["scope_type"],
            "scope_id": str(rule_data.get("scope_id") or "ALL"),
            "previous_state": prev,
            "user_id": user_id,
            "timestamp": utc_now_iso(),
        })

        rule_data["updated_at"] = utc_now_iso()
        if not prev:
            rule_data["created_at"] = rule_data["updated_at"]
            rule_data["created_by"] = user_id or "user"
            result = await soft_constraint_repository.create(rule_id, rule_data)
        else:
            result = await soft_constraint_repository.update(rule_id, rule_data)

        # 2. Record persistent Firestore audit log
        try:
            await constraint_audit_repository.log_audit_entry(
                actor_id=user_id or "system",
                actor_role=str(user_role or "COORDINATOR"),
                constraint_id=rule_id,
                action=action,
                previous_config=prev,
                new_config=result,
                scope_type=str(rule_data.get("scope_type", "INSTITUTION")),
                scope_id=str(rule_data.get("scope_id", "ALL")),
                details=f"{action} on rule '{rule_data.get('name', rule_id)}' (Weight: {rule_data.get('weight')})",
            )
        except Exception as e:
            logger.warning("Failed to record constraint audit history: %s", e)

        return result

    async def toggle_constraint(
        self,
        rule_id: str,
        user_id: Optional[str] = None,
        user_role: Optional[str] = "COORDINATOR",
    ) -> Dict[str, Any]:
        """Toggles a soft constraint on/off without deleting it."""
        existing = await soft_constraint_repository.get_or_raise(rule_id)
        current_status = existing.get("is_enabled", True)
        new_status = not current_status

        return await self.save_constraint(
            {**existing, "is_enabled": new_status},
            user_id=user_id,
            user_role=user_role,
            action="TOGGLE",
        )

    async def delete_constraint(
        self,
        rule_id: str,
        user_id: Optional[str] = None,
        user_role: Optional[str] = "COORDINATOR",
    ) -> bool:
        """Deletes a soft constraint with audit trail for undo."""
        existing = await soft_constraint_repository.get_or_raise(rule_id)
        self._history_stack.append({
            "action": "DELETE",
            "rule_id": rule_id,
            "previous_state": existing,
            "user_id": user_id,
            "timestamp": utc_now_iso(),
        })
        await soft_constraint_repository.delete(rule_id)

        try:
            await constraint_audit_repository.log_audit_entry(
                actor_id=user_id or "system",
                actor_role=str(user_role or "COORDINATOR"),
                constraint_id=rule_id,
                action="DELETE",
                previous_config=existing,
                new_config=None,
                scope_type=str(existing.get("scope_type", "INSTITUTION")),
                scope_id=str(existing.get("scope_id", "ALL")),
                details=f"Deleted constraint '{existing.get('name', rule_id)}'",
            )
        except Exception as e:
            logger.warning("Failed to record deletion audit history: %s", e)

        return True

    async def revert_last_change(
        self,
        user_id: Optional[str] = None,
        user_role: Optional[str] = "COORDINATOR",
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        department_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Reverts the most recent soft-constraint operation using persistent
        Firestore constraintAuditHistory records as the authoritative source of truth.
        Enforces scope isolation, RBAC checks, and atomic concurrency safety across server restarts.
        """
        from app.core.exceptions import DuplicateEntityError, AuthorizationError

        from app.core.dependencies import BASIC_SCIENCE_DEPARTMENTS
        eff_scope_type = str(scope_type or "").strip().upper() or None
        eff_scope_id = str(scope_id or department_id or "").strip().lower() or None

        norm_role = str(user_role or "").upper()
        is_admin_role = norm_role in ("ADMIN", "CHIEF_COORDINATOR", "PRINCIPAL")
        is_dept_scoped_role = norm_role in ("DEPARTMENT_COORDINATOR", "COORDINATOR", "HOD")
        is_bs_role = norm_role == "BASIC_SCIENCE_COORDINATOR"

        if is_dept_scoped_role:
            eff_scope_type = "DEPARTMENT"
        elif is_bs_role:
            eff_scope_type = eff_scope_type or "BASIC_SCIENCE"

        # Paginate through persistent Firestore audit records with server-side ordering
        page_size = 50
        max_pages = 20
        cursor = None
        all_reverted_ids = set()
        has_database_records = False

        for _ in range(max_pages):
            entries = await constraint_audit_repository.list_audit_entries(
                limit=page_size,
                start_after=cursor,
            )
            if not entries:
                break
            has_database_records = True

            # 1. Track all entries that have already been reverted
            for e in entries:
                if not isinstance(e, dict):
                    continue
                if e.get("action") == "REVERT":
                    rev_id = e.get("reverted_entry_id")
                    if rev_id:
                        all_reverted_ids.add(rev_id)

            # 2. Find newest eligible non-revert audit entry matching authorized scope
            for e in entries:
                if not isinstance(e, dict) or e.get("action") == "REVERT":
                    continue
                e_id = e.get("id")
                if not e_id or e_id in all_reverted_ids:
                    continue

                # Guard against malformed audit records missing required fields
                rule_id = e.get("constraint_id")
                if not rule_id or not isinstance(rule_id, str):
                    continue

                e_scope_type = str(e.get("scope_type") or "INSTITUTION").upper()
                e_scope_id = str(e.get("scope_id") or "ALL").strip().lower()

                # RBAC and scope isolation check:
                # Department coordinator and HOD cannot revert institutional or other departments' changes
                if is_dept_scoped_role:
                    if eff_scope_id:
                        if e_scope_type != "DEPARTMENT" or e_scope_id != eff_scope_id:
                            continue
                    else:
                        if e_scope_type != "DEPARTMENT" or e.get("actor_id") != user_id:
                            continue
                elif is_bs_role:
                    if e_scope_type == "INSTITUTION":
                        continue
                    if e_scope_type == "DEPARTMENT" and e_scope_id not in BASIC_SCIENCE_DEPARTMENTS:
                        continue
                elif not is_admin_role:
                    continue
                elif eff_scope_type and eff_scope_id:
                    if e_scope_type != eff_scope_type.upper() or e_scope_id != eff_scope_id.lower():
                        continue

                # Candidate identified! Attempt genuine atomic Firestore transaction
                try:
                    result = constraint_audit_repository.revert_constraint_transaction(
                        target_entry_id=e_id,
                        user_id=user_id or "system",
                        user_role=str(user_role or "COORDINATOR"),
                        eff_scope_type=eff_scope_type,
                        eff_scope_id=eff_scope_id,
                    )
                    # Synchronize in-memory stack
                    if self._history_stack and self._history_stack[-1].get("rule_id") == rule_id:
                        self._history_stack.pop()

                    try:
                        from app.core.cache import cache_manager
                        await cache_manager.invalidate_scheduling_config()
                    except Exception:
                        pass

                    return result
                except DuplicateEntityError:
                    # Concurrently claimed or reverted by another worker; retry next eligible entry
                    all_reverted_ids.add(e_id)
                    continue
                except AuthorizationError:
                    # Unauthorized for this specific candidate
                    continue

            # Advance cursor for pagination
            if len(entries) < page_size:
                break
            cursor = entries[-1]

        # 3. Fall back to in-memory stack if database has no audit entries (respecting scope isolation)
        if not has_database_records:
            if not self._history_stack:
                return None
            matched_idx = None
            for idx in range(len(self._history_stack) - 1, -1, -1):
                cand = self._history_stack[idx]
                prev_cfg = cand.get("previous_state") or {}
                c_scope_type = str(cand.get("scope_type") or prev_cfg.get("scope_type") or "INSTITUTION").strip().upper()
                c_scope_id = str(cand.get("scope_id") or prev_cfg.get("scope_id") or "ALL").strip().lower()
                if is_dept_scoped_role:
                    if eff_scope_id:
                        if c_scope_type != "DEPARTMENT" or c_scope_id != eff_scope_id:
                            continue
                    else:
                        if c_scope_type != "DEPARTMENT" or cand.get("user_id") != user_id:
                            continue
                elif is_bs_role:
                    if c_scope_type == "INSTITUTION":
                        continue
                    if c_scope_type == "DEPARTMENT" and c_scope_id not in BASIC_SCIENCE_DEPARTMENTS:
                        continue
                elif not is_admin_role:
                    continue
                matched_idx = idx
                break
            if matched_idx is None:
                return None
            last_op = self._history_stack.pop(matched_idx)
            rule_id = last_op.get("rule_id")
            prev_state = last_op.get("previous_state")
            if prev_state is None:
                await soft_constraint_repository.delete(rule_id)
                status_msg = "REVERTED_CREATE"
                restored = None
            else:
                current = await soft_constraint_repository.get_by_id(rule_id)
                if current:
                    restored = await soft_constraint_repository.update(rule_id, prev_state)
                else:
                    restored = await soft_constraint_repository.create(rule_id, prev_state)
                status_msg = "REVERTED_UPDATE"
            return {"status": status_msg, "rule_id": rule_id, "restored_state": restored}

        return None


constraint_manager = ConstraintManager()
